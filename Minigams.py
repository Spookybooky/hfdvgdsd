import asyncio
import html as html_lib
import logging
import random
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

games_router = Router()

# Хранилища активных партий
games_state: dict[int, dict] = {}
word_games: dict[int, dict] = {}
game_locks: dict[int, asyncio.Lock] = {}

WORDS_LIST = [
    "арбуз", "зебра", "апельсин", "носорог", "город", "дом", "море", "енот",
    "тигр", "ракета", "ананас", "слон", "ночь", "часы", "сыр", "рыба",
    "акула", "автобус", "самолет", "телефон", "ноутбук", "космос", "солнце",
    "экран", "нож", "жираф", "флаг", "гора", "аист", "торт", "танец", "цирк",
    "камень", "нота", "альбом", "метро", "океан", "небо", "облако", "остров",
    "радио", "окно", "олень", "игла", "армия", "яблоко", "озеро", "орел"
]

RPS_ITEMS = {"rock": "🪨 Камень", "scissors": "✂️ Ножницы", "paper": "📄 Бумага"}


def get_lock(chat_id: int) -> asyncio.Lock:
    if chat_id not in game_locks:
        game_locks[chat_id] = asyncio.Lock()
    return game_locks[chat_id]


def format_user_tag(user) -> str:
    if not user:
        return "Игрок"
    if getattr(user, "username", None):
        return f"@{html_lib.escape(user.username)}"
    return f"<b>{html_lib.escape(user.full_name or 'Игрок')}</b>"


def format_victory_banner(game_title: str, winner_tag: str, loser_tag: str = "", extra: str = "") -> str:
    lines = [
        f"🏆 <b>ПОБЕДА В ИГРЕ «{game_title.upper()}»!</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"👑 Победитель: {winner_tag}",
    ]
    if loser_tag:
        lines.append(f"💀 Проигравший: {loser_tag}")
    if extra:
        lines.append(f"📊 {extra}")
    lines.append("━━━━━━━━━━━━━━━━━━")
    return "\n".join(lines)


def format_draw_banner(game_title: str, p1_tag: str, p2_tag: str, extra: str = "") -> str:
    lines = [
        f"🤝 <b>НИЧЬЯ В ИГРЕ «{game_title.upper()}»!</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"⚔️ {p1_tag}  🆚  {p2_tag}",
    ]
    if extra:
        lines.append(f"📊 {extra}")
    lines.append("━━━━━━━━━━━━━━━━━━")
    return "\n".join(lines)


def get_next_letter(word: str) -> str:
    for ch in reversed(word.lower()):
        if ch not in ("ь", "ъ", "ы", "й"):
            return ch
    return word[-1].lower()


def is_valid_russian_word(word: str) -> bool:
    if len(word) < 3:
        return False
    if not all("а" <= ch <= "я" or ch == "ё" for ch in word):
        return False
    vowels = set("аеёиоуыэюя")
    if not any(ch in vowels for ch in word):
        return False
    # Запрещаем спам одинаковыми буквами подряд (типа "оооо" или "аааа")
    if len(set(word)) < 2:
        return False
    for i in range(len(word) - 2):
        if word[i] == word[i + 1] == word[i + 2]:
            return False
    return True


def can_player_act(state: dict, clicker) -> tuple[bool, str]:
    p1_id = state["p1_id"]
    turn_role = state.get("turn_role") or state.get("turn")

    if turn_role == "p1":
        if clicker.id != p1_id:
            return False, f"⏳ Сейчас ход {state['p1_tag']}!"
        return True, ""

    if clicker.id == p1_id:
        return False, "⏳ Сейчас ход соперника! Нельзя ходить за него."

    if state.get("p2_id") is None:
        state["p2_id"] = clicker.id
        state["p2_tag"] = format_user_tag(clicker)
    elif clicker.id != state["p2_id"]:
        return False, f"🚫 В этой партии уже играет {state['p2_tag']}."

    return True, ""


# --- Клавиатуры ---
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
    wins = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6)]
    for a, b, c in wins:
        if board[a] != " " and board[a] == board[b] == board[c]:
            return board[a]
    return "draw" if " " not in board else None


def build_bs_setup_keyboard(ships: set[int], size: int = 5) -> InlineKeyboardMarkup:
    rows = []
    for r in range(size):
        row = []
        for c in range(size):
            idx = r * size + c
            label = "🚢" if idx in ships else "🌊"
            row.append(InlineKeyboardButton(text=label, callback_data=f"bsset_{idx}"))
        rows.append(row)
    rows.append([
        InlineKeyboardButton(text="🎲 Авто", callback_data="bsset_rand"),
        InlineKeyboardButton(text="✅ Готово", callback_data="bsset_done")
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_bs_battle_keyboard(hits: set[int], misses: set[int], size: int = 5) -> InlineKeyboardMarkup:
    rows = []
    for r in range(size):
        row = []
        for c in range(size):
            idx = r * size + c
            label = "💥" if idx in hits else ("💦" if idx in misses else "🌊")
            row.append(InlineKeyboardButton(text=label, callback_data=f"bsshot_{idx}"))
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


# --- Обработка текстовых команд игр и хода в «Словах» ---
async def handle_game_text(message: Message, owner_id: int) -> bool:
    chat_id = message.chat.id
    user = message.from_user
    user_id = user.id if user else None
    text = (message.text or "").strip()
    text_lower = text.lower()

    # 1. Активная игра в «Слова»
    if chat_id in word_games and text and not text_lower.startswith("."):
        game = word_games[chat_id]
        if game["turn"] == "p1" and user_id != game["p1_id"]:
            return True
        if game["turn"] == "p2":
            if user_id == game["p1_id"]:
                await message.answer(f"⏳ Сейчас ход соперника ({game.get('p2_tag') or 'второго игрока'})!")
                return True
            if game["p2_id"] is None:
                game["p2_id"] = user_id
                game["p2_tag"] = format_user_tag(user)
            elif user_id != game["p2_id"]:
                return True

        expected_letter = get_next_letter(game["last_word"])
        raw_tokens = text_lower.split()
        if len(raw_tokens) != 1:
            await message.answer("❌ Пиши только <b>одно</b> существительное без пробелов!", parse_mode="HTML")
            return True

        candidate = raw_tokens[0].strip(".,!?:;\"'()[]-").replace("ё", "е")
        if not is_valid_russian_word(candidate):
            await message.answer(
                f"❌ «<b>{html_lib.escape(candidate)}</b>» не похоже на полноценное слово (минимум 3 буквы, с гласными).\n"
                f"Назови слово на букву «<b>{expected_letter.upper()}</b>» (стоп: <code>.w stop</code>).",
                parse_mode="HTML"
            )
            return True

        if not candidate.startswith(expected_letter):
            await message.answer(
                f"❌ Слово должно начинаться на букву «<b>{expected_letter.upper()}</b>»!",
                parse_mode="HTML"
            )
            return True

        if candidate in game["used"]:
            await message.answer(
                f"⚠️ Слово «<b>{html_lib.escape(candidate.capitalize())}</b>» уже было! Придумай другое на «<b>{expected_letter.upper()}</b>».",
                parse_mode="HTML"
            )
            return True

        game["used"].add(candidate)
        game["last_word"] = candidate
        next_char = get_next_letter(candidate).upper()

        if game["turn"] == "p1":
            game["turn"] = "p2"
            nxt_tag = game.get("p2_tag") or "соперника"
        else:
            game["turn"] = "p1"
            nxt_tag = game["p1_tag"]

        await message.answer(
            f"✅ Слово <b>{html_lib.escape(candidate.capitalize())}</b> принято! (Всего слов: {len(game['used'])})\n"
            f"👉 Следующий ход: {nxt_tag} на букву «<b>{next_char}</b>»",
            parse_mode="HTML"
        )
        return True

    # 2. Запуск игр командами владельца
    if user_id != owner_id:
        return False

    p1_tag = format_user_tag(user)

    if text_lower == ".or":
        games_state[chat_id] = {
            "game": "or", "p1_id": owner_id, "p1_tag": p1_tag,
            "p2_id": None, "p2_tag": "Соперник", "p1": None, "turn": "p1"
        }
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🦅 Орёл", callback_data="or_p1_heads"),
            InlineKeyboardButton(text="🪙 Решка", callback_data="or_p1_tails")
        ]])
        await message.answer(f"🪙 <b>Орёл или Решка</b>\n{p1_tag} выбирает сторону:", reply_markup=kb, parse_mode="HTML")
        return True

    elif text_lower == ".b":
        games_state[chat_id] = {
            "game": "b", "p1_id": owner_id, "p1_tag": p1_tag,
            "p2_id": None, "p2_tag": "Соперник", "p1": None, "turn": "p1",
            "scores": {"p1": 0, "p2": 0}, "round": 1
        }
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎲 Бросить кубик", callback_data="b_p1")]])
        await message.answer(f"🎲 <b>Кости (до 3 побед) — Раунд 1</b>\nБросает {p1_tag}:", reply_markup=kb, parse_mode="HTML")
        return True

    elif text_lower == ".rps":
        games_state[chat_id] = {
            "game": "rps", "p1_id": owner_id, "p1_tag": p1_tag,
            "p2_id": None, "p2_tag": "Соперник", "p1": None, "turn": "p1"
        }
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🪨", callback_data="rps_p1_rock"),
            InlineKeyboardButton(text="✂️", callback_data="rps_p1_scissors"),
            InlineKeyboardButton(text="📄", callback_data="rps_p1_paper")
        ]])
        await message.answer(f"✊✌️✋ <b>Камень, ножницы, бумага</b>\nПервый выбор делает {p1_tag}:", reply_markup=kb, parse_mode="HTML")
        return True

    elif text_lower == ".duel":
        games_state[chat_id] = {
            "game": "duel", "p1_id": owner_id, "p1_tag": p1_tag,
            "p2_id": None, "p2_tag": None, "phase": "waiting", "session": random.randint(10000, 99999)
        }
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🤝 Принять дуэль", callback_data="duel_join")]])
        await message.answer(
            f"🤠 <b>Ковбойская дуэль!</b>\n{p1_tag} вызывает на дуэль! Соперник, жми кнопку:",
            reply_markup=kb, parse_mode="HTML"
        )
        return True

    elif text_lower == ".w stop":
        if chat_id in word_games:
            g = word_games.pop(chat_id)
            await message.answer(f"🛑 Игра в слова остановлена. Сыграно слов: <b>{len(g['used'])}</b>.", parse_mode="HTML")
        return True

    elif text_lower == ".w":
        start_word = random.choice(WORDS_LIST)
        word_games[chat_id] = {
            "last_word": start_word, "used": {start_word},
            "p1_id": owner_id, "p1_tag": p1_tag,
            "p2_id": None, "p2_tag": None, "turn": "p2"
        }
        next_char = get_next_letter(start_word).upper()
        await message.answer(
            f"🔤 <b>Игра в Слова!</b> ({p1_tag} 🆚 Соперник)\n"
            f"Стартовое слово: <b>{start_word.capitalize()}</b>\n"
            f"👉 Первым отвечает <b>соперник</b> на букву «<b>{next_char}</b>» (стоп: <code>.w stop</code>)",
            parse_mode="HTML"
        )
        return True

    elif text_lower == ".x":
        board = [" "] * 9
        games_state[chat_id] = {
            "game": "ttt", "board": board,
            "p1_id": owner_id, "p1_tag": p1_tag,
            "p2_id": None, "p2_tag": "Соперник",
            "turn_role": "p1", "turn_symbol": "❌"
        }
        await message.answer(
            f"❌⭕ <b>Крестики-нолики</b>\nХод {p1_tag} (❌):",
            reply_markup=build_ttt_keyboard(board), parse_mode="HTML"
        )
        return True

    elif text_lower == ".s":
        games_state[chat_id] = {
            "game": "bs", "size": 5, "phase": "setup_p1",
            "p1_id": owner_id, "p1_tag": p1_tag,
            "p2_id": None, "p2_tag": "Соперник",
            "p1_ships": set(), "p2_ships": set(),
            "p1_hits": set(), "p1_misses": set(),
            "p2_hits": set(), "p2_misses": set(),
            "turn_role": "p1"
        }
        await message.answer(
            f"🚢 <b>Морской бой (5×5) — Расстановка флота</b>\n"
            f"Игрок {p1_tag}, расставь <b>4 корабля</b> на поле (0/4) и нажми «✅ Готово»:",
            reply_markup=build_bs_setup_keyboard(set(), 5),
            parse_mode="HTML"
        )
        return True

    return False


# --- Обработка кнопок мини-игр ---
@games_router.callback_query(
    F.data.startswith("or_") | F.data.startswith("b_") | F.data.startswith("ttt_")
    | F.data.startswith("bsset_") | F.data.startswith("bsshot_")
    | F.data.startswith("rps_") | F.data.startswith("duel_")
)
async def handle_game_callbacks(callback: CallbackQuery):
    chat_id = callback.message.chat.id
    lock = get_lock(chat_id)

    async with lock:
        try:
            clicker = callback.from_user
            clicker_id = clicker.id
            clicker_tag = format_user_tag(clicker)
            data = callback.data
            state = games_state.get(chat_id)

            if not state:
                await callback.answer("Игра уже завершена или не найдена.", show_alert=True)
                return

            # --- 1. КОВБОЙСКАЯ ДУЭЛЬ (защита от одновременного нажатия и гонок) ---
            if state["game"] == "duel":
                if data == "duel_join":
                    if state["phase"] != "waiting":
                        await callback.answer("Дуэль уже началась!")
                        return
                    if clicker_id == state["p1_id"]:
                        await callback.answer("Ждём нажатия соперника!", show_alert=True)
                        return

                    state["p2_id"] = clicker_id
                    state["p2_tag"] = clicker_tag
                    state["phase"] = "countdown"
                    session_id = state["session"]

                    await callback.message.edit_text(
                        f"🤠 <b>Дуэль:</b> {state['p1_tag']}  🆚  {state['p2_tag']}\n"
                        f"⏳ Руки на кобуру... Ждите сигнал <b>ОГОНЬ!</b>",
                        parse_mode="HTML"
                    )
                    await callback.answer("Вызов принят!")

                    async def duel_timer(cid: int, sid: int, msg):
                        await asyncio.sleep(random.uniform(2.2, 4.5))
                        async with get_lock(cid):
                            st = games_state.get(cid)
                            if not st or st.get("game") != "duel" or st.get("session") != sid or st.get("phase") != "countdown":
                                return
                            st["phase"] = "fire"
                            kb = InlineKeyboardMarkup(inline_keyboard=[[
                                InlineKeyboardButton(text="🔫 ВЫСТРЕЛИТЬ!", callback_data="duel_shoot")
                            ]])
                            try:
                                await msg.edit_text(
                                    f"🔥 <b>ОГОНЬ! ЖМИ НА КУРОК!</b>\n{st['p1_tag']}  🆚  {st['p2_tag']}",
                                    reply_markup=kb, parse_mode="HTML"
                                )
                            except Exception:
                                pass

                    asyncio.create_task(duel_timer(chat_id, session_id, callback.message))
                    return

                elif data == "duel_shoot":
                    if clicker_id not in (state["p1_id"], state["p2_id"]):
                        await callback.answer("Ты не участвуешь в этой дуэли!", show_alert=True)
                        return
                    if state["phase"] == "done":
                        await callback.answer("Выстрел уже сделан!")
                        return
                    if state["phase"] != "fire":
                        await callback.answer("Рано! Жди команду ОГОНЬ!", show_alert=True)
                        return

                    state["phase"] = "done"
                    winner_tag = state["p1_tag"] if clicker_id == state["p1_id"] else state["p2_tag"]
                    loser_tag = state["p2_tag"] if clicker_id == state["p1_id"] else state["p1_tag"]
                    del games_state[chat_id]

                    await callback.message.edit_text(
                        format_victory_banner("Ковбойская дуэль", winner_tag, loser_tag, "Молниеносный выстрел! 🔫"),
                        parse_mode="HTML"
                    )
                    await callback.answer("Бах! 🎯")
                    return

            # --- 2. МОРСКОЙ БОЙ: ФАЗА РАССТАНОВКИ КОРАБЛЕЙ ---
            if state["game"] == "bs" and data.startswith("bsset_"):
                phase = state["phase"]
                size = state["size"]
                if phase == "setup_p1":
                    if clicker_id != state["p1_id"]:
                        await callback.answer(f"Сейчас корабли расставляет {state['p1_tag']}!", show_alert=True)
                        return
                    ships_key = "p1_ships"
                elif phase == "setup_p2":
                    if clicker_id == state["p1_id"]:
                        await callback.answer("Сейчас очередь соперника расставлять корабли!", show_alert=True)
                        return
                    if state["p2_id"] is None:
                        state["p2_id"] = clicker_id
                        state["p2_tag"] = clicker_tag
                    elif clicker_id != state["p2_id"]:
                        await callback.answer(f"Сейчас корабли расставляет {state['p2_tag']}!", show_alert=True)
                        return
                    ships_key = "p2_ships"
                else:
                    await callback.answer("Расстановка уже завершена!")
                    return

                ships: set[int] = state[ships_key]
                action = data.split("_", 1)[1]

                if action == "rand":
                    ships.clear()
                    ships.update(random.sample(range(size * size), 4))
                elif action == "done":
                    if len(ships) < 4:
                        await callback.answer(f"Нужно поставить ровно 4 корабля (сейчас {len(ships)}/4)!", show_alert=True)
                        return
                    if phase == "setup_p1":
                        state["phase"] = "setup_p2"
                        await callback.message.edit_text(
                            f"🚢 <b>Морской бой (5×5) — Расстановка флота</b>\n"
                            f"✅ {state['p1_tag']} расставил флот!\n"
                            f"Теперь <b>соперник</b> расставляет <b>4 корабля</b> (0/4) и жмёт «✅ Готово»:",
                            reply_markup=build_bs_setup_keyboard(set(), size),
                            parse_mode="HTML"
                        )
                    else:
                        state["phase"] = "battle"
                        state["turn_role"] = "p1"
                        await callback.message.edit_text(
                            f"⚔️ <b>Морской бой начался!</b>\n"
                            f"{state['p1_tag']}  🆚  {state['p2_tag']}\n"
                            f"🎯 Стреляет {state['p1_tag']} (поле соперника):",
                            reply_markup=build_bs_battle_keyboard(state["p1_hits"], state["p1_misses"], size),
                            parse_mode="HTML"
                        )
                    await callback.answer("Флот готов!")
                    return
                else:
                    idx = int(action)
                    if idx in ships:
                        ships.remove(idx)
                    else:
                        if len(ships) >= 4:
                            await callback.answer("Максимум 4 корабля! Убери один или нажми «✅ Готово».")
                            return
                        ships.add(idx)

                who_tag = state["p1_tag"] if phase == "setup_p1" else state["p2_tag"]
                await callback.message.edit_text(
                    f"🚢 <b>Морской бой (5×5) — Расстановка флота</b>\n"
                    f"Игрок {who_tag}, выбрано кораблей: <b>{len(ships)}/4</b>",
                    reply_markup=build_bs_setup_keyboard(ships, size),
                    parse_mode="HTML"
                )
                await callback.answer()
                return

            # --- Проверка очереди для остальных ходов ---
            allowed, err_msg = can_player_act(state, clicker)
            if not allowed:
                await callback.answer(err_msg, show_alert=True)
                return

            # --- 3. МОРСКОЙ БОЙ: ФАЗА СТРЕЛЬБЫ ---
            if state["game"] == "bs" and data.startswith("bsshot_"):
                if state["phase"] != "battle":
                    await callback.answer("Сначала завершите расстановку кораблей!")
                    return
                size = state["size"]
                idx = int(data.split("_", 1)[1])
                shooter = state["turn_role"]

                if shooter == "p1":
                    target_ships = state["p2_ships"]
                    my_hits, my_misses = state["p1_hits"], state["p1_misses"]
                    shooter_tag, defender_tag = state["p1_tag"], state["p2_tag"]
                else:
                    target_ships = state["p1_ships"]
                    my_hits, my_misses = state["p2_hits"], state["p2_misses"]
                    shooter_tag, defender_tag = state["p2_tag"], state["p1_tag"]

                if idx in my_hits or idx in my_misses:
                    await callback.answer("Сюда уже стреляли!")
                    return

                if idx in target_ships:
                    my_hits.add(idx)
                    shot_res = "💥 Попадание!"
                else:
                    my_misses.add(idx)
                    shot_res = "💦 Мимо!"

                left = len(target_ships - my_hits)
                if left == 0:
                    del games_state[chat_id]
                    await callback.message.edit_text(
                        format_victory_banner(
                            "Морской бой",
                            shooter_tag,
                            defender_tag,
                            f"Все 4 корабля {defender_tag} потоплены!"
                        ),
                        parse_mode="HTML"
                    )
                    await callback.answer("Победа! 🏆")
                    return

                state["turn_role"] = "p2" if shooter == "p1" else "p1"
                next_tag = state["p2_tag"] if state["turn_role"] == "p2" else state["p1_tag"]
                next_hits = state["p2_hits"] if state["turn_role"] == "p2" else state["p1_hits"]
                next_misses = state["p2_misses"] if state["turn_role"] == "p2" else state["p1_misses"]

                await callback.message.edit_text(
                    f"🚢 <b>Морской бой</b> | {shooter_tag}: {shot_res}\n"
                    f"Кораблей у {defender_tag} осталось: <b>{left}/4</b>\n"
                    f"🎯 Следующий выстрел: {next_tag}",
                    reply_markup=build_bs_battle_keyboard(next_hits, next_misses, size),
                    parse_mode="HTML"
                )
                await callback.answer()
                return

            # --- 4. ОРЁЛ ИЛИ РЕШКА ---
            if state["game"] == "or":
                names = {"heads": "🦅 Орёл", "tails": "🪙 Решка"}
                if data.startswith("or_p1_"):
                    choice = data.split("_")[2]
                    state["p1"] = choice
                    state["turn"] = "p2"
                    kb = InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="🦅 Орёл", callback_data="or_p2_heads"),
                        InlineKeyboardButton(text="🪙 Решка", callback_data="or_p2_tails")
                    ]])
                    await callback.message.edit_text(
                        f"🪙 {state['p1_tag']} выбрал: <b>{names[choice]}</b>\nТеперь выбирает <b>соперник</b>:",
                        reply_markup=kb, parse_mode="HTML"
                    )
                elif data.startswith("or_p2_"):
                    p2 = data.split("_")[2]
                    res = random.choice(["heads", "tails"])
                    p1_w, p2_w = state["p1"] == res, p2 == res
                    p1_t, p2_t = state["p1_tag"], state["p2_tag"]
                    del games_state[chat_id]

                    detail = f"Выпало: {names[res]} ({p1_t}: {names[state['p1']]}, {p2_t}: {names[p2]})"
                    if p1_w and not p2_w:
                        out = format_victory_banner("Орёл или Решка", p1_t, p2_t, detail)
                    elif p2_w and not p1_w:
                        out = format_victory_banner("Орёл или Решка", p2_t, p1_t, detail)
                    else:
                        out = format_draw_banner("Орёл или Решка", p1_t, p2_t, detail)

                    await callback.message.edit_text(out, parse_mode="HTML")
                await callback.answer()
                return

            # --- 5. КОСТИ ---
            if state["game"] == "b":
                if data == "b_p1":
                    state["p1"] = random.randint(1, 6)
                    state["turn"] = "p2"
                    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎲 Бросить кубик", callback_data="b_p2")]])
                    await callback.message.edit_text(
                        f"🎲 <b>Кости — Раунд {state['round']}</b> | Счёт {state['scores']['p1']}:{state['scores']['p2']}\n"
                        f"{state['p1_tag']} выбросил: <b>{state['p1']}</b>\nБросает <b>соперник</b>:",
                        reply_markup=kb, parse_mode="HTML"
                    )
                elif data == "b_p2":
                    p2 = random.randint(1, 6)
                    p1 = state["p1"]
                    p1_t, p2_t = state["p1_tag"], state["p2_tag"]
                    if p1 > p2:
                        state["scores"]["p1"] += 1
                        r_msg = f"Раунд за {p1_t}!"
                    elif p2 > p1:
                        state["scores"]["p2"] += 1
                        r_msg = f"Раунд за {p2_t}!"
                    else:
                        r_msg = "Ничья в раунде!"

                    s1, s2 = state["scores"]["p1"], state["scores"]["p2"]
                    if s1 >= 3 or s2 >= 3:
                        del games_state[chat_id]
                        win_t, lose_t = (p1_t, p2_t) if s1 > s2 else (p2_t, p1_t)
                        await callback.message.edit_text(
                            format_victory_banner("Кости", win_t, lose_t, f"Финальный счёт: {s1} : {s2}"),
                            parse_mode="HTML"
                        )
                    else:
                        state["round"] += 1
                        state["turn"] = "p1"
                        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎲 Бросить кубик", callback_data="b_p1")]])
                        await callback.message.edit_text(
                            f"🎲 Бросок: {p1_t} (<b>{p1}</b>) vs {p2_t} (<b>{p2}</b>) — {r_msg}\n"
                            f"Счёт: <b>{s1} : {s2}</b> (до 3 побед)\nРаунд {state['round']} — бросает {p1_t}:",
                            reply_markup=kb, parse_mode="HTML"
                        )
                await callback.answer()
                return

            # --- 6. КАМЕНЬ, НОЖНИЦЫ, БУМАГА ---
            if state["game"] == "rps":
                if data.startswith("rps_p1_"):
                    state["p1"] = data.split("_")[2]
                    state["turn"] = "p2"
                    kb = InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="🪨", callback_data="rps_p2_rock"),
                        InlineKeyboardButton(text="✂️", callback_data="rps_p2_scissors"),
                        InlineKeyboardButton(text="📄", callback_data="rps_p2_paper")
                    ]])
                    await callback.message.edit_text(
                        f"✊✌️✋ {state['p1_tag']} сделал выбор!\nТеперь выбирает <b>соперник</b>:",
                        reply_markup=kb, parse_mode="HTML"
                    )
                elif data.startswith("rps_p2_"):
                    p2 = data.split("_")[2]
                    p1 = state["p1"]
                    p1_t, p2_t = state["p1_tag"], state["p2_tag"]
                    beats = {"rock": "scissors", "scissors": "paper", "paper": "rock"}
                    del games_state[chat_id]

                    detail = f"{p1_t}: {RPS_ITEMS[p1]} | {p2_t}: {RPS_ITEMS[p2]}"
                    if p1 == p2:
                        out = format_draw_banner("Камень, ножницы, бумага", p1_t, p2_t, detail)
                    elif beats[p1] == p2:
                        out = format_victory_banner("Камень, ножницы, бумага", p1_t, p2_t, detail)
                    else:
                        out = format_victory_banner("Камень, ножницы, бумага", p2_t, p1_t, detail)

                    await callback.message.edit_text(out, parse_mode="HTML")
                await callback.answer()
                return

            # --- 7. КРЕСТИКИ-НОЛИКИ ---
            if state["game"] == "ttt":
                idx = int(data.split("_")[1])
                board = state["board"]
                if board[idx] != " ":
                    await callback.answer("Клетка уже занята!")
                    return
                board[idx] = state["turn_symbol"]
                winner = check_ttt_winner(board)
                p1_t, p2_t = state["p1_tag"], state["p2_tag"]

                if winner == "draw":
                    del games_state[chat_id]
                    await callback.message.edit_text(
                        format_draw_banner("Крестики-нолики", f"{p1_t} (❌)", f"{p2_t} (⭕)"),
                        parse_mode="HTML"
                    )
                elif winner:
                    del games_state[chat_id]
                    win_t, lose_t = (f"{p1_t} (❌)", f"{p2_t} (⭕)") if winner == "❌" else (f"{p2_t} (⭕)", f"{p1_t} (❌)")
                    await callback.message.edit_text(
                        format_victory_banner("Крестики-нолики", win_t, lose_t),
                        parse_mode="HTML"
                    )
                else:
                    if state["turn_role"] == "p1":
                        state["turn_role"], state["turn_symbol"], nxt = "p2", "⭕", f"{p2_t} (⭕)"
                    else:
                        state["turn_role"], state["turn_symbol"], nxt = "p1", "❌", f"{p1_t} (❌)"
                    await callback.message.edit_text(
                        f"❌⭕ <b>Крестики-нолики</b>\nХод: {nxt}",
                        reply_markup=build_ttt_keyboard(board), parse_mode="HTML"
                    )
                await callback.answer()
                return

        except Exception as e:
            logging.error(f"Ошибка в мини-игре {callback.data}: {e}")
            await callback.answer("⚠️ Действие недоступно, попробуй ещё раз.")
