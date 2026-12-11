code = r'''import asyncio
import random
import time
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton

games_router = Router()

# Хранилища активных игровых сессий в памяти (ключ: chat_id)
ttt_games = {}      # .x — Крестики-нолики 3x3
bs_games = {}       # .s — Морской бой 5x5 (4 корабля)
word_games = {}     # .w — Игра в слова
duel_games = {}     # .duel — Ковбойская дуэль на реакцию
dice_games = {}     # .b — Кости до 3 побед
rps_games = {}      # .rps — Камень-ножницы-бумага
coin_games = {}     # .or — Монетка (Орёл / Решка)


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


# =====================================================================
# 1. КРЕСТИКИ-НОЛИКИ (.x)
# =====================================================================
def _ttt_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    game = ttt_games.get(chat_id)
    board = game["board"] if game else [" "] * 9
    symbols = {" ": "⬜", "X": "❌", "O": "⭕"}
    rows = []
    for r in range(3):
        row = []
        for c in range(3):
            idx = r * 3 + c
            row.append(InlineKeyboardButton(text=symbols[board[idx]], callback_data=f"ttt_{chat_id}_{idx}"))
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _ttt_winner(b: list[str]) -> str | None:
    lines = [
        (0, 1, 2), (3, 4, 5), (6, 7, 8),
        (0, 3, 6), (1, 4, 7), (2, 5, 8),
        (0, 4, 8), (2, 4, 6)
    ]
    for i, j, k in lines:
        if b[i] != " " and b[i] == b[j] == b[k]:
            return b[i]
    if " " not in b:
        return "DRAW"
    return None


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
    win = _ttt_winner(game["board"])

    if win == "X":
        del ttt_games[chat_id]
        await callback.message.edit_text(
            f"❌⭕ <b>Крестики-нолики</b>\n\n🏆 Победил <b>{game['x_name']}</b> (❌)!",
            reply_markup=_ttt_keyboard(chat_id),
            parse_mode="HTML"
        )
        await callback.answer("Победа ❌!")
        return
    elif win == "O":
        o_name = game["o_name"] or "Игрок O"
        del ttt_games[chat_id]
        await callback.message.edit_text(
            f"❌⭕ <b>Крестики-нолики</b>\n\n🏆 Победил <b>{o_name}</b> (⭕)!",
            reply_markup=_ttt_keyboard(chat_id),
            parse_mode="HTML"
        )
        await callback.answer("Победа ⭕!")
        return
    elif win == "DRAW":
        del ttt_games[chat_id]
        await callback.message.edit_text(
            "❌⭕ <b>Крестики-нолики</b>\n\n🤝 Ничья!",
            reply_markup=_ttt_keyboard(chat_id),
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
# 2. МОРСКОЙ БОЙ 5x5 (.s)
# =====================================================================
BS_SIZE = 5
BS_SHIPS = 4


def _bs_setup_kb(chat_id: int, ships: set[int]) -> InlineKeyboardMarkup:
    rows = []
    for r in range(BS_SIZE):
        row = []
        for c in range(BS_SIZE):
            idx = r * BS_SIZE + c
            icon = "🚢" if idx in ships else "🌊"
            row.append(InlineKeyboardButton(text=icon, callback_data=f"bsset_{chat_id}_{idx}"))
        rows.append(row)
    rows.append([
        InlineKeyboardButton(text="🎲 Авторасстановка", callback_data=f"bsauto_{chat_id}"),
        InlineKeyboardButton(text="✅ Готово", callback_data=f"bsready_{chat_id}")
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _bs_battle_kb(chat_id: int, game: dict) -> InlineKeyboardMarkup:
    # Показываем поле того, по кому сейчас стреляют
    target = "p2" if game["turn"] == "p1" else "p1"
    ships = game[target]["ships"]
    hits = game[target]["hits"]
    rows = []
    for r in range(BS_SIZE):
        row = []
        for c in range(BS_SIZE):
            idx = r * BS_SIZE + c
            if idx in hits:
                icon = "💥" if idx in ships else "•"
            else:
                icon = "🌊"
            row.append(InlineKeyboardButton(text=icon, callback_data=f"bsshot_{chat_id}_{idx}"))
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


@games_router.callback_query(F.data.startswith("bsjoin_"))
async def cb_bs_join(callback: CallbackQuery):
    chat_id = int(callback.data.split("_")[1])
    game = bs_games.get(chat_id)
    if not game:
        await callback.answer("Игра не найдена.", show_alert=True)
        return
    uid = callback.from_user.id
    if uid == game["p1"]["id"]:
        await callback.answer("Ты уже создатель игры! Ждём соперника.", show_alert=True)
        return
    if game["p2"]["id"] is not None:
        await callback.answer("Два игрока уже набраны.", show_alert=True)
        return

    game["p2"]["id"] = uid
    game["p2"]["name"] = callback.from_user.full_name
    game["phase"] = "setup_p1"
    await callback.message.edit_text(
        f"⚓️ <b>Морской бой 5×5</b>\n\n"
        f"Этап 1/2: <b>{game['p1']['name']}</b> расставляет {BS_SHIPS} корабля (нажми на клетки или «Авто»):",
        reply_markup=_bs_setup_kb(chat_id, game["p1"]["ships"]),
        parse_mode="HTML"
    )
    await callback.answer("Ты вошёл в игру!")


@games_router.callback_query(F.data.startswith("bsset_"))
async def cb_bs_set(callback: CallbackQuery):
    _, chat_id_s, idx_s = callback.data.split("_")
    chat_id, idx = int(chat_id_s), int(idx_s)
    game = bs_games.get(chat_id)
    if not game or game["phase"] not in ("setup_p1", "setup_p2"):
        await callback.answer()
        return

    active_key = "p1" if game["phase"] == "setup_p1" else "p2"
    if callback.from_user.id != game[active_key]["id"]:
        await callback.answer("Сейчас расстанавливает корабли другой игрок!", show_alert=True)
        return

    ships = game[active_key]["ships"]
    if idx in ships:
        ships.remove(idx)
    else:
        if len(ships) >= BS_SHIPS:
            await callback.answer(f"Максимум {BS_SHIPS} корабля! Сними один или жми «Готово».", show_alert=True)
            return
        ships.add(idx)

    step_num = "1/2" if active_key == "p1" else "2/2"
    await callback.message.edit_text(
        f"⚓️ <b>Морской бой 5×5</b>\n\n"
        f"Этап {step_num}: <b>{game[active_key]['name']}</b> расставляет корабли ({len(ships)}/{BS_SHIPS}):",
        reply_markup=_bs_setup_kb(chat_id, ships),
        parse_mode="HTML"
    )
    await callback.answer()


@games_router.callback_query(F.data.startswith("bsauto_"))
async def cb_bs_auto(callback: CallbackQuery):
    chat_id = int(callback.data.split("_")[1])
    game = bs_games.get(chat_id)
    if not game or game["phase"] not in ("setup_p1", "setup_p2"):
        await callback.answer()
        return

    active_key = "p1" if game["phase"] == "setup_p1" else "p2"
    if callback.from_user.id != game[active_key]["id"]:
        await callback.answer("Сейчас очередь другого игрока!", show_alert=True)
        return

    game[active_key]["ships"] = set(random.sample(range(BS_SIZE * BS_SIZE), BS_SHIPS))
    step_num = "1/2" if active_key == "p1" else "2/2"
    await callback.message.edit_text(
        f"⚓️ <b>Морской бой 5×5</b>\n\n"
        f"Этап {step_num}: <b>{game[active_key]['name']}</b> расставил корабли ({BS_SHIPS}/{BS_SHIPS}):",
        reply_markup=_bs_setup_kb(chat_id, game[active_key]["ships"]),
        parse_mode="HTML"
    )
    await callback.answer("Корабли расставлены случайно 🎲")


@games_router.callback_query(F.data.startswith("bsready_"))
async def cb_bs_ready(callback: CallbackQuery):
    chat_id = int(callback.data.split("_")[1])
    game = bs_games.get(chat_id)
    if not game or game["phase"] not in ("setup_p1", "setup_p2"):
        await callback.answer()
        return

    active_key = "p1" if game["phase"] == "setup_p1" else "p2"
    if callback.from_user.id != game[active_key]["id"]:
        await callback.answer("Сейчас очередь другого игрока!", show_alert=True)
        return

    if len(game[active_key]["ships"]) < BS_SHIPS:
        await callback.answer(f"Поставь все {BS_SHIPS} корабля!", show_alert=True)
        return

    if active_key == "p1":
        game["phase"] = "setup_p2"
        await callback.message.edit_text(
            f"⚓️ <b>Морской бой 5×5</b>\n\n"
            f"Этап 2/2: <b>{game['p2']['name']}</b> расставляет {BS_SHIPS} корабля:",
            reply_markup=_bs_setup_kb(chat_id, game["p2"]["ships"]),
            parse_mode="HTML"
        )
        await callback.answer("Флот 1-го игрока скрыт! Ход 2-го.")
    else:
        game["phase"] = "battle"
        game["turn"] = "p1"
        await callback.message.edit_text(
            f"🔥 <b>Морской бой начался!</b>\n\n"
            f"Стреляет: <b>{game['p1']['name']}</b> (по полю {game['p2']['name']})",
            reply_markup=_bs_battle_kb(chat_id, game),
            parse_mode="HTML"
        )
        await callback.answer("В бой!")


@games_router.callback_query(F.data.startswith("bsshot_"))
async def cb_bs_shot(callback: CallbackQuery):
    _, chat_id_s, idx_s = callback.data.split("_")
    chat_id, idx = int(chat_id_s), int(idx_s)
    game = bs_games.get(chat_id)
    if not game or game["phase"] != "battle":
        await callback.answer("Бой не активен.", show_alert=True)
        return

    shooter = game["turn"]
    target = "p2" if shooter == "p1" else "p1"

    if callback.from_user.id != game[shooter]["id"]:
        await callback.answer("Сейчас не твой выстрел!", show_alert=True)
        return

    if idx in game[target]["hits"]:
        await callback.answer("Сюда уже стреляли!")
        return

    game[target]["hits"].add(idx)
    is_hit = idx in game[target]["ships"]

    if game[target]["ships"].issubset(game[target]["hits"]):
        winner_name = game[shooter]["name"]
        del bs_games[chat_id]
        await callback.message.edit_text(
            f"🏆 <b>Морской бой окончен!</b>\n\n"
            f"Победил <b>{winner_name}</b> — весь флот противника потоплен!",
            parse_mode="HTML"
        )
        await callback.answer("Победа! 💥")
        return

    if not is_hit:
        game["turn"] = target

    next_shooter = game["turn"]
    next_target = "p2" if next_shooter == "p1" else "p1"
    status_line = "💥 <b>Попадание!</b> Дополнительный выстрел!" if is_hit else "💦 <b>Мимо!</b> Переход хода."

    await callback.message.edit_text(
        f"⚓️ <b>Морской бой 5×5</b>\n"
        f"{status_line}\n\n"
        f"Стреляет: <b>{game[next_shooter]['name']}</b> (по полю {game[next_target]['name']})",
        reply_markup=_bs_battle_kb(chat_id, game),
        parse_mode="HTML"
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
    try:
        if conn_id:
            await bot.edit_message_text(
                business_connection_id=conn_id,
                chat_id=chat_id,
                message_id=msg_id,
                text="🔥 <b>ОГОНЬ!! Жми на кнопку быстрее соперника!</b>",
                reply_markup=kb,
                parse_mode="HTML"
            )
        else:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text="🔥 <b>ОГОНЬ!! Жми на кнопку быстрее соперника!</b>",
                reply_markup=kb,
                parse_mode="HTML"
            )
    except Exception:
        pass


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
# 4. КОСТИ ДО 3 ПОБЕД (.b)
# =====================================================================
@games_router.callback_query(F.data.startswith("dice_"))
async def cb_dice(callback: CallbackQuery):
    chat_id = int(callback.data.split("_")[1])
    game = dice_games.get(chat_id)
    if not game:
        await callback.answer("Игра в кости завершена.", show_alert=True)
        return

    uid = callback.from_user.id
    uname = callback.from_user.full_name

    if game["turn"] == "p1":
        if uid != game["p1_id"]:
            await callback.answer(f"Сейчас бросает {game['p1_name']}!", show_alert=True)
            return
        roll = random.randint(1, 6)
        game["p1_roll"] = roll
        game["turn"] = "p2"
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎲 Бросить кубик", callback_data=f"dice_{chat_id}")]
        ])
        await callback.message.edit_text(
            f"🎲 <b>Кости (до 3 побед)</b>\n"
            f"Счёт: <b>{game['p1_name']}</b> {game['p1_score']} : {game['p2_score']} <b>{game['p2_name'] or 'Соперник'}</b>\n\n"
            f"• {game['p1_name']} выбросил: <b>{roll}</b>\n"
            f"Теперь бросает: <b>{game['p2_name'] or 'Соперник'}</b>",
            reply_markup=kb,
            parse_mode="HTML"
        )
        await callback.answer(f"Выпало: {roll}")
        return

    if game["p2_id"] is None:
        if uid == game["p1_id"]:
            await callback.answer("Ждём бросок соперника!", show_alert=True)
            return
        game["p2_id"] = uid
        game["p2_name"] = uname
    elif uid != game["p2_id"]:
        await callback.answer(f"Сейчас бросает {game['p2_name']}!", show_alert=True)
        return

    r1 = game["p1_roll"]
    r2 = random.randint(1, 6)
    if r1 > r2:
        game["p1_score"] += 1
        round_res = f"Раунд за <b>{game['p1_name']}</b>!"
    elif r2 > r1:
        game["p2_score"] += 1
        round_res = f"Раунд за <b>{game['p2_name']}</b>!"
    else:
        round_res = "Ничья в раунде!"

    if game["p1_score"] >= 3 or game["p2_score"] >= 3:
        winner = game["p1_name"] if game["p1_score"] >= 3 else game["p2_name"]
        s1, s2 = game["p1_score"], game["p2_score"]
        p1n, p2n = game["p1_name"], game["p2_name"]
        del dice_games[chat_id]
        await callback.message.edit_text(
            f"🎲 <b>Кости — Финал!</b>\n\n"
            f"• {p1n}: <b>{r1}</b>  |  {p2n}: <b>{r2}</b>\n"
            f"Итоговый счёт: <b>{s1} : {s2}</b>\n\n"
            f"🏆 Победил <b>{winner}</b>!",
            parse_mode="HTML"
        )
        await callback.answer("Игра окончена! 🏆")
        return

    game["turn"] = "p1"
    game["p1_roll"] = None
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎲 Бросить кубик", callback_data=f"dice_{chat_id}")]
    ])
    await callback.message.edit_text(
        f"🎲 <b>Кости (до 3 побед)</b>\n"
        f"• {game['p1_name']}: <b>{r1}</b>  |  {game['p2_name']}: <b>{r2}</b> — {round_res}\n"
        f"Счёт: <b>{game['p1_name']}</b> {game['p1_score']} : {game['p2_score']} <b>{game['p2_name']}</b>\n\n"
        f"Следующий раунд начинает: <b>{game['p1_name']}</b>",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await callback.answer(f"Выпало: {r2}")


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
# 7. ТЕКСТОВЫЙ ОБРАБОТЧИК ИГР (.x, .s, .w, .duel, .b, .rps, .or)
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
                "turn": "X"
            }
            await message.answer(
                f"❌⭕ <b>Крестики-нолики</b>\n\nПервым ходит: <b>❌ {user_name}</b>",
                reply_markup=_ttt_keyboard(chat_id),
                parse_mode="HTML"
            )
            return True

        if text_lower == ".s":
            await _safe_delete_msg(message)
            bs_games[chat_id] = {
                "phase": "lobby",
                "turn": "p1",
                "p1": {"id": user_id, "name": user_name, "ships": set(), "hits": set()},
                "p2": {"id": None, "name": None, "ships": set(), "hits": set()},
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⚔️ Присоединиться к бою", callback_data=f"bsjoin_{chat_id}")]
            ])
            await message.answer(
                f"⚓️ <b>Морской бой 5×5</b>\n\n"
                f"Создатель: <b>{user_name}</b>\nЖдём второго игрока!",
                reply_markup=kb,
                parse_mode="HTML"
            )
            return True

        if text_lower == ".w":
            await _safe_delete_msg(message)
            word_games[chat_id] = {
                "used": set(),
                "last_char": None,
                "last_user_id": None,
                "last_word": None
            }
            await message.answer(
                "🔤 <b>Игра в слова запущена!</b>\n\n"
                "Напишите любое слово в чат. Следующее слово должно начинаться на последнюю букву предыдущего.\n"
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
                "turn": "p1",
                "p1_roll": None
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🎲 Бросить кубик", callback_data=f"dice_{chat_id}")]
            ])
            await message.answer(
                f"🎲 <b>Кости (до 3 побед)</b>\n\nПервым бросает: <b>{user_name}</b>",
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
        clean_word = "".join(ch for ch in text_lower if ch.isalpha())
        if len(clean_word) < 2:
            return False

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

        trimmed = clean_word.rstrip("ьъы")
        next_char = trimmed[-1] if trimmed else clean_word[-1]

        w_game["used"].add(clean_word)
        w_game["last_char"] = next_char
        w_game["last_user_id"] = user_id
        w_game["last_word"] = clean_word

        await message.answer(
            f"✅ <b>{clean_word.capitalize()}</b> ({len(w_game['used'])})\n"
            f"Следующему игроку на букву: <b>«{next_char.upper()}»</b>",
            parse_mode="HTML"
        )
        return True

    return False
