import os
import asyncio
import logging
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, BusinessConnection
from aiogram.enums import ChatType

# Настройка логирования
logging.basicConfig(level=logging.INFO)

# Получение токена
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не задан в переменных окружения")

# Инициализация
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

# Хранилище состояния мута: {chat_id: True/False}
muted_chats = {}

# Хранилище ID владельцев бизнес-аккаунтов: {business_connection_id: user_id}
# Заполняется автоматически при подключении бота
business_owners = {}

# --- Клавиатуры ---
def get_start_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Команды", callback_data="show_commands")]
    ])

# --- Обработчик подключения Business (Secretary) ---
@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    """
    Срабатывает ОДИН РАЗ, когда вы подключаете бота в настройках Telegram.
    Сохраняем ID владельца аккаунта.
    """
    business_owners[connection.id] = connection.user.id
    logging.info(f"✅ Бот подключен к аккаунту: {connection.user.full_name} (ID: {connection.user.id})")
    logging.info(f"🔗 ID соединения: {connection.id}")

# --- Обработчики команд ---
@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "👋 Привет! Я работаю в режиме Секретаря.\n"
        "Я могу управлять сообщениями в чатах, где вы подключили меня как бизнес-бота.",
        reply_markup=get_start_keyboard()
    )

@router.callback_query(F.data == "show_commands")
async def show_commands(callback: CallbackQuery):
    commands_text = (
        "📋 **Доступные команды:**\n\n"
        "• `.mute` — включить режим мута в текущем чате\n"
        "• `.unmute` — выключить режим мута\n"
        "• `.help` — показать это сообщение\n\n"
        "💡 **Как использовать:**\n"
        "Просто отправьте `.mute` текстом в нужном чате. "
        "Бот удалит сообщения всех, кроме ваших."
    )
    await callback.message.answer(commands_text, parse_mode="Markdown")
    await callback.answer()

# --- Главный обработчик бизнес-сообщений ---
@router.business_message()
async def handle_business_message(message: Message, bot: Bot):
    """
    Обработчик всех сообщений в чатах, где бот работает как секретарь.
    """
    if not message.business_connection_id:
        return

    # Получаем ID владельца из нашего словаря (заполнен в on_business_connection)
    owner_id = business_owners.get(message.business_connection_id)
    
    # Если по какой-то причине владелец не найден (например, бот перезапустился), 
    # запрашиваем информацию у Telegram
    if not owner_id:
        try:
            conn = await bot.get_business_connection(message.business_connection_id)
            owner_id = conn.user.id
            business_owners[message.business_connection_id] = owner_id
        except Exception as e:
            logging.error(f"Не удалось получить business_connection: {e}")
            return

    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None
    text = (message.text or "").strip().lower()

    # === 1. Обработка команд владельца ===
    if user_id == owner_id:
        if text == ".mute":
            muted_chats[chat_id] = True
            # Используем delete_business_messages для удаления сообщения самого владельца (опционально)
            # Но для подтверждения просто отправляем сообщение
            try:
                await message.answer("🔇 Режим мута включён. Все сообщения других пользователей будут удаляться.")
            except Exception as e:
                logging.error(f"Ошибка при отправке подтверждения: {e}")
            return
            
        elif text == ".unmute":
            muted_chats[chat_id] = False
            try:
                await message.answer("🔊 Режим мута выключен.")
            except Exception as e:
                logging.error(f"Ошибка при отправке подтверждения: {e}")
            return
            
        elif text == ".help":
            try:
                await message.answer("📋 **Команды:**\n`.mute` — вкл. мут\n`.unmute` — выкл. мут")
            except Exception:
                pass
            return

    # === 2. Режим мута: удаляем сообщения других пользователей ===
    if muted_chats.get(chat_id, False) and user_id != owner_id:
        try:
            # ВАЖНО: В бизнес-режиме используем именно delete_business_messages
            await bot.delete_business_messages(
                business_connection_id=message.business_connection_id,
                message_ids=[message.message_id]
            )
            logging.info(f"Удалено сообщение {message.message_id} от {user_id} в чате {chat_id}")
        except Exception as e:
            logging.error(f"Не удалось удалить сообщение: {e}")

# --- Запуск ---
async def main():
    logging.info("Бот запущен в режиме Секретаря...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
