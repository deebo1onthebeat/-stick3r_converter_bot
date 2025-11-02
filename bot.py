import asyncio
import logging
import os
import re
from PIL import Image
import lottie
import ffmpeg

from aiogram import Bot, Dispatcher, F, types
from aiogram.types import FSInputFile
from aiogram.filters import CommandStart
from aiogram.exceptions import TelegramBadRequest

# --- КОНФИГУРАЦИЯ ---

# Ваш токен
BOT_TOKEN = '7841670203:AAEEvCBWpOmW4BBUYSRfHZKweCQA1d7Th_s'

# Настройка логирования
logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)

# Инициализация
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()


@dp.message(CommandStart())
async def send_welcome(message: types.Message):
    await message.reply(
        "Привет! 👋\n\n"
        "Отправь мне любой стикер, и я превращу его в изображение или GIF."
    )


@dp.message(F.sticker)
async def handle_sticker(message: types.Message):
    if not message.sticker: return
    os.makedirs('temp', exist_ok=True)
    
    if message.sticker.is_animated:
        await process_animated_sticker(message)
    elif message.sticker.is_video:
        await process_video_sticker(message)
    else:
        await process_static_sticker(message)


async def process_static_sticker(message: types.Message):
    status_message = await message.reply("⏳ Конвертирую в фото...")
    file_id = message.sticker.file_id
    webp_path = os.path.join('temp', f"{file_id}.webp")
    png_path = os.path.join('temp', f"{file_id}.png")

    try:
        await download_sticker(file_id, webp_path)
        with Image.open(webp_path) as img: img.save(png_path, 'PNG')
        await message.answer_photo(FSInputFile(png_path), caption="Готово! ✨")
    except Exception as e:
        logging.error(f"Ошибка статического стикера: {e}")
        await message.reply("Ой, не удалось обработать этот стикер.")
    finally:
        await status_message.delete()
        cleanup_files([webp_path, png_path])


async def process_animated_sticker(message: types.Message):
    status_message = await message.reply("⏳ Конвертирую в GIF...")
    file_id = message.sticker.file_id
    tgs_path = os.path.join('temp', f"{file_id}.tgs")
    gif_path = os.path.join('temp', f"{file_id}.gif")

    try:
        await download_sticker(file_id, tgs_path)
        await asyncio.to_thread(
            lottie.exporters.gif.export_gif,
            lottie.parsers.tgs.parse_tgs(tgs_path), gif_path
        )
        await message.answer_animation(FSInputFile(gif_path), caption="Готово! 🎬")
    except Exception as e:
        logging.error(f"Ошибка анимированного стикера: {e}")
        await message.reply("Ой, не удалось обработать этот стикер.")
    finally:
        await status_message.delete()
        cleanup_files([tgs_path, gif_path])


async def read_stream_and_update_progress(stream, status_message, duration):
    """Читает вывод FFmpeg и обновляет сообщение с прогрессом."""
    last_percent = -1
    
    while True:
        line_bytes = await stream.readline()
        if not line_bytes:
            break
        
        line = line_bytes.decode('utf-8', errors='ignore').strip()
        
        time_match = re.search(r"time=(\d{2}):(\d{2}):(\d{2})\.(\d{2})", line)
        if time_match:
            hours, minutes, seconds, ms = map(int, time_match.groups())
            elapsed_seconds = hours * 3600 + minutes * 60 + seconds + ms / 100
            percent = min(100, int((elapsed_seconds / duration) * 100)) if duration > 0 else 0
            
            if percent != last_percent:
                last_percent = percent
                try:
                    await status_message.edit_text(f"⏳ Конвертирую... {percent}%")
                except TelegramBadRequest:
                    pass  # Игнорируем ошибки, если редактируем слишком часто


async def process_video_sticker(message: types.Message):
    """
    Стабильная версия с отображением процентов в реальном времени.
    """
    status_message = await message.reply("⏳ Начинаю конвертацию видео...")
    file_id = message.sticker.file_id
    webm_path = os.path.join('temp', f"{file_id}.webm")
    gif_path = os.path.join('temp', f"{file_id}.gif")

    process = None
    try:
        await download_sticker(file_id, webm_path)
        
        probe = await asyncio.to_thread(ffmpeg.probe, webm_path)
        duration = float(probe.get('format', {}).get('duration', '0.0'))

        video_filters = "fps=20,scale=320:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
        command = ['ffmpeg', '-i', webm_path, '-vf', video_filters, '-y', gif_path]
        
        process = await asyncio.create_subprocess_exec(
            *command,
            stderr=asyncio.subprocess.PIPE
        )
        
        # Создаем и запускаем задачу для отслеживания прогресса
        progress_task = asyncio.create_task(
            read_stream_and_update_progress(process.stderr, status_message, duration)
        )

        # Ждем завершения процесса FFmpeg
        await process.wait()
        # Ждем завершения задачи, которая читала прогресс
        await progress_task

        if process.returncode != 0:
            raise RuntimeError(f"FFmpeg failed with return code {process.returncode}")

        await message.answer_animation(FSInputFile(gif_path), caption="Готово! 🎥")

    except Exception as e:
        logging.error(f"Ошибка видео-стикера: {e}")
        await status_message.edit_text("Ой, произошла ошибка при обработке видео-стикера.")
    finally:
        if process and process.returncode is None:
            process.kill()
            await process.wait()
            logging.warning("Процесс FFmpeg был принудительно завершен.")
        try:
            await status_message.delete()
        except TelegramBadRequest:
            pass
        cleanup_files([webm_path, gif_path])


# --- Вспомогательные функции ---
async def download_sticker(file_id: str, destination: str):
    file_info = await bot.get_file(file_id)
    await bot.download_file(file_info.file_path, destination=destination)
    logging.info(f"Файл {file_id} загружен в {destination}")

def cleanup_files(paths: list):
    for path in paths:
        if os.path.exists(path):
            try:
                os.remove(path)
            except PermissionError:
                logging.error(f"Не удалось удалить файл {path}, так как он занят.")
    logging.info(f"Очистка временных файлов завершена.")

async def main():
    logging.info("Бот запускается...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())