import asyncio
import logging
import os
import random
import re
import time
import aiohttp
from aiogram import Router, F
from aiogram.filters import CommandStart
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

try:
    import llmf
except ImportError:
    llmf = None

games_router = Router()

# Хранилища активных игровых сессий в памяти
ttt_games = {}          # .x — Крестики-нолики 3x3
checkers_games = {}     # .sh / .checkers — Шашки 8x8
bs_games = {}           # .s — Морской бой 5x5 (4 корабля): расстановка в ЛС -> бой в чате
bs_user_map = {}        # user_id -> game_id (поиск активного морского боя игрока из ЛС)
word_games = {}         # .w — Игра в слова (с проверкой существования слова через ИИ / llmf)
word_valid_cache = {}   # (lang, word) -> bool
duel_games = {}         # .duel — Ковбойская дуэль на реакцию
dice_games = {}         # .b — Кости с настоящим эмодзи-кубиком 🎲
basket_games = {}       # .bb / .basket — Баскетбол 🏀 до 5 очков
bowling_games = {}      # .bw / .bowl — Боулинг / кегли 🎳 (страйк = +5 баллов)
rps_games = {}          # .rps — Камень-ножницы-бумага
coin_games = {}         # .or — Монетка (Орёл / Решка)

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
    "ой", "ах", "ох", "эх", "ура", "ага", "угу", "нет", "ок", "окей", "ато",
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


async def _safe_send_dice(bot, conn_id: str | None, chat_id: int, emoji: str):
    if conn_id:
        return await bot.send_dice(
            business_connection_id=conn_id,
            chat_id=chat_id,
            emoji=emoji
        )
    return await bot.send_dice(chat_id=chat_id, emoji=emoji)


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

    line_board = ["🟩" if idx in win_line else "⬜" for idx in range(9)]
    await _safe_edit(bot, conn_id, chat_id, msg_id, header, _ttt_keyboard(chat_id, line_board))
    await asyncio.sleep(0.85)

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
# 1B. ШАШКИ 8x8 (.sh / .checkers) НА ИНЛАЙН-КНОПКАХ
# =====================================================================
CHECKERS_ICONS = {
    "w": "⚪️",
    "W": "👑",
    "b": "⚫️",
    "B": "🎩",
}


def _new_checkers_board() -> list[list[str]]:
    board = [[" " for _ in range(8)] for _ in range(8)]
    for r in range(8):
        for c in range(8):
            if (r + c) % 2 == 1:
                if r < 3:
                    board[r][c] = "b"
                elif r > 4:
                    board[r][c] = "w"
    return board


def _get_checkers_piece_moves(board: list[list[str]], r: int, c: int) -> tuple[list[tuple], list[tuple]]:
    piece = board[r][c]
    if piece == " ":
        return [], []
    is_white = piece.lower() == "w"
    is_king = piece.isupper()
    enemies = ("b", "B") if is_white else ("w", "W")
    simple_moves = []
    captures = []

    dirs = [(-1, -1), (-1, 1), (1, -1), (1, 1)]
    for dr, dc in dirs:
        if not is_king:
            forward_dr = -1 if is_white else 1
            nr, nc = r + dr, c + dc
            if dr == forward_dr and 0 <= nr < 8 and 0 <= nc < 8 and board[nr][nc] == " ":
                simple_moves.append((nr, nc, None))
            jr, jc = r + 2 * dr, c + 2 * dc
            if 0 <= jr < 8 and 0 <= jc < 8 and board[nr][nc] in enemies and board[jr][jc] == " ":
                captures.append((jr, jc, (nr, nc)))
        else:
            step = 1
            enemy_pos = None
            while True:
                nr, nc = r + dr * step, c + dc * step
                if not (0 <= nr < 8 and 0 <= nc < 8):
                    break
                cell = board[nr][nc]
                if cell == " ":
                    if enemy_pos is None:
                        simple_moves.append((nr, nc, None))
                    else:
                        captures.append((nr, nc, enemy_pos))
                elif cell in enemies and enemy_pos is None:
                    enemy_pos = (nr, nc)
                else:
                    break
                step += 1
    return simple_moves, captures


def _all_checkers_moves(board: list[list[str]], side: str) -> dict[tuple[int, int], list[tuple]]:
    all_simple = {}
    all_captures = {}
    for r in range(8):
        for c in range(8):
            p = board[r][c]
            if p != " " and p.lower() == side:
                simp, caps = _get_checkers_piece_moves(board, r, c)
                if simp:
                    all_simple[(r, c)] = simp
                if caps:
                    all_captures[(r, c)] = caps
    return all_captures if all_captures else all_simple


def _checkers_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    game = checkers_games[chat_id]
    board = game["board"]
    sel = game.get("selected")
    valid_map = _all_checkers_moves(board, game["turn"])
    highlights = {(m[0], m[1]) for m in valid_map.get(sel, [])} if sel else set()

    rows = []
    for r in range(8):
        row_btns = []
        for c in range(8):
            cell = board[r][c]
            if (r, c) in highlights:
                label = "🟩"
            elif sel == (r, c):
                label = "🟨"
            elif cell != " ":
                label = CHECKERS_ICONS[cell]
            else:
                label = "⠀"
            row_btns.append(InlineKeyboardButton(text=label, callback_data=f"chk_{chat_id}_{r}_{c}"))
        rows.append(row_btns)
    return InlineKeyboardMarkup(inline_keyboard=rows)


@games_router.callback_query(F.data.startswith("chk_"))
async def cb_checkers(callback: CallbackQuery):
    parts = callback.data.split("_")
    if len(parts) != 4:
        await callback.answer()
        return
    chat_id, r, c = int(parts[1]), int(parts[2]), int(parts[3])
    game = checkers_games.get(chat_id)
    if not game:
        await callback.answer("Партия в шашки уже завершена.", show_alert=True)
        return

    uid = callback.from_user.id
    uname = callback.from_user.full_name

    if game["turn"] == "b" and game["b_id"] is None and uid != game["w_id"]:
        game["b_id"] = uid
        game["b_name"] = uname

    expected_id = game["w_id"] if game["turn"] == "w" else game["b_id"]
    if expected_id and uid != expected_id:
        await callback.answer("Сейчас ход соперника!", show_alert=True)
        return

    board = game["board"]
    turn = game["turn"]
    valid_map = _all_checkers_moves(board, turn)
    sel = game.get("selected")

    if board[r][c] != " " and board[r][c].lower() == turn and not game.get("must_continue"):
        if (r, c) not in valid_map:
            await callback.answer("Этой шашкой сейчас нельзя ходить (проверь обязательное взятие)!", show_alert=True)
            return
        game["selected"] = (r, c)
        await callback.message.edit_reply_markup(reply_markup=_checkers_keyboard(chat_id))
        await callback.answer()
        return

    if sel and sel in valid_map:
        chosen = next((m for m in valid_map[sel] if m[0] == r and m[1] == c), None)
        if chosen:
            sr, sc = sel
            piece = board[sr][sc]
            board[sr][sc] = " "
            if piece == "w" and r == 0:
                piece = "W"
            elif piece == "b" and r == 7:
                piece = "B"
            board[r][c] = piece

            captured = chosen[2]
            if captured:
                board[captured[0]][captured[1]] = " "
                _, more_caps = _get_checkers_piece_moves(board, r, c)
                if more_caps:
                    game["selected"] = (r, c)
                    game["must_continue"] = True
                    await callback.message.edit_text(
                        f"♟ <b>Шашки 8×8</b>\n\n🔥 <b>{uname}</b> рубит и бьёт дальше!",
                        reply_markup=_checkers_keyboard(chat_id),
                        parse_mode="HTML"
                    )
                    await callback.answer()
                    return

            game["selected"] = None
            game["must_continue"] = False
            next_turn = "b" if turn == "w" else "w"
            game["turn"] = next_turn

            if not _all_checkers_moves(board, next_turn):
                winner = game["w_name"] if turn == "w" else (game["b_name"] or uname)
                del checkers_games[chat_id]
                await callback.message.edit_text(
                    f"🏆 <b>Шашки завершены!</b>\n\nПобедил(а): <b>{winner}</b>!",
                    parse_mode="HTML"
                )
                await callback.answer("Победа!")
                return

            next_label = f"⚪️ {game['w_name']}" if next_turn == "w" else f"⚫️ {game['b_name'] or 'Игрок 2 (нажми на чёрную шашку)'}"
            await callback.message.edit_text(
                f"♟ <b>Шашки 8×8</b>\n\nХод: <b>{next_label}</b>",
                reply_markup=_checkers_keyboard(chat_id),
                parse_mode="HTML"
            )
            await callback.answer()
            return

    await callback.answer("Выбери свою шашку, затем подсвеченную зелёную клетку 🟩.")


# =====================================================================
# 2. МОРСКОЙ БОЙ 5x5 (.s) — РАССТАНОВКА В ЛС БОТА -> БОЙ ОБРАТНО В ЧАТЕ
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


def _bs_chat_battle_kb(game_id: str, game: dict) -> InlineKeyboardMarkup:
    """
    Поле в общем чате показывает флот ЗАЩИЩАЮЩЕГОСЯ игрока (того, в кого сейчас стреляют).
    Корабли скрыты до попадания: видны только промахи (•) и попадания (💥).
    """
    shooter = game["turn"]
    target = "p2" if shooter == "p1" else "p1"
    target_ships = game[target]["ships"]
    target_hits = game[target]["hits"]
    rows = []
    for r in range(BS_SIZE):
        row = []
        for c in range(BS_SIZE):
            idx = r * BS_SIZE + c
            if idx in target_hits:
                icon = "💥" if idx in target_ships else "•"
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
                f"Соперник не видит твоё поле! Когда закончишь, нажми <b>«✅ Готово»</b> — "
                f"после готовности обоих игроков бой вернётся обратно в чат:"
            ),
            reply_markup=_bs_setup_kb(game_id, pdata["ships"]),
            parse_mode="HTML"
        )
        pdata["dm_msg_id"] = sent.message_id
        return True
    except Exception as e:
        logging.warning(f"Не удалось отправить расстановку Морского боя в ЛС {pdata['id']}: {e}")
        return False


async def _update_bs_lobby_msg(bot, game: dict):
    p1 = game["p1"]
    p2 = game["p2"]
    p1_st = "✅ расставил корабли" if p1["ready"] else ("🛠 расставляет в ЛС..." if p1["dm_opened"] else "⏳ не открыл ЛС")
    if p2["id"] is None:
        p2_line = "• Игрок 2: <i>ожидаем входа...</i>"
    else:
        p2_st = "✅ расставил корабли" if p2["ready"] else ("🛠 расставляет в ЛС..." if p2["dm_opened"] else "⏳ не открыл ЛС")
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
            f"👉 Оба игрока переходят в <b>ЛС с ботом</b> и скрытно ставят по {BS_SHIPS} корабля. "
            f"Как только оба нажмут «✅ Готово», стрельба вернётся прямо сюда в чат!"
        ),
        InlineKeyboardMarkup(inline_keyboard=rows)
    )


def _format_bs_chat_board_text(game: dict, event_line: str = "") -> str:
    shooter = game["turn"]
    target = "p2" if shooter == "p1" else "p1"
    p1 = game["p1"]
    p2 = game["p2"]
    p1_alive = BS_SHIPS - len(p1["ships"].intersection(p1["hits"]))
    p2_alive = BS_SHIPS - len(p2["ships"].intersection(p2["hits"]))

    ev_block = f"{event_line}\n\n" if event_line else ""
    return (
        f"🔥 <b>Морской бой 5×5 — Сражение в чате!</b>\n"
        f"🚢 Корабли: <b>{p1['name']}</b> ({p1_alive}/{BS_SHIPS}) vs <b>{p2['name']}</b> ({p2_alive}/{BS_SHIPS})\n\n"
        f"{ev_block}"
        f"🎯 Сейчас стреляет: <b>{game[shooter]['name']}</b>\n"
        f"👇 Поле игрока <b>{game[target]['name']}</b> (жми на клетку для выстрела):"
    )


async def _start_bs_battle_in_chat(bot, game_id: str):
    game = bs_games.get(game_id)
    if not game:
        return
    game["phase"] = "battle"
    game["turn"] = "p1"

    # Уведомляем в ЛС, что можно возвращаться в чат
    for pkey in ("p1", "p2"):
        if game[pkey].get("dm_msg_id"):
            await _safe_edit(
                bot,
                None,
                game[pkey]["id"],
                game[pkey]["dm_msg_id"],
                (
                    f"✅ <b>Оба флота готовы!</b>\n\n"
                    f"Твоя расстановка:\n{_bs_own_grid_text(game[pkey])}\n\n"
                    f"🔙 <b>Возвращайся в чат переписки</b> — стрельба уже идёт там!"
                ),
                None
            )

    # Возвращаем игру в исходный чат (обновляем сообщение лобби полем для стрельбы)
    await _safe_edit(
        bot,
        game["conn_id"],
        game["chat_id"],
        game["lobby_msg_id"],
        _format_bs_chat_board_text(game, "⚔️ Флоты расставлены! Бой начинается!"),
        _bs_chat_battle_kb(game_id, game)
    )


@games_router.message(CommandStart(deep_link=True))
async def cmd_bs_dm_deeplink(message: Message):
    """Перехватывает переход по кнопке /start bs_<game_id> в ЛС с ботом."""
    parts = (message.text or "").split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    if payload.startswith("bs_"):
        await handle_bs_dm_start(message, payload)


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
        await message.answer("⚔️ Бой уже идёт в общем чате! Возвращайся туда и стреляй по полю.")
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
    parts = callback.data.split("_")
    if len(parts) < 3:
        await callback.answer()
        return
    game_id = "_".join(parts[1:-1])
    idx = int(parts[-1])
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
        await _start_bs_battle_in_chat(callback.bot, game_id)
    else:
        await _update_bs_lobby_msg(callback.bot, game)


@games_router.callback_query(F.data.startswith("bsshot_"))
async def cb_bs_shot(callback: CallbackQuery):
    parts = callback.data.split("_")
    if len(parts) < 3:
        await callback.answer()
        return
    game_id = "_".join(parts[1:-1])
    idx = int(parts[-1])

    game = bs_games.get(game_id)
    if not game or game["phase"] != "battle":
        await callback.answer("Бой уже окончен.", show_alert=True)
        return

    uid = callback.from_user.id
    shooter = game["turn"]
    target = "p2" if shooter == "p1" else "p1"

    if uid != game[shooter]["id"]:
        await callback.answer(f"Сейчас стреляет {game[shooter]['name']}!", show_alert=True)
        return

    if idx in game[target]["hits"]:
        await callback.answer("В эту клетку уже стреляли!")
        return

    game[target]["hits"].add(idx)
    is_hit = idx in game[target]["ships"]

    # Проверка полной победы
    if game[target]["ships"].issubset(game[target]["hits"]):
        winner_name = game[shooter]["name"]
        loser_name = game[target]["name"]

        await _safe_edit(
            callback.bot,
            game["conn_id"],
            game["chat_id"],
            game["lobby_msg_id"],
            (
                f"🏆 <b>Морской бой окончен!</b>\n\n"
                f"Победил <b>{winner_name}</b> (повержен: <b>{loser_name}</b>)!\n\n"
                f"<b>Флот {game['p1']['name']}:</b>\n{_bs_own_grid_text(game['p1'])}\n\n"
                f"<b>Флот {game['p2']['name']}:</b>\n{_bs_own_grid_text(game['p2'])}"
            ),
            None
        )

        bs_user_map.pop(game["p1"]["id"], None)
        bs_user_map.pop(game["p2"]["id"], None)
        del bs_games[game_id]
        await callback.answer("Победа! 💥")
        return

    if not is_hit:
        game["turn"] = target

    last_actor = game[shooter]["name"]
    event_line = (
        f"💥 <b>{last_actor} попал!</b> Дополнительный выстрел!"
        if is_hit
        else f"💦 <b>{last_actor} промахнулся!</b> Переход хода."
    )

    await _safe_edit(
        callback.bot,
        game["conn_id"],
        game["chat_id"],
        game["lobby_msg_id"],
        _format_bs_chat_board_text(game, event_line),
        _bs_chat_battle_kb(game_id, game)
    )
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
        dice_msg = await _safe_send_dice(callback.bot, conn_id, chat_id, "🎲")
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
# 5. БАСКЕТБОЛ (.bb / .basket) — ЭМОДЗИ 🏀, ПОПАДАНИЕ = +1 ОЧКО, ИГРА ДО 5
# =====================================================================
TARGET_BASKET_SCORE = 5


@games_router.callback_query(F.data.startswith("basket_"))
async def cb_basket(callback: CallbackQuery):
    chat_id = int(callback.data.split("_")[1])
    game = basket_games.get(chat_id)
    if not game:
        await callback.answer("Игра в баскетбол завершена.", show_alert=True)
        return

    if game.get("throwing"):
        await callback.answer("Мяч уже летит в кольцо...")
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

    game["throwing"] = True
    await callback.answer("Бросок в кольцо 🏀...")

    conn_id = callback.message.business_connection_id
    try:
        dice_msg = await _safe_send_dice(callback.bot, conn_id, chat_id, "🏀")
        val = dice_msg.dice.value if dice_msg.dice else random.randint(1, 5)
        await asyncio.sleep(3.5)
    except Exception:
        val = random.randint(1, 5)

    game["throwing"] = False
    if chat_id not in basket_games:
        return

    # В Telegram для 🏀 значения 4 и 5 означают точное попадание в кольцо
    scored = val in (4, 5)
    if scored:
        game[f"{active_key}_score"] += 1

    p1n = game["p1_name"]
    p2n = game["p2_name"] or "Соперник"
    s1 = game["p1_score"]
    s2 = game["p2_score"]
    actor_name = p1n if active_key == "p1" else p2n
    shot_line = (
        f"🔥 <b>{actor_name}</b> забросил мяч в кольцо! (<b>+1 очко</b>)"
        if scored
        else f"💨 <b>{actor_name}</b> промахнулся мимо кольца (<b>0 очков</b>)."
    )

    if s1 >= TARGET_BASKET_SCORE or s2 >= TARGET_BASKET_SCORE:
        winner = p1n if s1 >= TARGET_BASKET_SCORE else p2n
        del basket_games[chat_id]
        await _safe_edit(
            callback.bot,
            conn_id,
            chat_id,
            callback.message.message_id,
            (
                f"🏀 <b>Баскетбол — Финал!</b>\n\n"
                f"{shot_line}\n"
                f"📊 Итоговый счёт: <b>{p1n}</b> {s1} : {s2} <b>{p2n}</b>\n\n"
                f"🏆 Победил <b>{winner}</b> (первым набрал {TARGET_BASKET_SCORE} очков)!"
            ),
            None
        )
        return

    game["turn"] = "p2" if active_key == "p1" else "p1"
    next_name = p1n if game["turn"] == "p1" else p2n
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏀 Бросить мяч", callback_data=f"basket_{chat_id}")]
    ])
    await _safe_edit(
        callback.bot,
        conn_id,
        chat_id,
        callback.message.message_id,
        (
            f"🏀 <b>Баскетбол (до {TARGET_BASKET_SCORE} очков)</b>\n\n"
            f"{shot_line}\n"
            f"📊 Счёт: <b>{p1n}</b> {s1} : {s2} <b>{p2n}</b>\n\n"
            f"Следующим бросает: <b>{next_name}</b>"
        ),
        kb
    )


# =====================================================================
# 6. БОУЛИНГ / КЕГЛИ (.bw / .bowl) — ЭМОДЗИ 🎳, СТРАЙК = +5 БАЛЛОВ
# =====================================================================
BOWL_ROUNDS = 3
# Соответствие значения Telegram 🎳 (1..6) количеству сбитых кеглей
_BOWL_PINS_MAP = {
    1: 0,  # желоб (мимо)
    2: 1,  # 1 кегля
    3: 3,  # 3 кегли
    4: 4,  # 4 кегли
    5: 5,  # 5 кеглей
    6: 6,  # СТРАЙК (все 6 кеглей)
}


@games_router.callback_query(F.data.startswith("bowl_"))
async def cb_bowl(callback: CallbackQuery):
    chat_id = int(callback.data.split("_")[1])
    game = bowling_games.get(chat_id)
    if not game:
        await callback.answer("Игра в боулинг завершена.", show_alert=True)
        return

    if game.get("rolling"):
        await callback.answer("Шар уже катится по дорожке...")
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
    await callback.answer("Катим шар 🎳...")

    conn_id = callback.message.business_connection_id
    try:
        dice_msg = await _safe_send_dice(callback.bot, conn_id, chat_id, "🎳")
        val = dice_msg.dice.value if dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(3.5)
    except Exception:
        val = random.randint(1, 6)

    game["rolling"] = False
    if chat_id not in bowling_games:
        return

    pins = _BOWL_PINS_MAP.get(val, 0)
    is_strike = (val == 6)
    gained = 5 if is_strike else pins

    game[f"{active_key}_score"] += gained
    game[f"{active_key}_throws"] += 1

    p1n = game["p1_name"]
    p2n = game["p2_name"] or "Соперник"
    s1 = game["p1_score"]
    s2 = game["p2_score"]
    actor_name = p1n if active_key == "p1" else p2n

    if is_strike:
        throw_line = f"🔥 <b>СТРАЙК!!</b> <b>{actor_name}</b> сбил все кегли и получил <b>+5 баллов</b>!"
    elif pins == 0:
        throw_line = f"💨 Шар ушёл в желоб! <b>{actor_name}</b> сбил 0 кеглей (<b>0 баллов</b>)."
    else:
        throw_line = f"🎳 <b>{actor_name}</b> сбил кеглей: <b>{pins}</b> (<b>+{gained} балл.</b>)!"

    if game["p1_throws"] >= BOWL_ROUNDS and game["p2_throws"] >= BOWL_ROUNDS:
        if s1 > s2:
            res_line = f"🏆 Победил <b>{p1n}</b> со счётом <b>{s1} : {s2}</b>!"
        elif s2 > s1:
            res_line = f"🏆 Победил <b>{p2n}</b> со счётом <b>{s2} : {s1}</b>!"
        else:
            res_line = f"🤝 Боевая ничья <b>{s1} : {s2}</b>!"

        del bowling_games[chat_id]
        await _safe_edit(
            callback.bot,
            conn_id,
            chat_id,
            callback.message.message_id,
            (
                f"🎳 <b>Боулинг — Финал ({BOWL_ROUNDS} раунда)!</b>\n\n"
                f"{throw_line}\n"
                f"📊 Итоговый счёт: <b>{p1n}</b> {s1} : {s2} <b>{p2n}</b>\n\n"
                f"{res_line}"
            ),
            None
        )
        return

    game["turn"] = "p2" if active_key == "p1" else "p1"
    next_name = p1n if game["turn"] == "p1" else p2n
    cur_round = min(BOWL_ROUNDS, max(game["p1_throws"], game["p2_throws"]) + (1 if game["turn"] == "p1" else 0))
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎳 Бросить шар", callback_data=f"bowl_{chat_id}")]
    ])
    await _safe_edit(
        callback.bot,
        conn_id,
        chat_id,
        callback.message.message_id,
        (
            f"🎳 <b>Боулинг (Раунд {cur_round}/{BOWL_ROUNDS} | Страйк = +5 баллов)</b>\n\n"
            f"{throw_line}\n"
            f"📊 Счёт: <b>{p1n}</b> {s1} : {s2} <b>{p2n}</b>\n\n"
            f"Следующим бросает: <b>{next_name}</b>"
        ),
        kb
    )


# =====================================================================
# 7. КАМЕНЬ-НОЖНИЦЫ-БУМАГА (.rps)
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
# 8. МОНЕТКА (.or)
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
# 9. ПРОВЕРКА СЛОВ В ИГРЕ .w ЧЕРЕЗ ИИ / llmf (СЛОВАРНЫЙ КОНТРОЛЬ)
# =====================================================================
_RU_WORD_RE = re.compile(r"^[а-яё]+(?:-[а-яё]+)?$")
_EN_WORD_RE = re.compile(r"^[a-z]+(?:-[a-z]+)?$")
_RU_VOWELS = set("аеёиоуыэюя")
_EN_VOWELS = set("aeiouy")


def _call_llmf_word_check_sync(prompt: str) -> str | None:
    if llmf is None:
        return None
    try:
        msgs = [
            {"role": "system", "content": "Ты строгий орфографический словарь. Отвечай строго одним словом: YES или NO."},
            {"role": "user", "content": prompt},
        ]
        if hasattr(llmf, "chat"):
            try:
                res = llmf.chat(msgs, max_tokens=8)
            except TypeError:
                res = llmf.chat(msgs)
            if isinstance(res, str) and res.strip():
                return res.strip()
            if isinstance(res, dict):
                txt = res.get("content") or res.get("text") or res.get("response")
                if txt:
                    return str(txt).strip()
        if hasattr(llmf, "Client"):
            client = llmf.Client()
            if hasattr(client, "chat"):
                try:
                    res = client.chat(msgs, max_tokens=8)
                except TypeError:
                    res = client.chat(msgs)
                if isinstance(res, str) and res.strip():
                    return res.strip()
                if isinstance(res, dict):
                    txt = res.get("content") or res.get("text") or res.get("response")
                    if txt:
                        return str(txt).strip()
        if hasattr(llmf, "generate"):
            try:
                res = llmf.generate(prompt, max_tokens=8)
            except TypeError:
                res = llmf.generate(prompt)
            if res:
                return str(res).strip()
    except Exception as e:
        logging.warning(f"llmf word check error: {e}")
    return None


WORD_TURN_TIMEOUT = 10  # секунд на ответ в игре .w


def _render_timer_bar(remaining: int, total: int = WORD_TURN_TIMEOUT) -> str:
    filled = max(0, min(total, remaining))
    bar = "🟩" * filled + "⬜" * (total - filled)
    return f"⏳ Осталось: <b>{remaining} сек.</b>\n{bar}"


def _cancel_word_timer(game: dict):
    task = game.get("timer_task")
    if task and not task.done():
        task.cancel()
    game["timer_task"] = None


async def _delete_word_timer_msg(bot, conn_id: str | None, chat_id: int, game: dict):
    msg_id = game.get("timer_msg_id")
    game["timer_msg_id"] = None
    if not msg_id:
        return
    try:
        if conn_id:
            await bot.delete_business_messages(business_connection_id=conn_id, message_ids=[msg_id])
        else:
            await bot.delete_message(chat_id=chat_id, message_id=msg_id)
    except Exception:
        pass


async def _word_turn_timer_worker(bot, conn_id: str | None, chat_id: int, round_token: int):
    w_game = word_games.get(chat_id)
    if not w_game or w_game.get("round_token") != round_token or w_game.get("finished"):
        return

    timer_msg_id = None
    try:
        init_text = _render_timer_bar(WORD_TURN_TIMEOUT, WORD_TURN_TIMEOUT)
        if conn_id:
            sent = await bot.send_message(business_connection_id=conn_id, chat_id=chat_id, text=init_text, parse_mode="HTML")
        else:
            sent = await bot.send_message(chat_id=chat_id, text=init_text, parse_mode="HTML")
        timer_msg_id = sent.message_id
        if word_games.get(chat_id) is w_game and w_game.get("round_token") == round_token:
            w_game["timer_msg_id"] = timer_msg_id
    except Exception:
        timer_msg_id = None

    start_ts = time.monotonic()
    last_shown = WORD_TURN_TIMEOUT

    try:
        while True:
            await asyncio.sleep(0.5)
            w_game = word_games.get(chat_id)
            if not w_game or w_game.get("round_token") != round_token or w_game.get("finished"):
                return

            elapsed = time.monotonic() - start_ts
            remaining = max(0, int(WORD_TURN_TIMEOUT - elapsed + 0.999))

            if remaining <= 0:
                break

            if remaining != last_shown and timer_msg_id:
                last_shown = remaining
                await _safe_edit(
                    bot,
                    conn_id,
                    chat_id,
                    timer_msg_id,
                    _render_timer_bar(remaining, WORD_TURN_TIMEOUT),
                    None
                )
    except asyncio.CancelledError:
        return

    w_game = word_games.get(chat_id)
    if not w_game or w_game.get("round_token") != round_token or w_game.get("finished"):
        return

    w_game["finished"] = True
    loser_name = w_game.get("next_user_name") or "Соперник"
    winner_name = w_game.get("last_user_name") or "Игрок"
    total_words = len(w_game["used"])
    del word_games[chat_id]

    text_out = (
        f"⏰ <b>Время вышло ({WORD_TURN_TIMEOUT} сек)!</b>\n\n"
        f"❌ <b>{loser_name}</b> не успел(а) назвать слово.\n"
        f"🏆 Победил(а): <b>{winner_name}</b>!\n"
        f"📊 Всего названо слов: <b>{total_words}</b>."
    )
    if timer_msg_id:
        await _safe_edit(bot, conn_id, chat_id, timer_msg_id, text_out, None)
    else:
        try:
            if conn_id:
                await bot.send_message(business_connection_id=conn_id, chat_id=chat_id, text=text_out, parse_mode="HTML")
            else:
                await bot.send_message(chat_id=chat_id, text=text_out, parse_mode="HTML")
        except Exception:
            pass


async def _start_word_timer(bot, conn_id: str | None, chat_id: int, w_game: dict):
    _cancel_word_timer(w_game)
    await _delete_word_timer_msg(bot, conn_id, chat_id, w_game)
    token = w_game.get("round_token", 0) + 1
    w_game["round_token"] = token
    w_game["timer_task"] = asyncio.create_task(
        _word_turn_timer_worker(bot, conn_id, chat_id, token)
    )


_ai_http_session: aiohttp.ClientSession | None = None


def _get_ai_http_session() -> aiohttp.ClientSession:
    global _ai_http_session
    if _ai_http_session is None or _ai_http_session.closed:
        _ai_http_session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=4.0),
            connector=aiohttp.TCPConnector(limit=20, ttl_dns_cache=300),
        )
    return _ai_http_session


async def _check_word_exists_ai(word: str, lang: str) -> bool:
    """
    Быстрая проверка слова через Groq/OpenAI-совместимый API (keep-alive сессия, fast-модель) или llmf.
    """
    cache_key = (lang, word)
    if cache_key in word_valid_cache:
        return word_valid_cache[cache_key]

    lang_code = "RU" if lang == "ru" else "EN"
    prompt = f"[{lang_code}] Real dictionary word: {word}? Answer YES or NO."

    raw_answer: str | None = None

    api_key = (
        os.getenv("AI_API_KEY")
        or os.getenv("GROQ_API_KEY")
        or os.getenv("OPENROUTER_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or ""
    ).strip()

    if api_key:
        is_groq = api_key.startswith("gsk_")
        base_url = os.getenv(
            "AI_BASE_URL",
            "https://api.groq.com/openai/v1" if is_groq else "https://openrouter.ai/api/v1"
        ).strip().rstrip("/")
        model = (
            os.getenv("WORD_AI_MODEL")
            or ("llama-3.1-8b-instant" if is_groq else os.getenv("AI_MODEL", "google/gemini-2.0-flash-lite-preview-02-05:free"))
        ).strip()

        url = f"{base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": "Strict spellchecker. Reply ONLY YES or NO."},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": 3,
            "temperature": 0.0,
        }
        try:
            session = _get_ai_http_session()
            async with session.post(url, json=payload, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    choices = data.get("choices") or []
                    if choices:
                        raw_answer = (choices[0].get("message", {}).get("content") or "").strip()
        except Exception as e:
            logging.warning(f"API проверка слова '{word}' не удалась: {e}")

    if not raw_answer and llmf is not None:
        try:
            raw_answer = await asyncio.wait_for(
                asyncio.to_thread(_call_llmf_word_check_sync, prompt),
                timeout=3.5
            )
        except Exception:
            raw_answer = None

    if raw_answer:
        ans_up = raw_answer.upper()
        is_valid = ("YES" in ans_up or "ДА" in ans_up) and ("NO" not in ans_up and "НЕТ" not in ans_up)
        word_valid_cache[cache_key] = is_valid
        return is_valid

    if re.search(r"(.)\1\1", word):
        return False
    return True


def _validate_word_entry(raw_text: str, lang: str | None) -> tuple[bool, str, str | None]:
    stripped = raw_text.strip().lower()
    if not stripped or " " in stripped:
        return False, "", None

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
        return False, f"❌ «<b>{word}</b>» — это предлог, союз, местоимение или несуществующее слово. Назови нормальное слово!", None

    vowels = _RU_VOWELS if detected == "ru" else _EN_VOWELS
    if not any(ch in vowels for ch in word):
        return False, "❌ В слове должна быть хотя бы одна гласная буква.", None

    return True, word, detected


# =====================================================================
# 10. ТЕКСТОВЫЙ ОБРАБОТЧИК ИГР (.x, .s, .w, .duel, .b, .bb, .bw, .rps, .or)
# =====================================================================
async def handle_game_text(message: Message, owner_id: int) -> bool:
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None
    user_name = message.from_user.full_name if message.from_user else "Игрок"
    text = (message.text or "").strip()
    text_lower = text.lower()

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
                f"👉 Оба игрока заходят в <b>ЛС с ботом</b> для скрытой расстановки {BS_SHIPS} кораблей. "
                f"После нажатия «✅ Готово» обоими игроками бой вернётся прямо сюда в чат!",
                reply_markup=kb,
                parse_mode="HTML"
            )
            bs_games[game_id]["lobby_msg_id"] = lobby_msg.message_id
            return True

        if text_lower in (".sh", ".checkers"):
            await _safe_delete_msg(message)
            checkers_games[chat_id] = {
                "board": _new_checkers_board(),
                "w_id": user_id,
                "w_name": user_name,
                "b_id": None,
                "b_name": None,
                "turn": "w",
                "selected": None,
                "must_continue": False,
            }
            await message.answer(
                f"♟ <b>Шашки 8×8</b>\n\n"
                f"⚪️ Белые: <b>{user_name}</b>\n"
                f"⚫️ Чёрные: <i>вступит при первом ходе</i>\n\n"
                f"Нажми на белую шашку, чтобы подсветить доступные ходы:",
                reply_markup=_checkers_keyboard(chat_id),
                parse_mode="HTML"
            )
            return True

        if text_lower == ".w":
            await _safe_delete_msg(message)
            if chat_id in word_games:
                old_wg = word_games[chat_id]
                old_wg["finished"] = True
                _cancel_word_timer(old_wg)
                await _delete_word_timer_msg(message.bot, message.business_connection_id, chat_id, old_wg)
            word_games[chat_id] = {
                "used": set(),
                "last_char": None,
                "last_user_id": None,
                "last_user_name": None,
                "next_user_name": None,
                "last_word": None,
                "lang": None,
                "round_token": 0,
                "timer_task": None,
                "timer_msg_id": None,
                "finished": False,
            }
            await message.answer(
                f"🔤 <b>Игра в слова запущена!</b>\n\n"
                f"Напишите первое слово в чат (от 3 букв, только реально существующие слова — проверяются через ИИ). "
                f"После каждого хода у соперника будет <b>{WORD_TURN_TIMEOUT} сек</b> на ответ!\n"
                f"Остановить игру: <code>.w stop</code>",
                parse_mode="HTML"
            )
            return True

        if text_lower == ".w stop":
            await _safe_delete_msg(message)
            if chat_id in word_games:
                wg = word_games[chat_id]
                wg["finished"] = True
                _cancel_word_timer(wg)
                await _delete_word_timer_msg(message.bot, message.business_connection_id, chat_id, wg)
                total = len(wg["used"])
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

        if text_lower in (".bb", ".basket", ".basketball"):
            await _safe_delete_msg(message)
            basket_games[chat_id] = {
                "p1_id": user_id,
                "p1_name": user_name,
                "p2_id": None,
                "p2_name": None,
                "p1_score": 0,
                "p2_score": 0,
                "turn": "p1",
                "throwing": False
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🏀 Бросить мяч", callback_data=f"basket_{chat_id}")]
            ])
            await message.answer(
                f"🏀 <b>Баскетбол (до {TARGET_BASKET_SCORE} очков)</b>\n\n"
                f"Кидайте мяч по очереди — каждое попадание в кольцо даёт <b>+1 очко</b>!\n"
                f"Первым бросает: <b>{user_name}</b>",
                reply_markup=kb,
                parse_mode="HTML"
            )
            return True

        if text_lower in (".bw", ".bowl", ".bowling"):
            await _safe_delete_msg(message)
            bowling_games[chat_id] = {
                "p1_id": user_id,
                "p1_name": user_name,
                "p2_id": None,
                "p2_name": None,
                "p1_score": 0,
                "p2_score": 0,
                "p1_throws": 0,
                "p2_throws": 0,
                "turn": "p1",
                "rolling": False
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🎳 Бросить шар", callback_data=f"bowl_{chat_id}")]
            ])
            await message.answer(
                f"🎳 <b>Боулинг ({BOWL_ROUNDS} раунда)</b>\n\n"
                f"Сколько кеглей сбил — столько очков получил, а за <b>СТРАЙК = +5 баллов</b>!\n"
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

        cur_token = w_game.get("round_token", 0)

        # Проверка существования слова через ИИ / llmf
        exists_in_dict = await _check_word_exists_ai(clean_word, detected_lang)

        # Если пока ИИ думал, время вышло или игру остановили / сменился раунд — слово НЕ засчитываем
        active_game = word_games.get(chat_id)
        if (
            not active_game
            or active_game is not w_game
            or active_game.get("finished")
            or active_game.get("round_token", 0) != cur_token
        ):
            return True

        if not exists_in_dict:
            await message.answer(
                f"❌ Слова «<b>{clean_word}</b>» не существует в словаре! Назови настоящее слово.",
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
        w_game["last_user_name"] = user_name
        w_game["next_user_name"] = "Соперник"
        w_game["last_word"] = clean_word

        await message.answer(
            f"✅ <b>{clean_word.capitalize()}</b> (#{len(w_game['used'])})\n"
            f"Следующему игроку на букву: <b>«{next_char.upper()}»</b>",
            parse_mode="HTML"
        )
        await _start_word_timer(message.bot, message.business_connection_id, chat_id, w_game)
        return True

    return False
