import os
import asyncio
import logging
import random
import time
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    BusinessConnection, BusinessMessagesDeleted
)
from aiogram.enums import ParseMode

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не задан!")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

# --- Хранилища ---
muted_chats = {}
business_owners = {}
tracked_messages = {}
troll_mode = {}
games_state = {}

# --- Клавиатуры ---
def get_start_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Команды", callback_data="show_commands")]
    ])

# --- Обработчик подключения Business ---
@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    business_owners[connection.id] = connection.user.id
    logging.info(f"✅ Бот подключен: {connection.user.full_name}")

# --- /start (Работает везде) ---
@router.message(Command("start"))
async def cmd_start(message: Message):
    logging.info(f"Получена команда /start от {message.from_user.id}")
    await message.answer(
        "👋 Привет! Я работаю в режиме Секретаря.\nНажми на кнопку ниже, чтобы увидеть команды.",
        reply_markup=get_start_keyboard()
    )

# --- Меню команд ---
@router.callback_query(F.data == "show_commands")
async def show_commands(callback: CallbackQuery):
    commands_text = (
        "📋 **Доступные команды:**\n\n"
        "• `.mute` / `.unmute` — мут\n"
        "• `.spam [кол-во] [текст]` — спам\n"
        "• `.l [текст]` — сердечко\n"
        "• `.f [текст]` — печатная машинка\n"
        "• `.Troll` — режим тролля (30 сек)\n"
        "• `.help` — это меню\n\n"
        "🎮 **Игры:**\n"
        "• `.орел` / `.решка`\n"
        "• `.кости`\n"
        "• `.слова`\n"
        "• `.крестики`\n"
        "• `.корабли`"
    )
    await callback.message.answer(commands_text, parse_mode=ParseMode.MARKDOWN)
    await callback.answer()

# --- Генерация сердца ---
def make_heart_text(text: str) -> str:
    # Сердце слева, текст справа
    heart = (
        "  💝  💝  \n"
        " 💗💝💗💝💗 \n"
        "💗💝💗💝💗💝💗\n"
        "💗💝💗💝💗💝💗\n"
        " 💗💝💗💝💗💝 \n"
        "  💗💝💗💝💗  \n"
        "   💗💝💗💝   \n"
        "    💗💝💗    \n"
        "     💗💝     \n"
        "      💗      "
    )
    return f"<pre>{heart}</pre>\n\n{text}"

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
            logging.error(f"Ошибка получения подключения: {e}")
            return

    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None
    text = (message.text or "").strip()
    text_lower = text.lower()
    
    # === 1. Сохраняем сообщение (для слежки) ===
    if message.text or message.caption:
        if message.business_connection_id not in tracked_messages:
            tracked_messages[message.business_connection_id] = {}
        tracked_messages[message.business_connection_id][message.message_id] = {
            "text": message.text or message.caption,
            "user_id": user_id,
            "user_name": message.from_user.full_name if message.from_user else "Юзер",
            "chat_id": chat_id,
            "timestamp": time.time()
        }

    # === 2. Режим Тролля ===
    if user_id == owner_id and chat_id in troll_mode:
        if time.time() > troll_mode[chat_id]:
            del troll_mode[chat_id]
        else:
            await asyncio.sleep(0.5) # Ждём, чтобы сообщение успело отправиться
            try:
                troll_text = "".join(random.choice([c.upper(), c.lower(), f"{c}🤡", f"{c}🔥", f"{c}💀"]) for c in text)
                await bot.edit_message_text(
                    text=f"🤡 {troll_text}",
                    chat_id=chat_id,
                    message_id=message.message_id
                )
            except Exception as e:
                logging.error(f"Ошибка троллинга: {e}")
            return

    # === 3. Команды владельца ===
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
            troll_mode[chat_id] = time.time() + 30
            await message.answer("🤡 Режим Тролля включён на 30 секунд!")
            return
            
        # --- .spam ---
        elif text_lower.startswith(".spam "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                await message.answer("❌ Формат: `.spam 5 Привет`")
                return
            try:
                count = int(parts[1])
                if count > 50: count = 50
                spam_text = parts[2]
            except ValueError:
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
                    except Exception: pass
            
            # Удаляем сообщение со статусом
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
            if not heart_text: return
            await message.answer(make_heart_text(heart_text), parse_mode="HTML")
            return

        # --- .f ---
        elif text_lower.startswith(".f "):
            target_text = text[3:].strip()
            if not target_text: return
            try:
                status_msg = await message.answer("|")
                current_text = ""
                for char in target_text:
                    current_text += char
                    await status_msg.edit_text(f"{current_text}|")
                    await asyncio.sleep(0.2)
                await status_msg.edit_text(current_text)
            except Exception: pass
            return

        # --- ИГРЫ ---
        elif text_lower in [".орел", ".решка"]:
            result = random.choice(["Орел", "Решка"])
            await message.answer(f"🪙 Выпал **{result}**!")
            return
        elif text_lower == ".кости":
            await message.answer(f"🎲 Выпало число: **{random.randint(1, 6)}**")
            return
        elif text_lower == ".слова":
            await message.answer("📖 Игра в слова: Я говорю слово, ты пишешь на последнюю букву. Начинаем: **Арбуз**")
            return
        elif text_lower == ".крестики":
            await message.answer("❌⭕ Крестики-нолики: доска создана, но нужно писать логику.")
            return
        elif text_lower == ".корабли":
            await message.answer("🚢 Морской бой: поле 10x10 создано.")
            return

    # === 4. Мут (удаление) ===
    if muted_chats.get(chat_id, False) and user_id != owner_id:
        try:
            await bot.delete_business_messages(
                business_connection_id=message.business_connection_id,
                message_ids=[message.message_id]
            )
        except Exception as e:
            logging.error(f"Ошибка удаления при муте: {e}")

# --- Отслеживание ИЗМЕНЕНИЙ ---
@router.edited_business_message()
async def handle_edited_business_message(message: Message, bot: Bot):
    if not message.business_connection_id: return
    tracked = tracked_messages.get(message.business_connection_id, {}).get(message.message_id)
    if not tracked: return
    
    old_text = tracked["text"]
    new_text = message.text or message.caption or "(без текста)"
    
    try:
        await bot.send_message(
            chat_id=message.chat.id,
            text=f"✏️ **Сообщение изменено**\n👤 {tracked['user_name']}\n📝 Было: `{old_text[:100]}`\n🆕 Стало: `{new_text[:100]}`",
            parse_mode="Markdown"
        )
    except Exception as e:
        logging.error(f"Ошибка уведомления об изменении: {e}")
    
    tracked_messages[message.business_connection_id][message.message_id]["text"] = new_text

# --- Отслеживание УДАЛЕНИЙ ---
@router.deleted_business_messages()
async def handle_deleted_business_messages(event: BusinessMessagesDeleted, bot: Bot):
    if not event.business_connection_id: return
    for msg_id in event.message_ids:
        tracked = tracked_messages.get(event.business_connection_id, {}).get(msg_id)
        if tracked:
            try:
                await bot.send_message(
                    chat_id=event.chat.id,
                    text=f"🗑 **Сообщение удалено**\n👤 {tracked['user_name']}\n📝 Текст: `{tracked['text'][:100]}`",
                    parse_mode="Markdown"
                )
            except Exception as e:
                logging.error(f"Ошибка уведомления об удалении: {e}")

# --- Запуск ---
async def main():
    logging.info("Бот запущен...")
    # skip_updates=True предотвращает обработку старых сообщений, 
    # которые накопились, пока бот был выключен (частая причина конфликтов)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
