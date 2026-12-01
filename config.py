import os
from dotenv import load_dotenv

# Загружаем .env для локальной разработки (на Railway переменные уже будут в системе)
load_dotenv()

# Читаем токен. Если его нет — бот упадет с понятной ошибкой, а не просто зависнет
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("Переменная BOT_TOKEN не найдена! Добавь её в Railway Variables или в .env файл.")

# Если нужны админы (твой ID)
ADMIN_IDS = {6621617827}  # можешь добавить остальные
