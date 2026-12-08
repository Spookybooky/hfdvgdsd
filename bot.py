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
tracked_messages = {}  # {conn_id: {msg_id: {text, user_id, user_name, chat_id, chat_title, timestamp}}}
troll_mode = {}
games_state = {}
word_games = {}  # {chat_id: {"last_word": str, "used": set, "turn_user_id": int | None, "owner_id": int}}

WORDS_LIST = [
    "арбуз", "зебра", "апельсин", "носорог", "город", "дом", "море", "енот",
    "тигр", "ракета", "ананас", "слон", "ночь", "часы", "сыр", "рыба",
    "акула", "автобус", "самолет", "телефон", "ноутбук", "космос", "солнце",
    "экран", "нож", "жираф", "флаг", "гора", "аист", "торт", "танец", "цирк"
]


# --- Фоновая очистка старых сообщений из кэша ---
async def cleanup_tracked_messages():
    """Раз в минуту удаляет из памяти записи старше 2 часов."""
    while True:
        await asyncio.sleep(60)
        now = time.time()
        for conn_id in list(tracked_messages.keys()):
            msgs = tracked_messages[conn_id]
            expired = [mid for mid, data in msgs.items() if now - data["timestamp"] > 7200]
            for mid in expired:
                del msgs[mid]
            if not msgs:
                del tracked_messages[conn_id]


# --- Помощники ---
async def get_owner_id(bot: Bot, conn_id: str) -> int | None:
    if conn_id in business_owners:
        return business_owners[conn_id]
    try:
        conn = await bot.get_business_connection(conn_id)
        business_owners[conn_id] = conn.user.id
        return conn.user.id
    except Exception as e:
        logging.error(f"Ошибка получения business_connection {conn_id}: {e}")
        return None


async def safe_delete_business_msg(bot: Bot, conn_id: str, msg_id: int) -> bool:
    try:
        await bot.delete_business_messages(
            business_connection_id=conn_id,
            message_ids=[msg_id]
        )
        return True
    except Exception as e:
        logging.warning(f"Не удалось удалить сообщение {msg_id} (conn={conn_id}): {e}")
        return False


def make_heart_text(text: str) -> str:
    # Белые квадраты имеют ту же ширину, что и красные сердечки, поэтому форма не съезжает влево
    heart = (
        "⬜❤️❤️⬜❤️❤️⬜\n"
        "❤️❤️❤️❤️❤️❤️❤️\n"
        "❤️❤️❤️❤️❤️❤️❤️\n"
        "⬜❤️❤️❤️❤️❤️⬜\n"
        "⬜⬜❤️❤️❤️⬜⬜\n"
        "⬜⬜⬜❤️⬜⬜⬜"
    )
    return f"{heart}\n\n{text}"


def get_commands_text() -> str:
    return (
        "📋 Доступные команды:\n\n"
        "• .mute / .unmute — автоудаление сообщений в чате\n"
        "• .spam [кол-во] [текст] — быстрый спам (до 50)\n"
        "• .l [текст] — ровное сердечко с текстом\n"
        "• .f [текст] — эффект печатной машинки\n"
        "• .troll — режим тролля (30 сек: многократно уродует твои сообщения)\n"
        "• .help — это меню\n\n"
        "🎮 Игры (строго по очереди с собеседником):\n"
        "• .or — орёл или решка\n"
        "• .b — кости\n"
        "• .w — игра в слова (стоп — .w stop)\n"
        "• .x — крестики-нолики\n"
        "• .s — морской бой"
    )


def get_start_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Команды", callback_data="show_commands")]
    ])


# --- Эффект тролля: многократное редактирование сообщения ---
async def troll_edit_loop(bot: Bot, conn_id: str, chat_id: int, msg_id: int, original_text: str):
    glitch_emojis = ["🤡", "💀", "🔥", "👹", "🤪", "💩", "👾", "⚡"]
    zalgo_marks = ["̷", "̸", "̶", "̴", "̵"]

    def distort(s: str, level: int) -> str:
        out = []
        for ch in s:
            if ch == " ":
                out.append(random.choice([" ", "  ", f" {random.choice(glitch_emojis)} "]))
                continue
            c = ch.upper() if random.random() < 0.5 else ch.lower()
            if level >= 2 and random.random() < 0.45:
                c += random.choice(zalgo_marks)
            if level >= 3 and random.random() < 0.25:
                c += random.choice(glitch_emojis)
            out.append(c)
        prefix = random.choice(glitch_emojis)
        suffix = random.choice(glitch_emojis)
        return f"{prefix} {''.join(out)} {suffix}"

    # 6 быстрых циклов искажения одного и того же сообщения без удаления
    for step in range(1, 7):
        await asyncio.sleep(0.45)
        try:
            new_body = distort(original_text, level=min(step, 3))
            await bot.edit_message_text(
                business_connection_id=conn_id,
                chat_id=chat_id,
                message_id=msg_id,
                text=new_body[:4000]
            )
        except Exception as e:
            logging.warning(f"Ошибка edit_message_text в режиме тролля (шаг {step}): {e}")
            break


# --- Подключение бизнес-аккаунта ---
@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    business_owners[connection.id] = connection.user.id
    logging.info(f"✅ Бот подключен: {connection.user.full_name} (ID: {connection.user.id})")
    try:
        await bot.send_message(
            chat_id=connection.user.id,
            text="✅ Бизнес-аккаунт подключён! Сюда будут приходить уведомления об удалённых и изменённых сообщениях."
        )
    except Exception as e:
        logging.warning(f"Не удалось отправить приветствие владельцу в ЛС: {e}")


@router.message(Command("start"))
async def cmd_start(message: Message):
    await message.answer(
        "👋 Привет! Я работаю в режиме Секретаря.\n"
        "Уведомления об удалённых и изменённых сообщениях из твоих бизнес-чатов будут приходить прямо сюда.\n\n"
        "Нажми на кнопку ниже, чтобы увидеть команды.",
        reply_markup=get_start_keyboard()
    )


@router.callback_query(F.data == "show_commands")
async def show_commands(callback: CallbackQuery):
    await callback.message.answer(get_commands_text())
    await callback.answer()


# --- Вспомогательные функции для игр ---
def build_ttt_keyboard(board: list[str]) -> InlineKeyboardMarkup:
    rows = []
    for r in range(3):
        row = []
        for c in range(3):
            idx = r * 3 + c
            cell = board[idx] if board[idx] != " " else "⬜"
            row.append(InlineKeyboardButton(text=cell, callback_data=f"ttt_{idx}"))
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def check_ttt_winner(board: list[str]) -> str | None:
    wins = [
        (0, 1, 2), (3, 4, 5), (6, 7, 8),
        (0, 3, 6), (1, 4, 7), (2, 5, 8),
        (0, 4, 8), (2, 4, 6)
    ]
    for a, b, c in wins:
        if board[a] != " " and board[a] == board[b] == board[c]:
            return board[a]
    if " " not in board:
        return "draw"
    return None


def build_battleship_keyboard(hits: set[int], misses: set[int]) -> InlineKeyboardMarkup:
    rows = []
    for r in range(5):
        row = []
        for c in range(5):
            idx = r * 5 + c
            if idx in hits:
                label = "💥"
            elif idx in misses:
                label = "💦"
            else:
                label = "🌊"
            row.append(InlineKeyboardButton(text=label, callback_data=f"bs_{idx}"))
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_next_letter(word: str) -> str:
    for ch in reversed(word.lower()):
        if ch not in ("ь", "ъ", "ы", "й"):
            return ch
    return word[-1].lower()


# --- Главный обработчик бизнес-сообщений ---
@router.business_message()
async def handle_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return

    conn_id = message.business_connection_id
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return

    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None
    user_name = message.from_user.full_name if message.from_user else "Юзер"
    chat_title = message.chat.full_name or message.chat.title or str(chat_id)
    content = message.text or message.caption
    text = (message.text or "").strip()
    text_lower = text.lower()

    # 1. Сохраняем сообщение в кэш для отслеживания удалений и правок
    if content or message.photo or message.video or message.voice or message.sticker or message.document:
        if not content:
            if message.photo:
                content = "[Фото]"
            elif message.video:
                content = "[Видео]"
            elif message.voice:
                content = "[Голосовое сообщение]"
            elif message.sticker:
                content = f"[Стикер {message.sticker.emoji or ''}]".strip()
            elif message.document:
                content = f"[Файл: {message.document.file_name or 'документ'}]"
            else:
                content = "[Медиафайл]"

        tracked_messages.setdefault(conn_id, {})[message.message_id] = {
            "text": content,
            "user_id": user_id,
            "user_name": user_name,
            "chat_id": chat_id,
            "chat_title": chat_title,
            "timestamp": time.time()
        }

    # 2. Режим тролля (НЕ удаляет сообщение, а многократно изменяет его прямо в чате)
    if user_id == owner_id and chat_id in troll_mode:
        if time.time() > troll_mode[chat_id]:
            del troll_mode[chat_id]
        elif text and not text_lower.startswith("."):
            asyncio.create_task(
                troll_edit_loop(bot, conn_id, chat_id, message.message_id, text)
            )
            return

    # 3. Активная игра в слова в этом чате (строго по очереди: владелец <-> собеседник)
    if chat_id in word_games and text and not text_lower.startswith("."):
        game = word_games[chat_id]
        # Проверяем, чья сейчас очередь
        if game["turn"] == "owner" and user_id != game["owner_id"]:
            return
        if game["turn"] == "opponent" and user_id == game["owner_id"]:
            await message.answer("⏳ Сейчас ход собеседника! Подожди его слово.")
            return

        expected_letter = get_next_letter(game["last_word"])
        candidate = text_lower.split()[0].strip(".,!?")
        if candidate.startswith(expected_letter) and candidate not in game["used"]:
            game["used"].add(candidate)
            game["last_word"] = candidate
            game["turn"] = "opponent" if user_id == game["owner_id"] else "owner"
            next_char = get_next_letter(candidate).upper()
            who_next = "собеседника" if game["turn"] == "opponent" else "владельца"
            await message.answer(
                f"✅ Слово <b>{candidate.capitalize()}</b> принято!\n"
                f"Теперь ход <b>{who_next}</b> на букву «<b>{next_char}</b>».",
                parse_mode="HTML"
            )
        else:
            await message.answer(
                f"❌ Нужно новое слово на букву «<b>{expected_letter.upper()}</b>» (остановить: <code>.w stop</code>).",
                parse_mode="HTML"
            )
        return

    # 4. Команды владельца
    if user_id == owner_id:
        if text_lower == ".help":
            await message.answer(get_commands_text())
            return

        elif text_lower == ".mute":
            muted_chats[chat_id] = True
            await message.answer("🔇 Мут включён.")
            return

        elif text_lower == ".unmute":
            muted_chats[chat_id] = False
            await message.answer("🔊 Мут выключен.")
            return

        elif text_lower == ".troll":
            troll_mode[chat_id] = time.time() + 30
            await message.answer("🤡 Режим Тролля включён на 30 секунд! Твои сообщения будут меняться прямо на глазах.")
            return

        elif text_lower.startswith(".spam "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                await message.answer("❌ Формат: .spam 5 Привет")
                return
            try:
                count = min(max(int(parts[1]), 1), 50)
                spam_text = parts[2]
            except ValueError:
                await message.answer("❌ Количество должно быть числом.")
                return

            await safe_delete_business_msg(bot, conn_id, message.message_id)
            # Отправляем без лишнего прогресс-бара и с минимальной задержкой для максимальной скорости
            for _ in range(count):
                try:
                    await message.answer(spam_text)
                    await asyncio.sleep(0.03)
                except Exception as e:
                    logging.warning(f"Пауза при спаме из-за лимита Telegram: {e}")
                    await asyncio.sleep(1.0)
            return

        elif text_lower.startswith(".l "):
            heart_text = text[3:].strip()
            if not heart_text:
                return
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            await message.answer(make_heart_text(heart_text))
            return

        elif text_lower.startswith(".f "):
            target_text = text[3:].strip()
            if not target_text:
                return
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            try:
                status_msg = await message.answer("|")
                current_text = ""
                for char in target_text:
                    current_text += char
                    await status_msg.edit_text(f"{current_text}|")
                    await asyncio.sleep(0.15)
                await status_msg.edit_text(current_text)
            except Exception:
                pass
            return

        # --- ИГРЫ (строго против собеседника) ---
        elif text_lower == ".or":
            games_state[chat_id] = {
                "game": "or",
                "owner_id": owner_id,
                "opponent_id": None,
                "p1": None,
                "p2": None,
                "turn": "owner"
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(text="🦅 Орёл", callback_data="or_p1_heads"),
                    InlineKeyboardButton(text="🪙 Решка", callback_data="or_p1_tails")
                ]
            ])
            await message.answer("🪙 Игра «Орёл или Решка»!\nХод владельца — выбирай сторону:", reply_markup=kb)
            return

        elif text_lower == ".b":
            games_state[chat_id] = {
                "game": "b",
                "owner_id": owner_id,
                "opponent_id": None,
                "p1": None,
                "p2": None,
                "turn": "owner"
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🎲 Бросить кубик (Владелец)", callback_data="b_p1")]
            ])
            await message.answer("🎲 Игра в Кости!\nХод владельца — бросай кубик:", reply_markup=kb)
            return

        elif text_lower == ".w stop":
            if chat_id in word_games:
                del word_games[chat_id]
                await message.answer("🛑 Игра в слова остановлена.")
            return

        elif text_lower == ".w":
            start_word = random.choice(WORDS_LIST)
            word_games[chat_id] = {
                "last_word": start_word,
                "used": {start_word},
                "owner_id": owner_id,
                "turn": "opponent"
            }
            next_char = get_next_letter(start_word).upper()
            await message.answer(
                f"🔤 Игра в Слова началась!\n"
                f"Стартовое слово: <b>{start_word.capitalize()}</b>\n"
                f"Первым ходит <b>собеседник</b> на букву «<b>{next_char}</b>» (стоп: <code>.w stop</code>)",
                parse_mode="HTML"
            )
            return

        elif text_lower == ".x":
            board = [" "] * 9
            games_state[chat_id] = {
                "game": "ttt",
                "board": board,
                "owner_id": owner_id,
                "opponent_id": None,
                "turn_role": "owner",  # "owner" (❌) -> "opponent" (⭕)
                "turn_symbol": "❌"
            }
            await message.answer(
                "❌⭕ Крестики-нолики!\nХод владельца (❌):",
                reply_markup=build_ttt_keyboard(board)
            )
            return

        elif text_lower == ".s":
            ships = set(random.sample(range(25), 5))
            games_state[chat_id] = {
                "game": "bs",
                "ships": ships,
                "hits": set(),
                "misses": set(),
                "shots": 14,
                "owner_id": owner_id,
                "opponent_id": None,
                "turn_role": "owner",
                "scores": {"owner": 0, "opponent": 0}
            }
            await message.answer(
                "🚢 Морской бой (поле 5×5, спрятано 5 кораблей)!\n"
                "Стреляете по очереди! Сейчас ход <b>владельца</b>:",
                reply_markup=build_battleship_keyboard(set(), set()),
                parse_mode="HTML"
            )
            return

    # 5. Мут
    if muted_chats.get(chat_id, False) and user_id != owner_id:
        await safe_delete_business_msg(bot, conn_id, message.message_id)


# --- Проверка прав на ход (не даёт владельцу ходить за собеседника) ---
def can_player_act(state: dict, clicker_id: int) -> tuple[bool, str]:
    owner_id = state["owner_id"]
    turn_role = state.get("turn_role") or state.get("turn")

    if turn_role == "owner":
        if clicker_id != owner_id:
            return False, "⏳ Сейчас очередь владельца чата!"
        return True, ""

    # turn_role == "opponent"
    if clicker_id == owner_id:
        return False, "⏳ Сейчас очередь собеседника! Нельзя ходить за него."

    if state.get("opponent_id") is None:
        state["opponent_id"] = clicker_id
    elif clicker_id != state["opponent_id"]:
        return False, "🚫 В этой партии уже участвует другой игрок."

    return True, ""


# --- Инлайн-кнопки игр ---
@router.callback_query(
    F.data.startswith("or_p1_")
    | F.data.startswith("or_p2_")
    | (F.data == "b_p1")
    | (F.data == "b_p2")
    | F.data.startswith("ttt_")
    | F.data.startswith("bs_")
)
async def handle_game_callbacks(callback: CallbackQuery):
    chat_id = callback.message.chat.id
    clicker_id = callback.from_user.id
    data = callback.data
    state = games_state.get(chat_id)

    if not state:
        await callback.answer("Игра не найдена или уже завершена.", show_alert=True)
        return

    allowed, err_msg = can_player_act(state, clicker_id)
    if not allowed:
        await callback.answer(err_msg, show_alert=True)
        return

    # --- Орёл или решка ---
    if state["game"] == "or":
        names = {"heads": "Орёл", "tails": "Решка"}
        if data.startswith("or_p1_"):
            state["p1"] = data.split("_")[2]
            state["turn"] = "opponent"
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(text="🦅 Орёл", callback_data="or_p2_heads"),
                    InlineKeyboardButton(text="🪙 Решка", callback_data="or_p2_tails")
                ]
            ])
            await callback.message.edit_text(
                f"Владелец выбрал: <b>{names[state['p1']]}</b>\nТеперь очередь <b>собеседника</b>:",
                reply_markup=kb,
                parse_mode="HTML"
            )
            await callback.answer()

        elif data.startswith("or_p2_"):
            state["p2"] = data.split("_")[2]
            result = random.choice(["heads", "tails"])
            p1_win = state["p1"] == result
            p2_win = state["p2"] == result

            if p1_win and p2_win:
                winner = "Ничья (оба угадали)!"
            elif p1_win:
                winner = "Победил владелец!"
            elif p2_win:
                winner = "Победил собеседник!"
            else:
                winner = "Никто не угадал!"

            await callback.message.edit_text(
                f"🪙 Монетка брошена: <b>{names[result]}</b>\n"
                f"Владелец: {names[state['p1']]}\n"
                f"Собеседник: {names[state['p2']]}\n"
                f"Результат: <b>{winner}</b>",
                parse_mode="HTML"
            )
            del games_state[chat_id]
            await callback.answer()

    # --- Кости ---
    elif state["game"] == "b":
        if data == "b_p1":
            state["p1"] = random.randint(1, 6)
            state["turn"] = "opponent"
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🎲 Бросить кубик (Собеседник)", callback_data="b_p2")]
            ])
            await callback.message.edit_text(
                f"Владелец выбросил: <b>{state['p1']}</b>\nТеперь очередь <b>собеседника</b>:",
                reply_markup=kb,
                parse_mode="HTML"
            )
            await callback.answer()

        elif data == "b_p2":
            state["p2"] = random.randint(1, 6)
            if state["p1"] > state["p2"]:
                winner = "Победил владелец!"
            elif state["p2"] > state["p1"]:
                winner = "Победил собеседник!"
            else:
                winner = "Ничья!"

            await callback.message.edit_text(
                f"🎲 Владелец: <b>{state['p1']}</b>\n"
                f"🎲 Собеседник: <b>{state['p2']}</b>\n"
                f"Результат: <b>{winner}</b>",
                parse_mode="HTML"
            )
            del games_state[chat_id]
            await callback.answer()

    # --- Крестики-нолики ---
    elif state["game"] == "ttt":
        idx = int(data.split("_")[1])
        board = state["board"]
        if board[idx] != " ":
            await callback.answer("Клетка уже занята!")
            return

        board[idx] = state["turn_symbol"]
        winner = check_ttt_winner(board)
        if winner == "draw":
            await callback.message.edit_text(
                "❌⭕ Крестики-нолики — <b>Ничья!</b>",
                reply_markup=build_ttt_keyboard(board),
                parse_mode="HTML"
            )
            del games_state[chat_id]
        elif winner:
            win_name = "Владелец (❌)" if winner == "❌" else "Собеседник (⭕)"
            await callback.message.edit_text(
                f"❌⭕ Крестики-нолики — <b>Победил {win_name}!</b>",
                reply_markup=build_ttt_keyboard(board),
                parse_mode="HTML"
            )
            del games_state[chat_id]
        else:
            if state["turn_role"] == "owner":
                state["turn_role"] = "opponent"
                state["turn_symbol"] = "⭕"
                next_label = "Собеседник (⭕)"
            else:
                state["turn_role"] = "owner"
                state["turn_symbol"] = "❌"
                next_label = "Владелец (❌)"

            await callback.message.edit_text(
                f"❌⭕ Крестики-нолики!\nХод: <b>{next_label}</b>",
                reply_markup=build_ttt_keyboard(board),
                parse_mode="HTML"
            )
        await callback.answer()

    # --- Морской бой ---
    elif state["game"] == "bs":
        idx = int(data.split("_")[1])
        if idx in state["hits"] or idx in state["misses"]:
            await callback.answer("Сюда уже стреляли!")
            return

        shooter_role = state["turn_role"]
        state["shots"] -= 1
        if idx in state["ships"]:
            state["hits"].add(idx)
            state["scores"][shooter_role] += 1
            msg = "💥 Попадание!"
        else:
            state["misses"].add(idx)
            msg = "💦 Мимо!"

        left_ships = len(state["ships"] - state["hits"])
        s_own = state["scores"]["owner"]
        s_opp = state["scores"]["opponent"]

        if left_ships == 0 or state["shots"] <= 0:
            if s_own > s_opp:
                res = "Победил владелец!"
            elif s_opp > s_own:
                res = "Победил собеседник!"
            else:
                res = "Ничья!"

            await callback.message.edit_text(
                f"🏁 <b>Игра окончена! {res}</b>\n"
                f"Счёт — Владелец: {s_own} | Собеседник: {s_opp}",
                reply_markup=build_battleship_keyboard(state["hits"] | state["ships"], state["misses"]),
                parse_mode="HTML"
            )
            del games_state[chat_id]
        else:
            state["turn_role"] = "opponent" if shooter_role == "owner" else "owner"
            next_who = "собеседника" if state["turn_role"] == "opponent" else "владельца"
            await callback.message.edit_text(
                f"🚢 Морской бой! {msg}\n"
                f"Счёт — Владелец: {s_own} | Собеседник: {s_opp}\n"
                f"Осталось кораблей: {left_ships} | Выстрелов: {state['shots']}\n"
                f"Сейчас ход <b>{next_who}</b>:",
                reply_markup=build_battleship_keyboard(state["hits"], state["misses"]),
                parse_mode="HTML"
            )
        await callback.answer()


# --- Слежка за изменёнными сообщениями (отправка владельцу в ЛС) ---
@router.edited_business_message()
async def handle_edited_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return

    conn_id = message.business_connection_id
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return

    tracked = tracked_messages.get(conn_id, {}).get(message.message_id)
    old_text = tracked["text"] if tracked else "(не было в кэше)"
    new_text = message.text or message.caption or "(медиа/без текста)"
    who = tracked["user_name"] if tracked else (message.from_user.full_name if message.from_user else "Неизвестно")
    chat_title = tracked["chat_title"] if tracked else (message.chat.full_name or message.chat.title or str(message.chat.id))

    try:
        await bot.send_message(
            chat_id=owner_id,
            text=(
                f"✏️ <b>Сообщение изменено</b>\n"
                f"💬 Чат: {chat_title}\n"
                f"👤 От: {who}\n"
                f"📝 Было: {old_text[:400]}\n"
                f"🆕 Стало: {new_text[:400]}"
            ),
            parse_mode="HTML"
        )
    except Exception as e:
        logging.error(f"Ошибка отправки уведомления о редактировании владельцу: {e}")

    tracked_messages.setdefault(conn_id, {})[message.message_id] = {
        "text": new_text,
        "user_id": message.from_user.id if message.from_user else None,
        "user_name": who,
        "chat_id": message.chat.id,
        "chat_title": chat_title,
        "timestamp": time.time()
    }


# --- Слежка за удалёнными сообщениями (отправка владельцу в ЛС) ---
@router.deleted_business_messages()
async def handle_deleted_business_messages(event: BusinessMessagesDeleted, bot: Bot):
    if not event.business_connection_id:
        return

    conn_id = event.business_connection_id
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return

    chat_title = (
        event.chat.full_name or event.chat.title or str(event.chat.id)
        if getattr(event, "chat", None) else "Неизвестный чат"
    )

    for msg_id in event.message_ids:
        tracked = tracked_messages.get(conn_id, {}).pop(msg_id, None)
        if tracked:
            text_info = tracked["text"][:400]
            who = tracked["user_name"]
            chat_title = tracked.get("chat_title") or chat_title
        else:
            text_info = "(текст не сохранился в кэше — сообщение было отправлено до запуска/перезапуска бота)"
            who = "Неизвестно"

        try:
            await bot.send_message(
                chat_id=owner_id,
                text=(
                    f"🗑 <b>Сообщение удалено</b>\n"
                    f"💬 Чат: {chat_title}\n"
                    f"👤 От: {who}\n"
                    f"📝 Текст: {text_info}"
                ),
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Ошибка отправки уведомления об удалении владельцу: {e}")


# --- Запуск ---
async def main():
    logging.info("Бот запущен...")
    asyncio.create_task(cleanup_tracked_messages())
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(
        bot,
        allowed_updates=dp.resolve_used_update_types()
    )


if __name__ == "__main__":
    asyncio.run(main())
