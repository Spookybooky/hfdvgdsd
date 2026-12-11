import asyncio
import random
import re
import time
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

games_router = Router()

# Хранилища активных игровых сессий в памяти
ttt_games = {}      # .x — Крестики-нолики 3x3
bs_games = {}       # .s — Морской бой 5x5 (4 корабля) с расстановкой в ЛС
bs_user_map = {}    # user_id -> game_id (поиск активного морского боя игрока из ЛС)
word_games = {}     # .w — Игра в слова
duel_games = {}     # .duel — Ковбойская дуэль на реакцию
dice_games = {}     # .b — Кости с настоящим эмодзи-кубиком 🎲
rps_games = {}      # .rps — Камень-ножницы-бумага
coin_games = {}     # .or — Монетка (Орёл / Решка)

# Предлоги, союзы, частицы и местоимения (RU + EN), которые нельзя засчитывать как слова
STOP_WORDS = {
    # Русские предлоги, союзы, частицы, междометия
    "без", "безо", "близ", "в", "во", "вместо", "вне", "внутри", "внутрь", "возле",
    "вокруг", "впереди", "вроде", "вслед", "вследствие", "для", "до", "за", "из",
    "изо", "из-за", "из-под", "к", "ко", "кроме", "между", "меж", "мимо", "на",
    "над", "надо", "напротив", "о", "об", "обо", "около", "от", "ото", "перед",
    "передо", "пред", "по", "под", "подо", "позади", "помимо", "поперёк", "поперек",
    "после", "посреди", "при", "про", "против", "ради", "с", "со", "сверх", "свыше",
    "сзади", "сквозь", "следом", "согласно", "среди", "средь", "у", "через", "чрез",
    "и", "а", "но", "да", "или", "либо", "то", "не", "ни", "же", "ли", "ль",
    "бы", "б", "ведь", "вон", "вот", "даже", "едва", "если", "ещё", "еще", "уж",
    "уже", "что", "чтобы", "чтоб", "как", "когда", "хотя", "хоть", "пусть", "пускай",
    "лишь", "только", "пока", "зато", "однако", "причём", "притом", "также", "тоже",
    "он", "она", "оно", "они", "мы", "вы", "ты", "я", "меня", "тебя", "его", "её",
    "их", "нас", "вас", "мне", "тебе", "ему", "ей", "им", "нам", "вам", "кем", "чем",
    "кто", "чей", "чья", "чьё", "чьи", "это", "тот", "эта", "этот", "эти", "те",
    "весь", "вся", "всё", "все", "сам", "сама", "само", "сами", "такой", "какой",
    "тут", "там", "где", "куда", "откуда", "зачем", "почему", "так", "очень", "ну",
    "ой", "ах", "ох", "эх", "ура", "ага", "угу", "нет", "ок", "окей",
    # Английские предлоги, артикли, союзы, местоимения
    "a", "an", "the", "in", "on", "at", "to", "for", "of", "with", "by", "from",
    "up", "about", "into", "over", "after", "under", "again", "further", "then",
    "once", "here", "there", "when", "where", "why", "how", "all", "any", "both",
    "each", "few", "more", "most", "other", "some", "such", "no", "nor", "not",
    "only", "own", "same", "so", "than", "too", "very", "can", "will", "just",
    "and", "but", "or", "if", "because", "as", "until", "while", "out", "off",
    "down", "above", "below", "between", "through", "during", "before", "he",
    "she", "it", "we", "they", "you", "me", "him", "her", "us", "them", "my",
    "your", "his", "its", "our", "their", "this", "that", "these", "those", "is",
    "am", "are", "was", "were", "be", "been", "being", "have", "has", "had", "do",
    "does", "did", "yes", "ok", "okay", "hi", "hello", "bye"
}


async def _safe_delete_msg(message: Message):
    try:
        if message.business_connection_id:
            await message.bot.delete_business_messages(
                business_connection_id=message.business_connection_id,
                message_ids=[message.message_id]
            )
        else:
            await message.delete()
    except Exception:
        pass


async def _safe_edit(bot, conn_id: str | None, chat_id: int, msg_id: int, text: str, reply_markup=None):
    try:
        if conn_id:
            await bot.edit_message_text(
                business_connection_id=conn_id,
                chat_id=chat_id,
                message_id=msg_id,
                text=text,
                reply_markup=reply_markup,
                parse_mode="HTML"
            )
        else:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=text,
                reply_markup=reply_markup,
                parse_mode="HTML"
            )
    except Exception:
        pass


# =====================================================================
# 1. КРЕСТИКИ-НОЛИКИ (.x) С АНИМАЦИЕЙ ПОБЕДНОЙ ЛИНИИ И ВСПЫШКОЙ 🟩/⬜
# =====================================================================
def _ttt_keyboard(chat_id: int, override_cells: list[str] | None = None) -> InlineKeyboardMarkup:
    game = ttt_games.get(chat_id)
    board = override_cells if override_cells is not None else (game["board"] if game else [" "] * 9)
    symbols = {" ": "⬜", "X": "❌", "O": "⭕", "G": "🟩", "W": "⬜"}
    rows = []
    for r in range(3):
        row = []
        for c in range(3):
            idx = r * 3 + c
            cell = board[idx]
            icon = symbols.get(cell, cell)
            row.append(InlineKeyboardButton(text=icon, callback_data=f"ttt_{chat_id}_{idx}"))
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _ttt_winner(b: list[str]) -> tuple[str | None, tuple[int, int, int] | None]:
    lines = [
        (0, 1, 2), (3, 4, 5), (6, 7, 8),
        (0, 3, 6), (1, 4, 7), (2, 5, 8),
        (0, 4, 8), (2, 4, 6)
    ]
    for line in lines:
        i, j, k = line
        if b[i] != " " and b[i] == b[j] == b[k]:
            return b[i], line
    if " " not in b:
        return "DRAW", None
    return None, None


async def _animate_ttt_victory(
    bot,
    conn_id: str | None,
    chat_id: int,
    msg_id: int,
    win_symbol: str,
    win_line: tuple[int, int, int],
    winner_name: str
):
    header = f"❌⭕ <b>Крестики-нолики</b>\n\n🏆 Победил <b>{winner_name}</b> ({'❌' if win_symbol == 'X' else '⭕'})!"

    # Кадр 1: Показываем именно победную линию из 🟩 на фоне ⬜
    line_board = ["🟩" if idx in win_line else "⬜" for idx in range(9)]
    await _safe_edit(bot, conn_id, chat_id, msg_id, header, _ttt_keyboard(chat_id, line_board))
    await asyncio.sleep(0.85)

    # Кадры 2-4: Вспышка всего поля 🟩 -> ⬜ -> 🟩
    frames = [
        ["🟩"] * 9,
        ["⬜"] * 9,
        ["🟩"] * 9,
    ]
    for frame_cells in frames:
        await _safe_edit(bot, conn_id, chat_id, msg_id, header, _ttt_keyboard(chat_id, frame_cells))
        await asyncio.sleep(0.45)


@games_router.callback_query(F.data.startswith("ttt_"))
async def cb_ttt(callback: CallbackQuery):
    parts = callback.data.split("_")
    if len(parts) != 3:
        await callback.answer()
        return
    chat_id = int(parts[1])
    idx = int(parts[2])

    game = ttt_games.get(chat_id)
    if not game:
        await callback.answer("Игра уже завершена.", show_alert=True)
        return

    if game.get("animating"):
        await callback.answer()
        return

    uid = callback.from_user.id
    uname = callback.from_user.full_name
    turn = game["turn"]

    if turn == "X":
        if uid != game["x_id"]:
            await callback.answer("Сейчас ход ❌!", show_alert=True)
            return
    else:
        if game["o_id"] is None:
            if uid == game["x_id"]:
                await callback.answer("Ждём второго игрока для ⭕!", show_alert=True)
                return
            game["o_id"] = uid
            game["o_name"] = uname
        elif uid != game["o_id"]:
            await callback.answer("Сейчас ход ⭕!", show_alert=True)
            return

    if game["board"][idx] != " ":
        await callback.answer("Клетка уже занята!")
        return

    game["board"][idx] = turn
    win, win_line = _ttt_winner(game["board"])

    if win in ("X", "O"):
        game["animating"] = True
        winner_name = game["x_name"] if win == "X" else (game["o_name"] or "Игрок O")
        del ttt_games[chat_id]
        await callback.answer(f"Победа {'❌' if win == 'X' else '⭕'}!")
        asyncio.create_task(_animate_ttt_victory(
            callback.bot,
            callback.message.business_connection_id,
            chat_id,
            callback.message.message_id,
            win,
            win_line,
            winner_name
        ))
        return

    if win == "DRAW":
        final_board = list(game["board"])
        del ttt_games[chat_id]
        await callback.message.edit_text(
            "❌⭕ <b>Крестики-нолики</b>\n\n🤝 Ничья!",
            reply_markup=_ttt_keyboard(chat_id, final_board),
            parse_mode="HTML"
        )
        await callback.answer("Ничья!")
        return

    game["turn"] = "O" if turn == "X" else "X"
    next_label = f"❌ {game['x_name']}" if game["turn"] == "X" else f"⭕ {game['o_name'] or 'Соперник'}"
    await callback.message.edit_text(
        f"❌⭕ <b>Крестики-нолики</b>\n\nСейчас ходит: <b>{next_label}</b>",
        reply_markup=_ttt_keyboard(chat_id),
        parse_mode="HTML"
    )
    await callback.answer()


# =====================================================================
# 2. МОРСКОЙ БОЙ 5x5 (.s) — РАССТАНОВКА И БОЙ В ЛС У БОТА
# =====================================================================
BS_SIZE = 5
BS_SHIPS = 4


def _bs_setup_kb(game_id: str, ships: set[int]) -> InlineKeyboardMarkup:
    rows = []
    for r in range(BS_SIZE):
        row = []
        for c in range(BS_SIZE):
            idx = r * BS_SIZE + c
            icon = "🚢" if idx in ships else "🌊"
            row.append(InlineKeyboardButton(text=icon, callback_data=f"bsset_{game_id}_{idx}"))
        rows.append(row)
    rows.append([
        InlineKeyboardButton(text="🎲 Авто", callback_data=f"bsauto_{game_id}"),
        InlineKeyboardButton(text="✅ Готово", callback_data=f"bsready_{game_id}")
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _bs_dm_battle_kb(game_id: str, game: dict, viewer_key: str) -> InlineKeyboardMarkup:
    # В ЛС каждый игрок видит поле СОПЕРНИКА, по которому стреляет
    enemy_key = "p2" if viewer_key == "p1" else "p1"
    enemy_ships = game[enemy_key]["ships"]
    enemy_hits = game[enemy_key]["hits"]
    rows = []
    for r in range(BS_SIZE):
        row = []
        for c in range(BS_SIZE):
            idx = r * BS_SIZE + c
            if idx in enemy_hits:
                icon = "💥" if idx in enemy_ships else "•"
            else:
                icon = "🌊"
            row.append(InlineKeyboardButton(text=icon, callback_data=f"bsshot_{game_id}_{idx}"))
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _bs_own_grid_text(player_data: dict) -> str:
    lines = []
    for r in range(BS_SIZE):
        row_icons = []
        for c in range(BS_SIZE):
            idx = r * BS_SIZE + c
            if idx in player_data["hits"]:
                row_icons.append("💥" if idx in player_data["ships"] else "▫️")
            elif idx in player_data["ships"]:
                row_icons.append("🚢")
            else:
                row_icons.append("🌊")
        lines.append("".join(row_icons))
    return "\n".join(lines)


async def _send_bs_setup_to_dm(bot, game_id: str, player_key: str) -> bool:
    game = bs_games.get(game_id)
    if not game:
        return False
    pdata = game[player_key]
    try:
        sent = await bot.send_message(
            chat_id=pdata["id"],
            text=(
                f"⚓️ <b>Морской бой 5×5 — Расстановка флота</b>\n\n"
                f"Расставь <b>{BS_SHIPS} корабля</b> (выбрано: {len(pdata['ships'])}/{BS_SHIPS}).\n"
                f"Соперник не видит твоё поле! Когда закончишь, нажми <b>«✅ Готово»</b>:"
            ),
            reply_markup=_bs_setup_kb(game_id, pdata["ships"]),
            parse_mode="HTML"
        )
        pdata["dm_msg_id"] = sent.message_id
        return True
    except Exception:
        return False


async def _update_bs_lobby_msg(bot, game: dict):
    p1 = game["p1"]
    p2 = game["p2"]
    p1_st = "✅ расставил корабли" if p1["ready"] else ("🛠 расставляет в ЛС..." if p1["dm_opened"] else "⏳ не зашёл в ЛС")
    if p2["id"] is None:
        p2_line = "• Игрок 2: <i>ожидаем входа...</i>"
    else:
        p2_st = "✅ расставил корабли" if p2["ready"] else ("🛠 расставляет в ЛС..." if p2["dm_opened"] else "⏳ не зашёл в ЛС")
        p2_line = f"• <b>{p2['name']}</b>: {p2_st}"

    me = await bot.get_me()
    deep_link = f"https://t.me/{me.username}?start=bs_{game['id']}"

    rows = []
    if p2["id"] is None:
        rows.append([InlineKeyboardButton(text="⚔️ Вступить в бой (Игрок 2)", callback_data=f"bsjoin_{game['id']}")])
    rows.append([InlineKeyboardButton(text="📩 Открыть ЛС бота для расстановки", url=deep_link)])

    await _safe_edit(
        bot,
        game["conn_id"],
        game["chat_id"],
        game["lobby_msg_id"],
        (
            f"⚓️ <b>Морской бой 5×5</b>\n\n"
            f"• <b>{p1['name']}</b>: {p1_st}\n"
            f"{p2_line}\n\n"
            f"👉 Оба игрока должны перейти в <b>ЛС с ботом</b> и расставить свои {BS_SHIPS} корабля. "
            f"Как только оба нажмут «Готово», бой начнётся прямо в ЛС!"
        ),
        InlineKeyboardMarkup(inline_keyboard=rows)
    )


async def _start_bs_battle_in_dms(bot, game_id: str):
    game = bs_games.get(game_id)
    if not game:
        return
    game["phase"] = "battle"
    game["turn"] = "p1"

    await _safe_edit(
        bot,
        game["conn_id"],
        game["chat_id"],
        game["lobby_msg_id"],
        (
            f"🔥 <b>Морской бой 5×5 начался!</b>\n\n"
            f"⚔️ <b>{game['p1']['name']}</b> vs <b>{game['p2']['name']}</b>\n"
            f"Оба игрока расставили корабли. Сражение идёт в <b>ЛС с ботом</b>!"
        ),
        None
    )

    for pkey in ("p1", "p2"):
        enemy_key = "p2" if pkey == "p1" else "p1"
        turn_hint = "🟢 <b>Твой ход!</b> Нажми на клетку поля соперника:" if game["turn"] == pkey else f"⏳ Ходит <b>{game['p1']['name']}</b>. Жди..."
        text = (
            f"🔥 <b>Морской бой 5×5 — Сражение!</b>\n"
            f"Противник: <b>{game[enemy_key]['name']}</b>\n"
            f"{turn_hint}\n\n"
            f"<b>Твой флот:</b>\n{_bs_own_grid_text(game[pkey])}"
        )
        kb = _bs_dm_battle_kb(game_id, game, pkey)
        if game[pkey].get("dm_msg_id"):
            await _safe_edit(bot, None, game[pkey]["id"], game[pkey]["dm_msg_id"], text, kb)
        else:
            sent = await bot.send_message(game[pkey]["id"], text, reply_markup=kb, parse_mode="HTML")
            game[pkey]["dm_msg_id"] = sent.message_id


async def handle_bs_dm_start(message: Message, payload: str) -> bool:
    """Вызывается при /start bs_<game_id> в ЛС у бота."""
    if not payload.startswith("bs_"):
        return False
    game_id = payload[3:].strip()
    game = bs_games.get(game_id)
    if not game:
        await message.answer("⚠️ Эта партия в Морской бой уже завершена или не найдена.")
        return True

    uid = message.from_user.id
    uname = message.from_user.full_name

    if uid == game["p1"]["id"]:
        pkey = "p1"
    elif game["p2"]["id"] is None:
        game["p2"]["id"] = uid
        game["p2"]["name"] = uname
        bs_user_map[uid] = game_id
        pkey = "p2"
    elif uid == game["p2"]["id"]:
        pkey = "p2"
    else:
        await message.answer("⚠️ В этой игре уже участвуют два других игрока.")
        return True

    if game["phase"] == "battle":
        await message.answer("⚔️ Бой уже идёт! Смотри игровое поле выше.")
        return True

    game[pkey]["dm_opened"] = True
    await _send_bs_setup_to_dm(message.bot, game_id, pkey)
    await _update_bs_lobby_msg(message.bot, game)
    return True


@games_router.callback_query(F.data.startswith("bsjoin_"))
async def cb_bs_join(callback: CallbackQuery):
    game_id = callback.data.split("_", 1)[1]
    game = bs_games.get(game_id)
    if not game:
        await callback.answer("Игра не найдена.", show_alert=True)
        return

    uid = callback.from_user.id
    if uid == game["p1"]["id"]:
        await callback.answer("Ты уже создатель игры! Перейди в ЛС бота для расстановки.", show_alert=True)
        return
    if game["p2"]["id"] is not None and game["p2"]["id"] != uid:
        await callback.answer("Два игрока уже набраны.", show_alert=True)
        return

    game["p2"]["id"] = uid
    game["p2"]["name"] = callback.from_user.full_name
    bs_user_map[uid] = game_id

    opened = await _send_bs_setup_to_dm(callback.bot, game_id, "p2")
    if opened:
        game["p2"]["dm_opened"] = True
        await callback.answer("Поле для расстановки отправлено тебе в ЛС бота! 📩", show_alert=True)
    else:
        await callback.answer("Нажми кнопку «Открыть ЛС бота» и запусти /start!", show_alert=True)

    await _update_bs_lobby_msg(callback.bot, game)


@games_router.callback_query(F.data.startswith("bsset_"))
async def cb_bs_set(callback: CallbackQuery):
    _, game_id, idx_s = callback.data.split("_")
    idx = int(idx_s)
    game = bs_games.get(game_id)
    if not game or game["phase"] != "setup":
        await callback.answer("Расстановка уже завершена.")
        return

    uid = callback.from_user.id
    pkey = "p1" if uid == game["p1"]["id"] else ("p2" if uid == game["p2"]["id"] else None)
    if not pkey:
        await callback.answer("Ты не участвуешь в этой игре.", show_alert=True)
        return

    if game[pkey]["ready"]:
        await callback.answer("Ты уже подтвердил флот! Ждём соперника.", show_alert=True)
        return

    ships = game[pkey]["ships"]
    if idx in ships:
        ships.remove(idx)
    else:
        if len(ships) >= BS_SHIPS:
            await callback.answer(f"Максимум {BS_SHIPS} корабля! Сними один или жми «Готово».", show_alert=True)
            return
        ships.add(idx)

    await callback.message.edit_text(
        f"⚓️ <b>Морской бой 5×5 — Расстановка флота</b>\n\n"
        f"Расставь <b>{BS_SHIPS} корабля</b> (выбрано: {len(ships)}/{BS_SHIPS}).\n"
        f"Когда закончишь, нажми <b>«✅ Готово»</b>:",
        reply_markup=_bs_setup_kb(game_id, ships),
        parse_mode="HTML"
    )
    await callback.answer()


@games_router.callback_query(F.data.startswith("bsauto_"))
async def cb_bs_auto(callback: CallbackQuery):
    game_id = callback.data.split("_", 1)[1]
    game = bs_games.get(game_id)
    if not game or game["phase"] != "setup":
        await callback.answer()
        return

    uid = callback.from_user.id
    pkey = "p1" if uid == game["p1"]["id"] else ("p2" if uid == game["p2"]["id"] else None)
    if not pkey:
        await callback.answer("Ты не участвуешь в этой игре.", show_alert=True)
        return

    if game[pkey]["ready"]:
        await callback.answer("Ты уже нажал «Готово»!", show_alert=True)
        return

    game[pkey]["ships"] = set(random.sample(range(BS_SIZE * BS_SIZE), BS_SHIPS))
    await callback.message.edit_text(
        f"⚓️ <b>Морской бой 5×5 — Расстановка флота</b>\n\n"
        f"Корабли расставлены случайно ({BS_SHIPS}/{BS_SHIPS}).\n"
        f"Нажми <b>«✅ Готово»</b> для подтверждения:",
        reply_markup=_bs_setup_kb(game_id, game[pkey]["ships"]),
        parse_mode="HTML"
    )
    await callback.answer("Корабли расставлены 🎲")


@games_router.callback_query(F.data.startswith("bsready_"))
async def cb_bs_ready(callback: CallbackQuery):
    game_id = callback.data.split("_", 1)[1]
    game = bs_games.get(game_id)
    if not game or game["phase"] != "setup":
        await callback.answer()
        return

    uid = callback.from_user.id
    pkey = "p1" if uid == game["p1"]["id"] else ("p2" if uid == game["p2"]["id"] else None)
    if not pkey:
        await callback.answer("Ты не участвуешь в этой игре.", show_alert=True)
        return

    if len(game[pkey]["ships"]) < BS_SHIPS:
        await callback.answer(f"Поставь все {BS_SHIPS} корабля!", show_alert=True)
        return

    game[pkey]["ready"] = True
    await callback.message.edit_text(
        f"✅ <b>Флот готов!</b>\n\n"
        f"Твоя расстановка:\n{_bs_own_grid_text(game[pkey])}\n\n"
        f"⏳ Ожидаем, пока соперник закончит расстановку в своём ЛС...",
        parse_mode="HTML"
    )
    await callback.answer("Флот подтверждён!")

    if game["p1"]["ready"] and game["p2"]["id"] is not None and game["p2"]["ready"]:
        await _start_bs_battle_in_dms(callback.bot, game_id)
    else:
        await _update_bs_lobby_msg(callback.bot, game)


@games_router.callback_query(F.data.startswith("bsshot_"))
async def cb_bs_shot(callback: CallbackQuery):
    _, game_id, idx_s = callback.data.split("_")
    idx = int(idx_s)
    game = bs_games.get(game_id)
    if not game or game["phase"] != "battle":
        await callback.answer("Бой уже окончен.", show_alert=True)
        return

    uid = callback.from_user.id
    shooter = game["turn"]
    target = "p2" if shooter == "p1" else "p1"

    if uid != game[shooter]["id"]:
        await callback.answer("Сейчас не твой выстрел! Жди ход соперника.", show_alert=True)
        return

    if idx in game[target]["hits"]:
        await callback.answer("Сюда уже стреляли!")
        return

    game[target]["hits"].add(idx)
    is_hit = idx in game[target]["ships"]

    # Проверка полной победы
    if game[target]["ships"].issubset(game[target]["hits"]):
        winner_name = game[shooter]["name"]
        loser_name = game[target]["name"]

        for pkey in ("p1", "p2"):
            enemy_key = "p2" if pkey == "p1" else "p1"
            is_win = pkey == shooter
            res_title = "🏆 <b>ПОБЕДА! Ты потопил весь флот соперника!</b>" if is_win else f"💀 <b>ПОРАЖЕНИЕ! Победил {winner_name}.</b>"
            end_text = (
                f"⚓️ <b>Морской бой 5×5 — Финал</b>\n\n"
                f"{res_title}\n\n"
                f"<b>Твой флот:</b>\n{_bs_own_grid_text(game[pkey])}\n\n"
                f"<b>Флот {game[enemy_key]['name']}:</b>\n{_bs_own_grid_text(game[enemy_key])}"
            )
            if game[pkey].get("dm_msg_id"):
                await _safe_edit(callback.bot, None, game[pkey]["id"], game[pkey]["dm_msg_id"], end_text, None)

        await _safe_edit(
            callback.bot,
            game["conn_id"],
            game["chat_id"],
            game["lobby_msg_id"],
            f"🏆 <b>Морской бой окончен!</b>\n\nПобедил <b>{winner_name}</b> (повержен: {loser_name})!",
            None
        )

        bs_user_map.pop(game["p1"]["id"], None)
        bs_user_map.pop(game["p2"]["id"], None)
        del bs_games[game_id]
        await callback.answer("Победа! 💥")
        return

    if not is_hit:
        game["turn"] = target

    next_shooter = game["turn"]
    last_actor = game[shooter]["name"]
    event_line = f"💥 <b>{last_actor} попал!</b> Дополнительный выстрел!" if is_hit else f"💦 <b>{last_actor} промахнулся!</b> Переход хода."

    for pkey in ("p1", "p2"):
        enemy_key = "p2" if pkey == "p1" else "p1"
        turn_hint = (
            "🟢 <b>Твой ход!</b> Выбери клетку на поле соперника:"
            if next_shooter == pkey
            else f"⏳ Сейчас стреляет <b>{game[next_shooter]['name']}</b>..."
        )
        dm_text = (
            f"⚓️ <b>Морской бой 5×5</b>\n"
            f"{event_line}\n"
            f"{turn_hint}\n\n"
            f"<b>Твой флот:</b>\n{_bs_own_grid_text(game[pkey])}"
        )
        kb = _bs_dm_battle_kb(game_id, game, pkey)
        if game[pkey].get("dm_msg_id"):
            await _safe_edit(callback.bot, None, game[pkey]["id"], game[pkey]["dm_msg_id"], dm_text, kb)

    await callback.answer("Попал! 💥" if is_hit else "Мимо 💦")


# =====================================================================
# 3. КОВБОЙСКАЯ ДУЭЛЬ (.duel)
# =====================================================================
async def _duel_countdown(bot, conn_id: str | None, chat_id: int, msg_id: int, round_id: int):
    await asyncio.sleep(random.uniform(2.5, 5.5))
    game = duel_games.get(chat_id)
    if not game or game.get("round_id") != round_id or game["state"] != "waiting":
        return

    game["state"] = "fire"
    game["fire_ts"] = time.time()
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔫 ОГОНЬ!! ЖМИ!", callback_data=f"duel_shoot_{chat_id}")]
    ])
    await _safe_edit(
        bot,
        conn_id,
        chat_id,
        msg_id,
        "🔥 <b>ОГОНЬ!! Жми на кнопку быстрее соперника!</b>",
        kb
    )


@games_router.callback_query(F.data.startswith("duel_"))
async def cb_duel(callback: CallbackQuery):
    parts = callback.data.split("_")
    if len(parts) != 3:
        await callback.answer()
        return
    action, chat_id = parts[1], int(parts[2])
    game = duel_games.get(chat_id)
    if not game:
        await callback.answer("Дуэль уже завершена.", show_alert=True)
        return

    uid = callback.from_user.id
    uname = callback.from_user.full_name

    if action == "join":
        if uid == game["p1_id"]:
            await callback.answer("Ты уже в дуэли! Ждём соперника.", show_alert=True)
            return
        if game["p2_id"] is not None:
            await callback.answer("Дуэль уже идёт!", show_alert=True)
            return

        game["p2_id"] = uid
        game["p2_name"] = uname
        game["state"] = "waiting"
        round_id = random.randint(1, 1_000_000)
        game["round_id"] = round_id

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⏳ Ждём команду ОГОНЬ...", callback_data=f"duel_shoot_{chat_id}")]
        ])
        await callback.message.edit_text(
            f"🤠 <b>Дуэль: {game['p1_name']} vs {uname}</b>\n\n"
            f"Руки на кобуру... Ждите сигнал <b>ОГОНЬ!</b> (не жмите раньше времени!)",
            reply_markup=kb,
            parse_mode="HTML"
        )
        await callback.answer("Дуэль началась!")
        asyncio.create_task(_duel_countdown(
            callback.bot,
            callback.message.business_connection_id,
            chat_id,
            callback.message.message_id,
            round_id
        ))
        return

    if action == "shoot":
        if uid not in (game["p1_id"], game["p2_id"]):
            await callback.answer("Ты не участвуешь в этой дуэли!", show_alert=True)
            return

        if game["state"] == "waiting":
            loser = uname
            winner = game["p2_name"] if uid == game["p1_id"] else game["p1_name"]
            del duel_games[chat_id]
            await callback.message.edit_text(
                f"💥 <b>Фальстарт!</b>\n\n"
                f"<b>{loser}</b> выстрелил раньше сигнала!\n"
                f"🏆 Победил <b>{winner}</b>!",
                parse_mode="HTML"
            )
            await callback.answer("Фальстарт!")
            return

        if game["state"] == "fire":
            reaction = round(time.time() - game["fire_ts"], 3)
            del duel_games[chat_id]
            await callback.message.edit_text(
                f"🔫 <b>Бах! Дуэль окончена!</b>\n\n"
                f"🏆 Победил <b>{uname}</b>!\n"
                f"⚡️ Скорость реакции: <b>{reaction} сек</b>",
                parse_mode="HTML"
            )
            await callback.answer("Точный выстрел! 🏆")


# =====================================================================
# 4. КОСТИ (.b) — НАСТОЯЩИЙ ЭМОДЗИ-КУБИК 🎲 И ПОДСЧЁТ ОЧКОВ ПО ЗНАЧЕНИЮ
# =====================================================================
TARGET_DICE_SCORE = 20


@games_router.callback_query(F.data.startswith("dice_"))
async def cb_dice(callback: CallbackQuery):
    chat_id = int(callback.data.split("_")[1])
    game = dice_games.get(chat_id)
    if not game:
        await callback.answer("Игра в кости завершена.", show_alert=True)
        return

    if game.get("rolling"):
        await callback.answer("Кубик уже крутится...")
        return

    uid = callback.from_user.id
    uname = callback.from_user.full_name

    if game["turn"] == "p1":
        if uid != game["p1_id"]:
            await callback.answer(f"Сейчас бросает {game['p1_name']}!", show_alert=True)
            return
        active_key = "p1"
    else:
        if game["p2_id"] is None:
            if uid == game["p1_id"]:
                await callback.answer("Ждём бросок соперника!", show_alert=True)
                return
            game["p2_id"] = uid
            game["p2_name"] = uname
        elif uid != game["p2_id"]:
            await callback.answer(f"Сейчас бросает {game['p2_name']}!", show_alert=True)
            return
        active_key = "p2"

    game["rolling"] = True
    await callback.answer("Бросаем кубик 🎲...")

    conn_id = callback.message.business_connection_id
    try:
        if conn_id:
            dice_msg = await callback.bot.send_dice(
                business_connection_id=conn_id,
                chat_id=chat_id,
                emoji="🎲"
            )
        else:
            dice_msg = await callback.bot.send_dice(
                chat_id=chat_id,
                emoji="🎲"
            )
        val = dice_msg.dice.value if dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(3.2)
    except Exception:
        val = random.randint(1, 6)

    game["rolling"] = False
    if chat_id not in dice_games:
        return

    if active_key == "p1":
        game["p1_score"] += val
        game["p1_last"] = val
        game["turn"] = "p2"
        p1n = game["p1_name"]
        p2n = game["p2_name"] or "Соперник"
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎲 Бросить кубик", callback_data=f"dice_{chat_id}")]
        ])
        await _safe_edit(
            callback.bot,
            conn_id,
            chat_id,
            callback.message.message_id,
            (
                f"🎲 <b>Кости (до {TARGET_DICE_SCORE} очков)</b>\n\n"
                f"🎯 Игроку <b>{p1n}</b> выпало число <b>{val}</b> (+{val} очк.)!\n"
                f"📊 Общий счёт: <b>{p1n}</b> {game['p1_score']} : {game['p2_score']} <b>{p2n}</b>\n\n"
                f"Теперь бросает: <b>{p2n}</b>"
            ),
            kb
        )
        return

    # Ход второго игрока — завершение круга
    game["p2_score"] += val
    p1n = game["p1_name"]
    p2n = game["p2_name"]
    s1 = game["p1_score"]
    s2 = game["p2_score"]

    if s1 >= TARGET_DICE_SCORE or s2 >= TARGET_DICE_SCORE:
        if s1 > s2:
            res_line = f"🏆 Победил <b>{p1n}</b> со счётом <b>{s1} : {s2}</b>!"
        elif s2 > s1:
            res_line = f"🏆 Победил <b>{p2n}</b> со счётом <b>{s2} : {s1}</b>!"
        else:
            res_line = f"🤝 Боевая ничья <b>{s1} : {s2}</b>!"

        del dice_games[chat_id]
        await _safe_edit(
            callback.bot,
            conn_id,
            chat_id,
            callback.message.message_id,
            (
                f"🎲 <b>Кости — Финал!</b>\n\n"
                f"🎯 Игроку <b>{p2n}</b> выпало число <b>{val}</b> (+{val} очк.)!\n"
                f"📊 Итоговый счёт: <b>{p1n}</b> {s1} : {s2} <b>{p2n}</b>\n\n"
                f"{res_line}"
            ),
            None
        )
        return

    game["turn"] = "p1"
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎲 Бросить кубик", callback_data=f"dice_{chat_id}")]
    ])
    await _safe_edit(
        callback.bot,
        conn_id,
        chat_id,
        callback.message.message_id,
        (
            f"🎲 <b>Кости (до {TARGET_DICE_SCORE} очков)</b>\n\n"
            f"🎯 Игроку <b>{p2n}</b> выпало число <b>{val}</b> (+{val} очк.)!\n"
            f"📊 Общий счёт: <b>{p1n}</b> {s1} : {s2} <b>{p2n}</b>\n\n"
            f"Следующим бросает: <b>{p1n}</b>"
        ),
        kb
    )


# =====================================================================
# 5. КАМЕНЬ-НОЖНИЦЫ-БУМАГА (.rps)
# =====================================================================
@games_router.callback_query(F.data.startswith("rps_"))
async def cb_rps(callback: CallbackQuery):
    _, chat_id_s, choice = callback.data.split("_")
    chat_id = int(chat_id_s)
    game = rps_games.get(chat_id)
    if not game:
        await callback.answer("Раунд КНБ уже завершён.", show_alert=True)
        return

    uid = callback.from_user.id
    uname = callback.from_user.full_name

    if uid in game["moves"]:
        await callback.answer("Ты уже сделал выбор! Ждём соперника.", show_alert=True)
        return

    if len(game["moves"]) >= 2:
        await callback.answer()
        return

    game["moves"][uid] = choice
    game["names"][uid] = uname

    if len(game["moves"]) < 2:
        await callback.answer("Выбор принят! Ждём второго игрока.")
        await callback.message.edit_text(
            f"✂️ <b>Камень-Ножницы-Бумага</b>\n\n"
            f"✅ <b>{uname}</b> уже выбрал!\nЖдём ход второго игрока:",
            reply_markup=callback.message.reply_markup,
            parse_mode="HTML"
        )
        return

    uids = list(game["moves"].keys())
    u1, u2 = uids[0], uids[1]
    c1, c2 = game["moves"][u1], game["moves"][u2]
    n1, n2 = game["names"][u1], game["names"][u2]
    icons = {"rock": "🪨 Камень", "scissors": "✂️ Ножницы", "paper": "📄 Бумага"}

    if c1 == c2:
        res_line = "🤝 <b>Ничья!</b>"
    elif (c1 == "rock" and c2 == "scissors") or (c1 == "scissors" and c2 == "paper") or (c1 == "paper" and c2 == "rock"):
        res_line = f"🏆 Победил <b>{n1}</b>!"
    else:
        res_line = f"🏆 Победил <b>{n2}</b>!"

    del rps_games[chat_id]
    await callback.message.edit_text(
        f"✂️ <b>Камень-Ножницы-Бумага — Итог</b>\n\n"
        f"• <b>{n1}</b>: {icons[c1]}\n"
        f"• <b>{n2}</b>: {icons[c2]}\n\n"
        f"{res_line}",
        parse_mode="HTML"
    )
    await callback.answer("Итог готов!")


# =====================================================================
# 6. МОНЕТКА (.or)
# =====================================================================
@games_router.callback_query(F.data.startswith("coin_"))
async def cb_coin(callback: CallbackQuery):
    _, chat_id_s, side = callback.data.split("_")
    chat_id = int(chat_id_s)
    game = coin_games.get(chat_id)
    if not game:
        await callback.answer("Бросок уже завершён.", show_alert=True)
        return

    uid = callback.from_user.id
    uname = callback.from_user.full_name
    if uid == game["p1_id"]:
        await callback.answer("Выбрать сторону должен соперник!", show_alert=True)
        return

    del coin_games[chat_id]
    landed = random.choice(["orel", "reshka"])
    names = {"orel": "🦅 Орёл", "reshka": "🪙 Решка"}
    won = side == landed

    await callback.message.edit_text(
        f"🪙 <b>Монетка подброшена!</b>\n\n"
        f"• <b>{uname}</b> выбрал: {names[side]}\n"
        f"• Выпало: <b>{names[landed]}</b>\n\n"
        f"{'🏆 Угадал <b>' + uname + '</b>!' if won else '🏆 Выиграл <b>' + game['p1_name'] + '</b>!'}",
        parse_mode="HTML"
    )
    await callback.answer(names[landed])


# =====================================================================
# 7. ВАЛИДАЦИЯ СЛОВ ДЛЯ ИГРЫ .w (БЕЗ ПРЕДЛОГОВ И СМЕШИВАНИЯ ЯЗЫКОВ)
# =====================================================================
_RU_WORD_RE = re.compile(r"^[а-яё]+(?:-[а-яё]+)?$")
_EN_WORD_RE = re.compile(r"^[a-z]+(?:-[a-z]+)?$")
_RU_VOWELS = set("аеёиоуыэюя")
_EN_VOWELS = set("aeiouy")


def _validate_word_entry(raw_text: str, lang: str | None) -> tuple[bool, str, str | None]:
    """
    Возвращает (ok, clean_word_or_error_msg, detected_lang).
    Запрещает фразы из нескольких слов, предлоги/союзы, смешивание кириллицы/латиницы
    и бессмысленные наборы согласных без гласных.
    """
    stripped = raw_text.strip().lower()
    if not stripped or " " in stripped:
        return False, "", None

    # Убираем крайние знаки препинания (точку, запятую, !, ?)
    word = stripped.strip(".,!?;:\"'()[]«»")
    if len(word) < 3:
        return False, "❌ Слово должно состоять минимум из <b>3 букв</b> (предлоги и союзы не считаются).", None

    is_ru = bool(_RU_WORD_RE.match(word))
    is_en = bool(_EN_WORD_RE.match(word))

    if not is_ru and not is_en:
        return False, "❌ Пиши одно обычное слово на одном языке (без цифр и смеси алфавитов).", None

    detected = "ru" if is_ru else "en"

    if lang and detected != lang:
        lang_label = "русском" if lang == "ru" else "английском"
        return False, f"❌ Игра идёт на <b>{lang_label}</b> языке! Нельзя переключать язык посреди игры.", None

    if word in STOP_WORDS:
        return False, f"❌ «<b>{word}</b>» — это предлог, союз или местоимение. Назови полноценное слово!", None

    vowels = _RU_VOWELS if detected == "ru" else _EN_VOWELS
    if not any(ch in vowels for ch in word):
        return False, "❌ В слове должна быть хотя бы одна гласная буква.", None

    return True, word, detected


# =====================================================================
# 8. ТЕКСТОВЫЙ ОБРАБОТЧИК ИГР (.x, .s, .w, .duel, .b, .rps, .or)
# =====================================================================
async def handle_game_text(message: Message, owner_id: int) -> bool:
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None
    user_name = message.from_user.full_name if message.from_user else "Игрок"
    text = (message.text or "").strip()
    text_lower = text.lower()

    # Команды запуска игр (от владельца)
    if user_id == owner_id:
        if text_lower == ".x":
            await _safe_delete_msg(message)
            ttt_games[chat_id] = {
                "board": [" "] * 9,
                "x_id": user_id,
                "x_name": user_name,
                "o_id": None,
                "o_name": None,
                "turn": "X",
                "animating": False
            }
            await message.answer(
                f"❌⭕ <b>Крестики-нолики</b>\n\nПервым ходит: <b>❌ {user_name}</b>",
                reply_markup=_ttt_keyboard(chat_id),
                parse_mode="HTML"
            )
            return True

        if text_lower == ".s":
            await _safe_delete_msg(message)
            game_id = f"{abs(chat_id)}_{random.randint(1000, 9999)}"
            bs_games[game_id] = {
                "id": game_id,
                "conn_id": message.business_connection_id,
                "chat_id": chat_id,
                "lobby_msg_id": None,
                "phase": "setup",
                "turn": "p1",
                "p1": {"id": user_id, "name": user_name, "ships": set(), "hits": set(), "ready": False, "dm_opened": False, "dm_msg_id": None},
                "p2": {"id": None, "name": None, "ships": set(), "hits": set(), "ready": False, "dm_opened": False, "dm_msg_id": None},
            }
            bs_user_map[user_id] = game_id

            p1_opened = await _send_bs_setup_to_dm(message.bot, game_id, "p1")
            bs_games[game_id]["p1"]["dm_opened"] = p1_opened

            me = await message.bot.get_me()
            deep_link = f"https://t.me/{me.username}?start=bs_{game_id}"
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⚔️ Вступить в бой (Игрок 2)", callback_data=f"bsjoin_{game_id}")],
                [InlineKeyboardButton(text="📩 Открыть ЛС бота для расстановки", url=deep_link)]
            ])
            p1_status = "🛠 уже расставляет корабли в ЛС" if p1_opened else "⏳ заходит в ЛС бота..."
            lobby_msg = await message.answer(
                f"⚓️ <b>Морской бой 5×5</b>\n\n"
                f"• <b>{user_name}</b>: {p1_status}\n"
                f"• Игрок 2: <i>ожидаем входа...</i>\n\n"
                f"👉 Оба игрока должны зайти в <b>ЛС с ботом</b> для скрытого выбора клеточек. "
                f"Когда оба расставят корабли, игра начнётся прямо в ЛС!",
                reply_markup=kb,
                parse_mode="HTML"
            )
            bs_games[game_id]["lobby_msg_id"] = lobby_msg.message_id
            return True

        if text_lower == ".w":
            await _safe_delete_msg(message)
            word_games[chat_id] = {
                "used": set(),
                "last_char": None,
                "last_user_id": None,
                "last_word": None,
                "lang": None
            }
            await message.answer(
                "🔤 <b>Игра в слова запущена!</b>\n\n"
                "Напишите первое слово в чат (от 3 букв, без предлогов и союзов). "
                "Язык первого слова фиксируется на всю партию.\n"
                "Остановить игру: <code>.w stop</code>",
                parse_mode="HTML"
            )
            return True

        if text_lower == ".w stop":
            await _safe_delete_msg(message)
            if chat_id in word_games:
                total = len(word_games[chat_id]["used"])
                del word_games[chat_id]
                await message.answer(f"🛑 Игра в слова остановлена. Всего названо слов: <b>{total}</b>.", parse_mode="HTML")
            else:
                await message.answer("⚠️ Активной игры в слова сейчас нет.")
            return True

        if text_lower == ".duel":
            await _safe_delete_msg(message)
            duel_games[chat_id] = {
                "state": "lobby",
                "p1_id": user_id,
                "p1_name": user_name,
                "p2_id": None,
                "p2_name": None,
                "fire_ts": 0.0,
                "round_id": 0
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🤠 Принять дуэль", callback_data=f"duel_join_{chat_id}")]
            ])
            await message.answer(
                f"🤠 <b>Ковбойская дуэль!</b>\n\n<b>{user_name}</b> вызывает на дуэль! Кто нажмёт кнопку первым?",
                reply_markup=kb,
                parse_mode="HTML"
            )
            return True

        if text_lower == ".b":
            await _safe_delete_msg(message)
            dice_games[chat_id] = {
                "p1_id": user_id,
                "p1_name": user_name,
                "p2_id": None,
                "p2_name": None,
                "p1_score": 0,
                "p2_score": 0,
                "p1_last": 0,
                "turn": "p1",
                "rolling": False
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🎲 Бросить кубик", callback_data=f"dice_{chat_id}")]
            ])
            await message.answer(
                f"🎲 <b>Кости (до {TARGET_DICE_SCORE} очков)</b>\n\n"
                f"Бросайте кубик по очереди — сколько выпадет на 🎲, столько очков прибавится к счёту!\n"
                f"Первым бросает: <b>{user_name}</b>",
                reply_markup=kb,
                parse_mode="HTML"
            )
            return True

        if text_lower == ".rps":
            await _safe_delete_msg(message)
            rps_games[chat_id] = {"moves": {}, "names": {}}
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🪨 Камень", callback_data=f"rps_{chat_id}_rock"),
                InlineKeyboardButton(text="✂️ Ножницы", callback_data=f"rps_{chat_id}_scissors"),
                InlineKeyboardButton(text="📄 Бумага", callback_data=f"rps_{chat_id}_paper"),
            ]])
            await message.answer(
                "✂️ <b>Камень-Ножницы-Бумага</b>\n\nОба игрока нажимают свой вариант:",
                reply_markup=kb,
                parse_mode="HTML"
            )
            return True

        if text_lower == ".or":
            await _safe_delete_msg(message)
            coin_games[chat_id] = {"p1_id": user_id, "p1_name": user_name}
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🦅 Орёл", callback_data=f"coin_{chat_id}_orel"),
                InlineKeyboardButton(text="🪙 Решка", callback_data=f"coin_{chat_id}_reshka"),
            ]])
            await message.answer(
                f"🪙 <b>Монетка</b>\n\n<b>{user_name}</b> подбрасывает монету! Соперник выбирает сторону:",
                reply_markup=kb,
                parse_mode="HTML"
            )
            return True

    # Проверка слов, если в чате активна игра .w
    if chat_id in word_games and text and not text_lower.startswith("."):
        w_game = word_games[chat_id]

        # Игнорируем многословные фразы из обычной переписки
        if " " in text.strip():
            return False

        ok, result_or_err, detected_lang = _validate_word_entry(text, w_game["lang"])
        if not ok:
            if result_or_err:
                await message.answer(result_or_err, parse_mode="HTML")
                return True
            return False

        clean_word = result_or_err

        if w_game["last_user_id"] == user_id:
            await message.answer("⏳ Сейчас очередь соперника назвать слово!")
            return True

        if clean_word in w_game["used"]:
            await message.answer(f"❌ Слово <b>{clean_word}</b> уже было!", parse_mode="HTML")
            return True

        req_char = w_game["last_char"]
        if req_char and clean_word[0] != req_char:
            await message.answer(
                f"❌ Слово должно начинаться на букву <b>«{req_char.upper()}»</b>!",
                parse_mode="HTML"
            )
            return True

        if w_game["lang"] is None:
            w_game["lang"] = detected_lang

        trimmed = clean_word.rstrip("ьъы")
        next_char = trimmed[-1] if trimmed else clean_word[-1]

        w_game["used"].add(clean_word)
        w_game["last_char"] = next_char
        w_game["last_user_id"] = user_id
        w_game["last_word"] = clean_word

        await message.answer(
            f"✅ <b>{clean_word.capitalize()}</b> (#{len(w_game['used'])})\n"
            f"Следующему игроку на букву: <b>«{next_char.upper()}»</b>",
            parse_mode="HTML"
        )
        return True

    return False
