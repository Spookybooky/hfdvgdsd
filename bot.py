import os
import asyncio
import logging
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    BusinessConnection
)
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

# Хранилище ID владельцев бизнес-аккаунтов
business_owners = {}

# Хранилище сообщений для слежки: {business_connection_id: {message_id: {text, user_id, user_name}}}
tracked_messages = {}

# --- Клавиатуры ---
def get_start_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Команды", callback_data="show_commands")]
    ])

# --- Обработчик подключения Business (Secretary) ---
@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    business_owners[connection.id] = connection.user.id
    logging.info(f"✅ Бот подключен к аккаунту: {connection.user.full_name} (ID: {connection.user.id})")

# --- Обработчики команд ---
@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "👋 Привет! Я работаю в режиме Секретаря.",
        reply_markup=get_start_keyboard()
    )

@router.callback_query(F.data == "show_commands")
async def show_commands(callback: CallbackQuery):
    commands_text = (
        "📋 **Доступные команды:**\n\n"
        "• `.mute` — включить режим мута\n"
        "• `.unmute` — выключить режим мута\n"
        "• `.spam [кол-во] [текст]` — спам с прогресс-баром\n"
        "• `.l [текст]` — сердечко с текстом\n"
        "• `.help` — показать это сообщение\n\n"
        "💡 Бот также следит за удалением и изменением сообщений в чатах, "
        "где он подключен как секретарь."
    )
    await callback.message.answer(commands_text, parse_mode="Markdown")
    await callback.answer()

# --- Функция генерации красивого сердечка ---
def make_heart_text(text: str) -> str:
    """Генерирует большое сердце из эмодзи с текстом внутри."""
    # Ширина сердца — 11 эмодзи (чтобы текст поместился)
    lines = [
        " 💝💗💝   💝💗💝 ",
        "💗💝💗💝💗💝💗💝💗",
        "💗💝💗💝💗💝💗💝💗",
        "💗💝💗💝💗💝💗💝💗",
        " 💗💝💗💝💗💝💗💝 ",
        "  💗💝💗💝💗💝💗  ",
        "   💗💝💗💝💗💝   ",
        "    💗💝💗💝💗    ",
        "     💗💝💗💝     ",
        "      💗💝💗      ",
        "       💗💝       ",
        "        💗        ",
    ]
    
    # Центрируем текст внутри сердца (в строке с текстом)
    # Заменяем одну из средних строк на текст с сердечками по бокам
    center_line = f"💗  {text}  💗"
    # Вставляем текст в 4-5 строку (середина сердца)
    lines.insert(5, center_line)
    
    return "\n".join(lines)

# --- Главный обработчик бизнес-сообщений ---
@router.business_message()
async def handle_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return

    owner_id = business_owners.get(message.business_connection_id)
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
    text = (message.text or "").strip()
    text_lower = text.lower()

    # === СОХРАНЯЕМ СООБЩЕНИЕ ДЛЯ СЛЕЖКИ ===
    if message.text or message.caption:
        if message.business_connection_id not in tracked_messages:
            tracked_messages[message.business_connection_id] = {}
        
        tracked_messages[message.business_connection_id][message.message_id] = {
            "text": message.text or message.caption,
            "user_id": user_id,
            "user_name": message.from_user.full_name if message.from_user else "Неизвестный",
            "chat_id": chat_id
        }
        # Ограничиваем размер кэша (чтобы не жрал память)
        if len(tracked_messages[message.business_connection_id]) > 1000:
            oldest = list(tracked_messages[message.business_connection_id].keys())[0]
            del tracked_messages[message.business_connection_id][oldest]

    # === 1. Обработка команд владельца ===
    if user_id == owner_id:
        
        # --- .mute ---
        if text_lower == ".mute":
            muted_chats[chat_id] = True
            await message.answer("🔇 Мут включён.")
            return
            
        # --- .unmute ---
        elif text_lower == ".unmute":
            muted_chats[chat_id] = False
            await message.answer("🔊 Мут выключен.")
            return

        # --- .help ---
        elif text_lower == ".help":
            await message.answer(
                "📋 **Команды:**\n"
                "`.mute` / `.unmute` — мут\n"
                "`.spam [кол-во] [текст]` — спам\n"
                "`.l [текст]` — сердечко"
            )
            return

        # --- .spam [кол-во] [текст] с прогресс-баром ---
        elif text_lower.startswith(".spam "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                await message.answer("❌ Формат: `.spam 5 Привет`")
                return
            try:
                count = int(parts[1])
                if count > 100:
                    await message.answer("❌ Максимум 100.")
                    return
                spam_text = parts[2]
            except ValueError:
                await message.answer("❌ Первый аргумент должен быть числом.")
                return

            # Отправляем сообщение с прогресс-баром
            status_msg = await message.answer("📤 Отправка: [░░░░░░░░░░] 0%")
            bar_length = 10
            
            for i in range(1, count + 1):
                try:
                    await message.answer(spam_text)
                    await asyncio.sleep(0.15) # Пауза чтобы не забанили
                    
                    # Обновляем прогресс-бар каждые 10% или на последнем
                    if i % max(1, count // 10) == 0 or i == count:
                        percent = int((i / count) * 100)
                        filled = int(bar_length * i / count)
                        bar = "█" * filled + "░" * (bar_length - filled)
                        try:
                            await status_msg.edit_text(f"📤 Отправка: [{bar}] {percent}%")
                        except Exception:
                            pass
                except Exception as e:
                    logging.error(f"Ошибка спама: {e}")
                    break
            
            # Удаляем сообщение-статус после завершения
            try:
                await status_msg.delete()
            except Exception:
                pass
            return

        # --- .l [текст] (сердечко) ---
        elif text_lower.startswith(".l "):
            heart_text = text[3:].strip()
            if not heart_text:
                await message.answer("❌ Формат: `.l Люблю тебя`")
                return
            try:
                await message.answer(make_heart_text(heart_text))
            except Exception as e:
                logging.error(f"Ошибка отправки сердца: {e}")
            return

    # === 2. Режим мута (удаление сообщений других) ===
    if muted_chats.get(chat_id, False) and user_id != owner_id:
        try:
            await bot.delete_business_messages(
                business_connection_id=message.business_connection_id,
                message_ids=[message.message_id]
            )
            logging.info(f"Удалено сообщение {message.message_id} от {user_id}")
        except Exception as e:
            logging.error(f"Не удалось удалить: {e}")

# --- Слежка за изменёнными сообщениями ---
@router.edited_business_message()
async def handle_edited_business_message(message: Message, bot: Bot):
    """Срабатывает, когда сообщение в бизнес-чате было изменено."""
    if not message.business_connection_id:
        return

    tracked = tracked_messages.get(message.business_connection_id, {}).get(message.message_id)
    if not tracked:
        return

    old_text = tracked["text"]
    new_text = message.text or message.caption or "(без текста)"
    user_name = tracked["user_name"]

    try:
        # Отправляем уведомление в тот же чат
        await bot.send_message(
            chat_id=message.chat.id,
            text=(
                f"✏️ **Сообщение изменено**\n"
                f"👤 Пользователь: {user_name}\n"
                f"📝 Было: `{old_text[:200]}`\n"
                f"🆕 Стало: `{new_text[:200]}`"
            ),
            parse_mode="Markdown"
        )
    except Exception as e:
        logging.error(f"Не удалось отправить уведомление об изменении: {e}")

    # Обновляем сохранённый текст
    tracked_messages[message.business_connection_id][message.message_id]["text"] = new_text

# --- Слежка за удалёнными сообщениями ---
# В Telegram Bot API нет события "сообщение удалено", но есть событие
# "удаление сообщений" для бизнес-чатов через business_message, если бот имеет права.
# Telegram присылает специальное обновление, но в aiogram 3.x для бизнес-сообщений
# используется отдельный апдейт. Используем raw-обработчик.
from aiogram.types import Update
from aiogram import BaseMiddleware
from aiogram.types import BusinessMessagesDeleted

@router.business_message_deleted()
async def handle_deleted_business_messages(event: BusinessMessagesDeleted, bot: Bot):
    """Срабатывает, когда в бизнес-чате удаляется сообщение."""
    if not event.business_connection_id:
        return

    chat_id = event.chat.id
    for msg_id in event.message_ids:
        tracked = tracked_messages.get(event.business_connection_id, {}).get(msg_id)
        if tracked:
            user_name = tracked["user_name"]
            text = tracked["text"] or "(без текста)"
            try:
                await bot.send_message(
                    chat_id=chat_id,
                    text=(
                        f"🗑 **Сообщение удалено**\n"
                        f"👤 Пользователь: {user_name}\n"
                        f"📝 Текст: `{text[:300]}`"
                    ),
                    parse_mode="Markdown"
                )
            except Exception as e:
                logging.error(f"Не удалось отправить уведомление об удалении: {e}")

# --- Запуск ---
async def main():
    logging.info("Бот запущен...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
