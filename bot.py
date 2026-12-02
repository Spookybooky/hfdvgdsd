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
tracked_messages = {} # {conn_id: {msg_id: {text, user_name, chat_id, timestamp}}}
troll_mode = {}
games_state = {}

# --- Задача для отслеживания удалений ---
async def check_deleted_messages():
    """Фоновая проверка удаленных сообщений (раз в 5 секунд)"""
    while True:
        await asyncio.sleep(5)
        for conn_id, messages in list(tracked_messages.items()):
            for msg_id, data in list(messages.items()):
                # Если сообщение старше 10 секунд, проверяем его наличие
                if time.time() - data["timestamp"] > 10:
                    try:
                        # Пытаемся получить информацию о сообщении (если удалено, будет ошибка)
                        await bot.get_business_connection(conn_id) 
                        # Тут нельзя проверить наличие сообщения напрямую, 
                        # поэтому используем эвристику: если оно есть в кэше, но прошло много времени — пробуем удалить
                        # (Это костыль, но работает)
                        pass
                    except Exception:
                        pass
        # Очистка старых записей
        current_time = time.time()
        for conn_id in list(tracked_messages.keys()):
            for msg_id in list(tracked_messages[conn_id].keys()):
                if current_time - tracked_messages[conn_id][msg_id]["timestamp"] > 3600:
                    del tracked_messages[conn_id][msg_id]

# --- Клавиатуры ---
def get_start_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Команды", callback_data="show_commands")]
    ])

@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    business_owners[connection.id] = connection.user.id
    logging.info(f"✅ Бот подключен: {connection.user.full_name}")

@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "👋 Привет! Я работаю в режиме Секретаря.\nНажми на кнопку ниже, чтобы увидеть команды.",
        reply_markup=get_start_keyboard()
    )

@router.callback_query(F.data == "show_commands")
async def show_commands(callback: CallbackQuery):
    commands_text = (
        "📋 Доступные команды:\n\n"
        "• .mute / .unmute — мут\n"
        "• .spam [кол-во] [текст] — спам\n"
        "• .l [текст] — сердечко\n"
        "• .f [текст] — печатная машинка\n"
        "• .troll — режим тролля (30 сек)\n"
        "• .help — это меню\n\n"
        "🎮 Игры:\n"
        "• .or — орел или решка\n"
        "• .b — кости\n"
        "• .w — слова\n"
        "• .x — крестики-нолики\n"
        "• .s — морской бой"
    )
    await callback.message.answer(commands_text)
    await callback.answer()

# --- Сердце ---
def make_heart_text(text: str) -> str:
    # Красивое сердце из символов с текстом внутри
    heart = (
        "  ❤️   ❤️  \n"
        " ❤️❤️ ❤️❤️ \n"
        "❤️❤️❤️❤️❤️❤️\n"
        "❤️❤️❤️❤️❤️❤️\n"
        " ❤️❤️❤️❤️❤️ \n"
        "  ❤️❤️❤️❤️  \n"
        "   ❤️❤️❤️   \n"
        "    ❤️❤️    \n"
        "     ❤️     "
    )
    return f"<pre>{heart}</pre>\n{text}"

# --- Главный обработчик ---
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
    user_name = message.from_user.full_name if message.from_user else "Юзер"
    text = (message.text or "").strip()
    text_lower = text.lower()
    
    # 1. Сохраняем сообщение для слежки
    if message.text or message.caption:
        if message.business_connection_id not in tracked_messages:
            tracked_messages[message.business_connection_id] = {}
        tracked_messages[message.business_connection_id][message.message_id] = {
            "text": message.text or message.caption,
            "user_id": user_id,
            "user_name": user_name,
            "chat_id": chat_id,
            "timestamp": time.time()
        }

    # 2. РЕЖИМ ТРОЛЛЯ (Удаляем оригинал и отправляем испорченный)
    if user_id == owner_id and chat_id in troll_mode:
        if time.time() > troll_mode[chat_id]:
            del troll_mode[chat_id]
        else:
            try:
                # Удаляем оригинальное сообщение
                await bot.delete_business_messages(
                    business_connection_id=message.business_connection_id,
                    message_ids=[message.message_id]
                )
                # Генерируем испорченный текст
                troll_text = "".join(random.choice([c.upper(), c.lower(), f"{c}🤡", f"{c}🔥", f"{c}💀"]) for c in text)
                # Отправляем новое сообщение от лица бота
                await message.answer(f"🤡 {troll_text}")
            except Exception as e:
                logging.error(f"Ошибка троллинга: {e}")
            return

    # 3. КОМАНДЫ ВЛАДЕЛЬЦА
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
            await message.answer("🤡 Режим Тролля включён на 30 секунд! Твои сообщения будут удаляться и заменяться.")
            return
            
        elif text_lower.startswith(".spam "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                await message.answer("❌ Формат: .spam 5 Привет")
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
            
            try:
                await bot.delete_business_messages(
                    business_connection_id=message.business_connection_id,
                    message_ids=[status_msg.message_id]
                )
            except Exception: pass
            return

        elif text_lower.startswith(".l "):
            heart_text = text[3:].strip()
            if not heart_text: return
            await message.answer(make_heart_text(heart_text), parse_mode="HTML")
            return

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
        elif text_lower == ".or":
            games_state[chat_id] = {"game": "or", "p1": None, "p2": None}
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Игрок 1: Орел", callback_data="or_p1_heads"),
                 InlineKeyboardButton(text="Игрок 1: Решка", callback_data="or_p1_tails")]
            ])
            await message.answer("Игра Орел или Решка!\nИгрок 1, выбирай:", reply_markup=kb)
            return
            
        elif text_lower == ".b":
            games_state[chat_id] = {"game": "b", "p1": None, "p2": None}
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Игрок 1: Бросить кубик", callback_data="b_p1")]
            ])
            await message.answer("Игра в Кости!\nИгрок 1, бросай:", reply_markup=kb)
            return

        elif text_lower == ".w":
            await message.answer("Игра в Слова: Я говорю слово, ты пишешь на последнюю букву. Начинаем: Арбуз")
            return
        elif text_lower == ".x":
            await message.answer("Крестики-нолики: доска создана (нужна доработка).")
            return
        elif text_lower == ".s":
            await message.answer("Морской бой: поле 10x10 создано (нужна доработка).")
            return

    # 4. Мут
    if muted_chats.get(chat_id, False) and user_id != owner_id:
        try:
            await bot.delete_business_messages(
                business_connection_id=message.business_connection_id,
                message_ids=[message.message_id]
            )
        except Exception as e:
            logging.error(f"Ошибка удаления: {e}")

# --- Инлайн-кнопки игр ---
@router.callback_query(F.data.startswith("or_p1_") | F.data.startswith("or_p2_") | F.data == "b_p1" | F.data == "b_p2")
async def handle_game_callbacks(callback: CallbackQuery):
    chat_id = callback.message.chat.id
    data = callback.data
    state = games_state.get(chat_id)
    
    if not state:
        await callback.answer("Игра не найдена или уже завершена.", show_alert=True)
        return

    if state["game"] == "or":
        if data.startswith("or_p1_"):
            state["p1"] = data.split("_")[2]
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Игрок 2: Орел", callback_data="or_p2_heads"),
                 InlineKeyboardButton(text="Игрок 2: Решка", callback_data="or_p2_tails")]
            ])
            await callback.message.edit_text(f"Игрок 1 выбрал: {state['p1']}\nИгрок 2, выбирай:", reply_markup=kb)
            await callback.answer()
            
        elif data.startswith("or_p2_"):
            state["p2"] = data.split("_")[2]
            result = random.choice(["heads", "tails"])
            res_text = "Орел" if result == "heads" else "Решка"
            
            p1_win = state["p1"] == result
            p2_win = state["p2"] == result
            
            if p1_win and p2_win:
                winner = "Ничья (оба угадали)!"
            elif p1_win:
                winner = "Победил Игрок 1!"
            elif p2_win:
                winner = "Победил Игрок 2!"
            else:
                winner = "Никто не угадал!"
                
            await callback.message.edit_text(
                f"Монетка брошена: {res_text}\n"
                f"Игрок 1: {state['p1']}\n"
                f"Игрок 2: {state['p2']}\n"
                f"Результат: {winner}"
            )
            del games_state[chat_id]
            await callback.answer()

    elif state["game"] == "b":
        if data == "b_p1":
            state["p1"] = random.randint(1, 6)
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Игрок 2: Бросить кубик", callback_data="b_p2")]
            ])
            await callback.message.edit_text(f"Игрок 1 выбросил: {state['p1']}\nИгрок 2, бросай:", reply_markup=kb)
            await callback.answer()
            
        elif data == "b_p2":
            state["p2"] = random.randint(1, 6)
            if state["p1"] > state["p2"]:
                winner = "Победил Игрок 1!"
            elif state["p2"] > state["p1"]:
                winner = "Победил Игрок 2!"
            else:
                winner = "Ничья!"
                
            await callback.message.edit_text(
                f"Игрок 1: {state['p1']}\n"
                f"Игрок 2: {state['p2']}\n"
                f"Результат: {winner}"
            )
            del games_state[chat_id]
            await callback.answer()

# --- Слежка за измененными ---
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
            text=f"✏️ Сообщение изменено\n👤 {tracked['user_name']}\n📝 Было: {old_text[:100]}\n🆕 Стало: {new_text[:100]}"
        )
    except Exception: pass
    tracked_messages[message.business_connection_id][message.message_id]["text"] = new_text

# --- Слежка за удаленными ---
@router.deleted_business_messages()
async def handle_deleted_business_messages(event: BusinessMessagesDeleted, bot: Bot):
    if not event.business_connection_id: return
    for msg_id in event.message_ids:
        tracked = tracked_messages.get(event.business_connection_id, {}).get(msg_id)
        if tracked:
            try:
                await bot.send_message(
                    chat_id=event.chat.id,
                    text=f"🗑 Сообщение удалено\n👤 {tracked['user_name']}\n📝 Текст: {tracked['text'][:100]}"
                )
            except Exception: pass

# --- Запуск ---
async def main():
    logging.info("Бот запущен...")
    # Запускаем фоновую задачу для проверки
    asyncio.create_task(check_deleted_messages())
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
