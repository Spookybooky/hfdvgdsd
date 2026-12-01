import os
import asyncio
import logging
import random
import string
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    BusinessConnection, BusinessMessagesDeleted
)
from aiogram.enums import ChatType

# Настройка логирования
logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не задан в переменных окружения")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

# Хранилища состояний
muted_chats = {}
business_owners = {}
tracked_messages = {}
troll_mode = {} # {chat_id: time_end}

# Игровые состояния
games_state = {} # {chat_id: {game: str, state: dict}}

# --- Клавиатуры ---
def get_start_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Команды", callback_data="show_commands")]
    ])

# --- Обработчик подключения Business ---
@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    business_owners[connection.id] = connection.user.id
    logging.info(f"✅ Бот подключен: {connection.user.full_name} (ID: {connection.user.id})")

# --- Красивое сердечко (текст справа) ---
def make_heart_text(text: str) -> str:
    # Левая часть - сердечки
    heart_emoji = "💝💗"
    return f"{heart_emoji} {text}"

# --- Команды ---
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
        "• `.mute` / `.unmute` — мут\n"
        "• `.spam [кол-во] [текст]` — спам\n"
        "• `.l [текст]` — сердечко\n"
        "• `.f [текст]` — печатная машинка\n"
        "• `.Troll` — троллинг (30 сек)\n"
        "• `.help` — это меню\n\n"
        "🎮 **Игры:**\n"
        "• `.орел [ставка]` / `.решка [ставка]`\n"
        "• `.кости [ставка]` — угадай число 1-6\n"
        "• `.слова` — игра в слова\n"
        "• `.крестики` — крестики-нолики\n"
        "• `.корабли` — морской бой (упрощ.)"
    )
    await callback.message.answer(commands_text, parse_mode="Markdown")
    await callback.answer()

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
            logging.error(f"Ошибка получения бизнес-подключения: {e}")
            return

    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None
    text = (message.text or "").strip()
    text_lower = text.lower()
    
    # === СОХРАНЯЕМ ДЛЯ СЛЕЖКИ (ТОЛЬКО ЕСЛИ ЭТО НЕ КОМАНДЫ) ===
    if (message.text or message.caption) and not text.startswith("."):
        if message.business_connection_id not in tracked_messages:
            tracked_messages[message.business_connection_id] = {}
        tracked_messages[message.business_connection_id][message.message_id] = {
            "text": message.text or message.caption,
            "user_id": user_id,
            "user_name": message.from_user.full_name if message.from_user else "Неизвестный",
            "chat_id": chat_id
        }

    # === TROLL MODE ===
    if user_id == owner_id and chat_id in troll_mode:
        if asyncio.get_event_loop().time() > troll_mode[chat_id]:
            del troll_mode[chat_id]
        else:
            # Портим текст
            troll_text = "".join(random.choice([c.upper(), c.lower(), f"{c}🤡", f"{c}🔥"]) for c in text)
            try:
                await bot.delete_business_messages(
                    business_connection_id=message.business_connection_id,
                    message_ids=[message.message_id]
                )
                await message.answer(troll_text)
            except Exception:
                pass
            return

    # === КОМАНДЫ ВЛАДЕЛЬЦА ===
    if user_id == owner_id:
        if text_lower == ".mute":
            muted_chats[chat_id] = True
            await message.answer("🔇 Мут включён.")
            return
        elif text_lower == ".unmute":
            muted_chats[chat_id] = False
            await message.answer("🔊 Мут выключен.")
            return
        elif text_lower == ".troll":
            troll_mode[chat_id] = asyncio.get_event_loop().time() + 30
            await message.answer("🤡 Режим Тролля включён на 30 секунд! Ваши сообщения будут изменяться.")
            return
            
        # --- .spam ---
        elif text_lower.startswith(".spam "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                await message.answer("❌ Формат: `.spam 5 Привет`")
                return
            try:
                count = int(parts[1])
                if count > 50:
                    await message.answer("❌ Максимум 50.")
                    return
                spam_text = parts[2]
            except ValueError:
                await message.answer("❌ Первый аргумент должен быть числом.")
                return

            status_msg = await message.answer("📤 Отправка: [░░░░░░░░░░] 0%")
            for i in range(1, count + 1):
                await message.answer(spam_text)
                await asyncio.sleep(0.15)
                if i % max(1, count // 10) == 0 or i == count:
                    percent = int((i / count) * 100)
                    filled = int(10 * i / count)
                    bar = "█" * filled + "░" * (10 - filled)
                    try:
                        await status_msg.edit_text(f"📤 Отправка: [{bar}] {percent}%")
                    except Exception:
                        pass
            
            # УДАЛЕНИЕ СООБЩЕНИЯ-СТАТУСА
            try:
                await bot.delete_business_messages(
                    business_connection_id=message.business_connection_id,
                    message_ids=[status_msg.message_id]
                )
            except Exception as e:
                logging.error(f"Не удалось удалить статус: {e}")
            return

        # --- .l ---
        elif text_lower.startswith(".l "):
            heart_text = text[3:].strip()
            if not heart_text:
                await message.answer("❌ Формат: `.l Текст`")
                return
            await message.answer(make_heart_text(heart_text))
            return

        # --- .f (Печатная машинка) ---
        elif text_lower.startswith(".f "):
            target_text = text[3:].strip()
            if not target_text:
                await message.answer("❌ Формат: `.f Текст`")
                return
            try:
                status_msg = await message.answer("|")
                current_text = ""
                for char in target_text:
                    current_text += char
                    await status_msg.edit_text(f"{current_text}|")
                    await asyncio.sleep(0.3)
                await status_msg.edit_text(current_text)
            except Exception as e:
                logging.error(f"Ошибка .f: {e}")
            return

        # --- .help ---
        elif text_lower == ".help":
            await message.answer(
                "📋 **Команды:**\n"
                "`.mute` / `.unmute`\n"
                "`.spam 5 Привет`\n"
                "`.l Текст`\n"
                "`.f Текст`\n"
                "`.Troll`\n"
                "Игры: `.орел`, `.решка`, `.кости`, `.слова`, `.крестики`, `.корабли`"
            )
            return

        # === ИГРЫ ===
        elif text_lower in [".орел", ".решка"]:
            # Логика игры в орла/решку (упрощенная - бот кидает монетку)
            result = random.choice(["Орел", "Решка"])
            await message.answer(f"🪙 Монетка брошена... Выпал **{result}**!")
            return
            
        elif text_lower == ".кости":
            result = random.randint(1, 6)
            await message.answer(f"🎲 Выпало число: **{result}**")
            return
            
        elif text_lower == ".слова":
            await message.answer("📖 Игра в слова: Я говорю слово, ты пишешь слово на последнюю букву. Начинаем: **Арбуз**")
            return
            
        elif text_lower == ".крестики":
            board = "1️⃣ 2️⃣ 3️⃣\n4️⃣ 5️⃣ 6️⃣\n7️⃣ 8️⃣ 9️⃣"
            await message.answer(f"❌⭕ Крестики-нолики (упрощенно):\n{board}\n(Игра в разработке, но доска есть!)")
            return
            
        elif text_lower == ".корабли":
            await message.answer("🚢 Морской бой (упрощенно): Поле 10x10 создано. Напиши координаты, например: А5")
            return

    # === МУТ ===
    if muted_chats.get(chat_id, False) and user_id != owner_id:
        try:
            await bot.delete_business_messages(
                business_connection_id=message.business_connection_id,
                message_ids=[message.message_id]
            )
        except Exception as e:
            logging.error(f"Ошибка удаления: {e}")

# --- Обработчик изменения ---
@router.edited_business_message()
async def handle_edited_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return
    tracked = tracked_messages.get(message.business_connection_id, {}).get(message.message_id)
    if not tracked:
        return
    old_text = tracked["text"]
    new_text = message.text or message.caption or "(без текста)"
    user_name = tracked["user_name"]

    try:
        await bot.send_message(
            chat_id=message.chat.id,
            text=f"✏️ **Сообщение изменено**\n👤 {user_name}\n📝 Было: `{old_text[:100]}`\n🆕 Стало: `{new_text[:100]}`",
            parse_mode="Markdown"
        )
    except Exception as e:
        logging.error(f"Ошибка уведомления об изменении: {e}")
    tracked_messages[message.business_connection_id][message.message_id]["text"] = new_text

# --- Обработчик удаления ---
@router.deleted_business_messages()
async def handle_deleted_business_messages(event: BusinessMessagesDeleted, bot: Bot):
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
                    text=f"🗑 **Сообщение удалено**\n👤 {user_name}\n📝 Текст: `{text[:100]}`",
                    parse_mode="Markdown"
                )
            except Exception as e:
                logging.error(f"Ошибка уведомления об удалении: {e}")

async def main():
    logging.info("Бот запущен...")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
