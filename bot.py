import os
import asyncio
import logging
import random
import time
import io
import json
import sqlite3
import aiohttp
from PIL import Image, ImageDraw, ImageFont
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    BusinessConnection, BusinessMessagesDeleted, BufferedInputFile
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не задан!")

AI_API_KEY = os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.openai.com/v1")
AI_MODEL = os.getenv("AI_MODEL", "gpt-4o-mini")
DB_PATH = os.getenv("DB_PATH", "secretary_bot.db")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(router)

# --- Инициализация SQLite базы данных ---
def init_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS user_settings (
            owner_id INTEGER PRIMARY KEY,
            notify_deleted INTEGER DEFAULT 1,
            notify_edited INTEGER DEFAULT 1,
            ai_autoreply INTEGER DEFAULT 0,
            ai_idle_sec INTEGER DEFAULT 60,
            ai_persona TEXT DEFAULT 'default'
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS chat_autodelete (
            chat_id INTEGER PRIMARY KEY,
            ttl_seconds INTEGER DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_deletes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conn_id TEXT NOT NULL,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            delete_at REAL NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS cached_messages (
            conn_id TEXT NOT NULL,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            text TEXT,
            user_id INTEGER,
            user_name TEXT,
            chat_title TEXT,
            timestamp REAL,
            PRIMARY KEY (conn_id, message_id)
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS game_stats (
            user_id INTEGER PRIMARY KEY,
            user_name TEXT DEFAULT 'Игрок',
            wins INTEGER DEFAULT 0,
            losses INTEGER DEFAULT 0
        )
    """)
    conn.commit()
    return conn


db = init_db()
db_lock = asyncio.Lock()


async def db_execute(query: str, params: tuple = ()):
    async with db_lock:
        def _run():
            cur = db.cursor()
            cur.execute(query, params)
            db.commit()
            return cur
        return await asyncio.to_thread(_run)


async def db_fetchall(query: str, params: tuple = ()):
    async with db_lock:
        def _run():
            cur = db.cursor()
            cur.execute(query, params)
            return cur.fetchall()
        return await asyncio.to_thread(_run)


async def db_fetchone(query: str, params: tuple = ()):
    async with db_lock:
        def _run():
            cur = db.cursor()
            cur.execute(query, params)
            return cur.fetchone()
        return await asyncio.to_thread(_run)


# --- Персонажи / характеры ИИ-автоответчика ---
PERSONAS = {
    "default": {
        "title": "🤖 Секретарь",
        "prompt": (
            "Ты личный секретарь владельца Telegram-аккаунта. Отвечай коротко, дружелюбно, "
            "по-человечески и по делу на русском языке, пока владелец занят."
        )
    },
    "anime": {
        "title": "🌸 Аниме",
        "prompt": (
            "Ты милый аниме-помощник владельца Telegram-аккаунта. Отвечай на русском языке с лёгкими "
            "аниме-нотками, эмодзи 🌸✨, иногда мягким заиканием (например, 'н-ну...', 'с-слушай...'), "
            "но всегда по делу и коротко."
        )
    },
    "strict": {
        "title": "⚖️ Строгий",
        "prompt": (
            "Ты строгий, собранный секретарь владельца аккаунта. Отвечай чётко, лаконично, "
            "без лишних эмоций и воды на русском языке. Сообщай, что владелец сейчас занят."
        )
    },
    "musk": {
        "title": "🚀 Илон Маск",
        "prompt": (
            "Ты отвечаешь в стиле Илона Маска — кратко, дерзко, с отсылками к ракетам, Марсу, "
            "первым принципам и будущему человечества, на русском языке, пока владелец занят."
        )
    }
}

PERSONA_ORDER = ["default", "anime", "strict", "musk"]


# --- Оперативные хранилища в памяти ---
muted_chats = {}
business_owners = {}
troll_mode = {}
games_state = {}
word_games = {}
calc_state = {}
ai_history = {}
last_owner_seen = {}


async def get_user_settings(owner_id: int) -> dict:
    row = await db_fetchone(
        "SELECT notify_deleted, notify_edited, ai_autoreply, ai_idle_sec, ai_persona FROM user_settings WHERE owner_id = ?",
        (owner_id,)
    )
    if not row:
        await db_execute(
            "INSERT OR IGNORE INTO user_settings (owner_id) VALUES (?)",
            (owner_id,)
        )
        return {
            "notify_deleted": True,
            "notify_edited": True,
            "ai_autoreply": False,
            "ai_idle_sec": 60,
            "ai_persona": "default"
        }
    persona = row[4] if row[4] in PERSONAS else "default"
    return {
        "notify_deleted": bool(row[0]),
        "notify_edited": bool(row[1]),
        "ai_autoreply": bool(row[2]),
        "ai_idle_sec": int(row[3]),
        "ai_persona": persona
    }


async def update_user_setting(owner_id: int, field: str, value):
    await get_user_settings(owner_id)
    allowed = {"notify_deleted", "notify_edited", "ai_autoreply", "ai_idle_sec", "ai_persona"}
    if field not in allowed:
        return
    await db_execute(f"UPDATE user_settings SET {field} = ? WHERE owner_id = ?", (value, owner_id))


async def get_chat_ttl(chat_id: int) -> int:
    row = await db_fetchone("SELECT ttl_seconds FROM chat_autodelete WHERE chat_id = ?", (chat_id,))
    return int(row[0]) if row else 0


async def set_chat_ttl(chat_id: int, ttl_seconds: int):
    await db_execute(
        "INSERT INTO chat_autodelete (chat_id, ttl_seconds) VALUES (?, ?) "
        "ON CONFLICT(chat_id) DO UPDATE SET ttl_seconds = excluded.ttl_seconds",
        (chat_id, ttl_seconds)
    )


async def record_game_result(user_id: int | None, user_name: str, won: bool):
    if not user_id:
        return
    await db_execute(
        "INSERT INTO game_stats (user_id, user_name, wins, losses) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET "
        "user_name = excluded.user_name, "
        "wins = wins + ?, "
        "losses = losses + ?",
        (user_id, user_name, 1 if won else 0, 0 if won else 1, 1 if won else 0, 0 if won else 1)
    )


async def get_game_stats(user_id: int | None) -> tuple[int, int]:
    if not user_id:
        return 0, 0
    row = await db_fetchone("SELECT wins, losses FROM game_stats WHERE user_id = ?", (user_id,))
    return (int(row[0]), int(row[1])) if row else (0, 0)


WORDS_LIST = [
    "арбуз", "зебра", "апельсин", "носорог", "город", "дом", "море", "енот",
    "тигр", "ракета", "ананас", "слон", "ночь", "часы", "сыр", "рыба",
    "акула", "автобус", "самолет", "телефон", "ноутбук", "космос", "солнце",
    "экран", "нож", "жираф", "флаг", "гора", "аист", "торт", "танец", "цирк",
    "камень", "нота", "альбом", "метро", "океан", "небо", "облако", "остров",
    "радио", "окно", "олень", "игла", "армия", "яблоко", "озеро", "орёл"
]

RPS_ITEMS = {"rock": "🪨 Камень", "scissors": "✂️ Ножницы", "paper": "📄 Бумага"}


def parse_duration(raw: str) -> int | None:
    s = raw.strip().lower()
    if s in ("off", "0", "выкл", "stop"):
        return 0
    if len(s) < 2:
        return None
    unit = s[-1]
    num_part = s[:-1]
    if not num_part.isdigit():
        return None
    val = int(num_part)
    if val <= 0:
        return None
    multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if unit not in multipliers:
        return None
    return val * multipliers[unit]


def format_duration(seconds: int) -> str:
    if seconds <= 0:
        return "выключено"
    if seconds % 86400 == 0:
        d = seconds // 86400
        return f"{d} д."
    if seconds % 3600 == 0:
        h = seconds // 3600
        return f"{h} ч."
    if seconds % 60 == 0:
        m = seconds // 60
        return f"{m} мин."
    return f"{seconds} сек."


# --- Фоновая задача автоудаления по таймеру и чистки старых записей ---
async def autodelete_worker(bot_instance: Bot):
    while True:
        await asyncio.sleep(5)
        try:
            now = time.time()
            due_rows = await db_fetchall(
                "SELECT id, conn_id, chat_id, message_id FROM scheduled_deletes WHERE delete_at <= ? LIMIT 100",
                (now,)
            )
            if due_rows:
                grouped = {}
                ids_to_remove = []
                for row_id, conn_id, chat_id, msg_id in due_rows:
                    ids_to_remove.append(row_id)
                    grouped.setdefault((conn_id, chat_id), []).append(msg_id)

                for (conn_id, chat_id), msg_ids in grouped.items():
                    for i in range(0, len(msg_ids), 50):
                        chunk = msg_ids[i:i + 50]
                        try:
                            await bot_instance.delete_business_messages(
                                business_connection_id=conn_id,
                                message_ids=chunk
                            )
                        except Exception as e:
                            logging.warning(f"Автоудаление не сработало для {chunk} в чате {chat_id}: {e}")

                placeholders = ",".join("?" for _ in ids_to_remove)
                await db_execute(f"DELETE FROM scheduled_deletes WHERE id IN ({placeholders})", tuple(ids_to_remove))

            # Удаляем из кэша сообщений записи старше 7 дней
            cutoff = now - 7 * 86400
            await db_execute("DELETE FROM cached_messages WHERE timestamp < ?", (cutoff,))
        except Exception as e:
            logging.error(f"Ошибка в фоновом воркере автоудаления: {e}")


# --- Помощники Telegram API ---
async def get_owner_id(bot_instance: Bot, conn_id: str) -> int | None:
    if conn_id in business_owners:
        return business_owners[conn_id]
    try:
        conn = await bot_instance.get_business_connection(conn_id)
        business_owners[conn_id] = conn.user.id
        return conn.user.id
    except Exception as e:
        logging.error(f"Ошибка получения business_connection {conn_id}: {e}")
        return None


async def safe_delete_business_msg(bot_instance: Bot, conn_id: str, msg_id: int) -> bool:
    try:
        await bot_instance.delete_business_messages(
            business_connection_id=conn_id,
            message_ids=[msg_id]
        )
        return True
    except Exception as e:
        logging.warning(f"Не удалось удалить сообщение {msg_id}: {e}")
        return False


def make_heart_text(text: str) -> str:
    heart = (
        "⬜⬜⬜⬜⬜⬜⬜⬜⬜\n"
        "⬜⬜❤️❤️⬜❤️❤️⬜⬜\n"
        "⬜❤️❤️❤️❤️❤️❤️❤️⬜\n"
        "⬜❤️❤️❤️❤️❤️❤️❤️⬜\n"
        "⬜⬜❤️❤️❤️❤️❤️⬜⬜\n"
        "⬜⬜⬜❤️❤️❤️⬜⬜⬜\n"
        "⬜⬜⬜⬜❤️⬜⬜⬜⬜\n"
        "⬜⬜⬜⬜⬜⬜⬜⬜⬜"
    )
    return f"{heart}\n\n{text}"


# --- Генерация цитаты-стикера (.q) ---
def render_quote_webp(author: str, quote_text: str) -> bytes:
    width, height = 512, 340
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        [(12, 12), (width - 12, height - 12)],
        radius=34,
        fill=(28, 35, 48, 248),
        outline=(88, 166, 255, 255),
        width=4
    )
    try:
        font_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 26)
        font_body = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 24)
    except Exception:
        font_title = ImageFont.load_default()
        font_body = ImageFont.load_default()

    draw.text((36, 30), author[:28], fill=(102, 187, 255, 255), font=font_title)

    words = quote_text.split()
    lines, cur = [], ""
    for w in words:
        test = f"{cur} {w}".strip()
        if len(test) <= 30:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)

    y = 78
    for line in lines[:7]:
        draw.text((36, y), line, fill=(245, 247, 250, 255), font=font_body)
        y += 34

    buf = io.BytesIO()
    img.save(buf, format="WEBP")
    return buf.getvalue()


# --- Запрос к нейросети с учётом выбранного характера ---
async def ask_ai_reply(owner_id: int, chat_id: int, user_name: str, user_text: str) -> str | None:
    if not AI_API_KEY:
        return None
    cfg = await get_user_settings(owner_id)
    persona_cfg = PERSONAS.get(cfg["ai_persona"], PERSONAS["default"])
    hist = ai_history.setdefault(chat_id, [])
    hist.append({"role": "user", "content": f"{user_name}: {user_text}"})
    if len(hist) > 10:
        hist[:] = hist[-10:]

    messages = [{"role": "system", "content": persona_cfg["prompt"]}] + hist
    url = f"{AI_BASE_URL.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"}
    payload = {"model": AI_MODEL, "messages": messages, "max_tokens": 250, "temperature": 0.75}

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=15) as resp:
                if resp.status != 200:
                    err = await resp.text()
                    logging.error(f"AI API error {resp.status}: {err}")
                    return None
                data = await resp.json()
                reply = data["choices"][0]["message"]["content"].strip()
                hist.append({"role": "assistant", "content": reply})
                return reply
    except Exception as e:
        logging.error(f"Ошибка запроса к нейросети: {e}")
        return None


# --- Главное меню и панель настроек в ЛС бота ---
async def build_main_menu_keyboard(owner_id: int) -> InlineKeyboardMarkup:
    wins, losses = await get_game_stats(owner_id)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⚙️ Настройки", callback_data="open_settings")],
        [
            InlineKeyboardButton(text="🎮 Игры в ЛС", callback_data="open_games_menu"),
            InlineKeyboardButton(text=f"📊 Статистика ({wins}W/{losses}L)", callback_data="open_stats")
        ],
        [InlineKeyboardButton(text="📋 Все команды", callback_data="show_commands")]
    ])


async def build_settings_keyboard(owner_id: int) -> InlineKeyboardMarkup:
    cfg = await get_user_settings(owner_id)
    del_status = "🟢 ВКЛ" if cfg["notify_deleted"] else "🔴 ВЫКЛ"
    edit_status = "🟢 ВКЛ" if cfg["notify_edited"] else "🔴 ВЫКЛ"
    ai_status = "🟢 ВКЛ" if cfg["ai_autoreply"] else "🔴 ВЫКЛ"
    ai_ready = "" if AI_API_KEY else " (нет AI_API_KEY)"
    persona_title = PERSONAS[cfg["ai_persona"]]["title"]

    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🗑 Уведомления об удалении: {del_status}", callback_data="cfg_toggle_deleted")],
        [InlineKeyboardButton(text=f"✏️ Уведомления об изменении: {edit_status}", callback_data="cfg_toggle_edited")],
        [InlineKeyboardButton(text=f"🤖 ИИ-автоответчик: {ai_status}{ai_ready}", callback_data="cfg_toggle_ai")],
        [InlineKeyboardButton(text=f"🎭 Характер автоответчика: {persona_title}", callback_data="cfg_cycle_persona")],
        [InlineKeyboardButton(text=f"⏱ Задержка ИИ: {cfg['ai_idle_sec']} сек", callback_data="cfg_cycle_idle")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")]
    ])


def build_pm_games_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="❌⭕ Крестики-нолики (vs Бот)", callback_data="pmgame_ttt_bot"),
            InlineKeyboardButton(text="👥 Крестики-нолики (vs Друг)", callback_data="pmgame_ttt_pvp")
        ],
        [
            InlineKeyboardButton(text="🪙 Орёл или Решка", callback_data="pmgame_or"),
            InlineKeyboardButton(text="🚢 Морской бой (3×3)", callback_data="pmgame_bs3")
        ],
        [
            InlineKeyboardButton(text="🚢 Морской бой (5×5)", callback_data="pmgame_bs5"),
            InlineKeyboardButton(text="🔤 Слова", callback_data="pmgame_words")
        ],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")]
    ])


def get_commands_text() -> str:
    return (
        "📋 <b>Команды в бизнес-чатах и ЛС:</b>\n\n"
        "<b>Автоудаление и очистка:</b>\n"
        "• <code>.autodel 1h</code> / <code>.autodel 1d</code> / <code>.autodel 30m</code> / <code>.autodel off</code> — таймер автоудаления входящих сообщений собеседника\n"
        "• <code>.clear_all</code> — очистить кэш переписки в текущем чате и удалить сообщения бота/таймеры\n\n"
        "<b>Утилиты и эффекты:</b>\n"
        "• <code>.calc</code> — инлайн-калькулятор\n"
        "• <code>.q</code> (ответом на сообщение) — стикер-цитата\n"
        "• <code>.l [текст]</code> — сердечко в квадрате\n"
        "• <code>.spam [кол-во] [текст]</code> — быстрый спам с прогресс-баром\n"
        "• <code>.mute</code> / <code>.unmute</code> — мут чата\n\n"
        "<b>Анимации печати:</b>\n"
        "• <code>.f</code>, <code>.hack</code>, <code>.wave</code>, <code>.love</code>, <code>.glitch</code> + [текст]\n\n"
        "<b>Режимы тролля (30 сек):</b>\n"
        "• <code>.troll</code> [<code>anime</code> / <code>boomer</code> / <code>caps</code>]\n\n"
        "<b>Мини-игры:</b>\n"
        "• <code>.x</code> (крестики-нолики), <code>.or</code> (орёл/решка), <code>.s</code> (морской бой), <code>.w</code> (слова), <code>.b</code> (кости), <code>.rps</code>, <code>.duel</code>"
    )


@router.message(Command("start", "settings"))
async def cmd_start(message: Message):
    owner_id = message.from_user.id
    await get_user_settings(owner_id)
    text = (
        "⚙️ <b>Настройки профиля и Секретаря</b>\n\n"
        "Выбери раздел в меню ниже, чтобы настроить уведомления, "
        "характер автоответчика или запустить мини-игры."
        if message.text and "settings" in message.text else
        "👋 <b>Главное меню</b>\n\n"
        "Управляй настройками Секретаря, характером автоответчика и запускай мини-игры прямо здесь."
    )
    kb = await build_settings_keyboard(owner_id) if (message.text and "settings" in message.text) else await build_main_menu_keyboard(owner_id)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


# --- Навигация по меню, настройкам и играм в ЛС ---
@router.callback_query(
    F.data.in_({"open_main_menu", "open_settings", "open_games_menu", "open_stats", "show_commands"})
    | F.data.startswith("cfg_")
)
async def handle_menu_and_settings(callback: CallbackQuery):
    user = callback.from_user
    owner_id = user.id
    data = callback.data

    if data == "open_main_menu":
        await callback.message.edit_text(
            "👋 <b>Главное меню</b>\n\nВыбери нужный раздел:",
            reply_markup=await build_main_menu_keyboard(owner_id),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "open_settings":
        cfg = await get_user_settings(owner_id)
        p_title = PERSONAS[cfg["ai_persona"]]["title"]
        await callback.message.edit_text(
            f"⚙️ <b>Настройки профиля и автоответчика</b>\n\n"
            f"Текущий характер ИИ: <b>{p_title}</b>\n"
            f"Задержка ответа: <b>{cfg['ai_idle_sec']} сек</b>",
            reply_markup=await build_settings_keyboard(owner_id),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "open_games_menu":
        await callback.message.edit_text(
            "🎮 <b>Мини-игры в ЛС</b>\n\nВыбери игру:",
            reply_markup=build_pm_games_keyboard(),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "open_stats":
        wins, losses = await get_game_stats(owner_id)
        total = wins + losses
        wr = int((wins / total) * 100) if total > 0 else 0
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")]
        ])
        await callback.message.edit_text(
            f"📊 <b>Статистика игр — {user.full_name}</b>\n\n"
            f"🏆 Побед: <b>{wins}</b>\n"
            f"💀 Поражений: <b>{losses}</b>\n"
            f"📈 Винрейт: <b>{wr}%</b>",
            reply_markup=kb,
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "show_commands":
        await callback.message.answer(get_commands_text(), parse_mode="HTML")
        await callback.answer()
        return

    cfg = await get_user_settings(owner_id)
    if data == "cfg_toggle_deleted":
        await update_user_setting(owner_id, "notify_deleted", 0 if cfg["notify_deleted"] else 1)
    elif data == "cfg_toggle_edited":
        await update_user_setting(owner_id, "notify_edited", 0 if cfg["notify_edited"] else 1)
    elif data == "cfg_toggle_ai":
        if not AI_API_KEY and not cfg["ai_autoreply"]:
            await callback.answer("⚠️ Сначала задай AI_API_KEY в переменных окружения!", show_alert=True)
            return
        await update_user_setting(owner_id, "ai_autoreply", 0 if cfg["ai_autoreply"] else 1)
    elif data == "cfg_cycle_persona":
        cur_p = cfg["ai_persona"]
        nxt_p = PERSONA_ORDER[(PERSONA_ORDER.index(cur_p) + 1) % len(PERSONA_ORDER)]
        await update_user_setting(owner_id, "ai_persona", nxt_p)
    elif data == "cfg_cycle_idle":
        steps = [15, 30, 60, 180, 300]
        cur = cfg["ai_idle_sec"]
        nxt = steps[(steps.index(cur) + 1) % len(steps)] if cur in steps else 60
        await update_user_setting(owner_id, "ai_idle_sec", nxt)

    updated = await get_user_settings(owner_id)
    p_title = PERSONAS[updated["ai_persona"]]["title"]
    await callback.message.edit_text(
        f"⚙️ <b>Настройки профиля и автоответчика</b>\n\n"
        f"Текущий характер ИИ: <b>{p_title}</b>\n"
        f"Задержка ответа: <b>{updated['ai_idle_sec']} сек</b>",
        reply_markup=await build_settings_keyboard(owner_id),
        parse_mode="HTML"
    )
    await callback.answer("Сохранено ✅")


# --- Запуск мини-игр по кнопкам в ЛС ---
@router.callback_query(F.data.startswith("pmgame_"))
async def handle_pm_game_launch(callback: CallbackQuery):
    try:
        chat_id = callback.message.chat.id
        owner_id = callback.from_user.id
        kind = callback.data.split("_", 1)[1]

        if kind == "ttt_bot":
            board = [" "] * 9
            games_state[chat_id] = {
                "game": "ttt", "mode": "bot", "board": board,
                "owner_id": owner_id, "opponent_id": None,
                "turn_role": "owner", "turn_symbol": "❌"
            }
            await callback.message.answer("❌⭕ <b>Крестики-нолики (против бота)</b>\nТвой ход (❌):", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")

        elif kind == "ttt_pvp":
            board = [" "] * 9
            games_state[chat_id] = {
                "game": "ttt", "mode": "pvp", "board": board,
                "owner_id": owner_id, "opponent_id": None,
                "turn_role": "owner", "turn_symbol": "❌"
            }
            await callback.message.answer("❌⭕ <b>Крестики-нолики (2 игрока)</b>\nХод игрока 1 (❌):", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")

        elif kind == "or":
            games_state[chat_id] = {
                "game": "or", "owner_id": owner_id, "opponent_id": None,
                "p1": None, "p2": None, "turn": "owner", "solo": True
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🦅 Орёл", callback_data="or_p1_heads"),
                InlineKeyboardButton(text="🪙 Решка", callback_data="or_p1_tails")
            ]])
            await callback.message.answer("🪙 <b>Орёл или Решка</b>\nВыбирай сторону — бот уже загадал:", reply_markup=kb, parse_mode="HTML")

        elif kind == "bs3":
            ships = set(random.sample(range(9), 2))
            games_state[chat_id] = {
                "game": "bs", "size": 3, "ships": ships, "hits": set(), "misses": set(),
                "shots": 6, "owner_id": owner_id, "opponent_id": None,
                "turn_role": "owner", "scores": {"owner": 0, "opponent": 0}, "solo": True
            }
            await callback.message.answer("🚢 <b>Морской бой (3×3, 2 корабля)</b>\nУ тебя 6 выстрелов:", reply_markup=build_battleship_keyboard(set(), set(), 3), parse_mode="HTML")

        elif kind == "bs5":
            ships = set(random.sample(range(25), 5))
            games_state[chat_id] = {
                "game": "bs", "size": 5, "ships": ships, "hits": set(), "misses": set(),
                "shots": 14, "owner_id": owner_id, "opponent_id": None,
                "turn_role": "owner", "scores": {"owner": 0, "opponent": 0}, "solo": True
            }
            await callback.message.answer("🚢 <b>Морской бой (5×5, 5 кораблей)</b>\nУ тебя 14 выстрелов:", reply_markup=build_battleship_keyboard(set(), set(), 5), parse_mode="HTML")

        elif kind == "words":
            start_word = random.choice(WORDS_LIST)
            word_games[chat_id] = {
                "last_word": start_word, "used": {start_word},
                "owner_id": owner_id, "turn": "owner", "solo_bot": True
            }
            next_char = get_next_letter(start_word).upper()
            await callback.message.answer(
                f"🔤 <b>Игра в Слова (против бота)</b>\n"
                f"Моё слово: <b>{start_word.capitalize()}</b>\n"
                f"Напиши слово на букву «<b>{next_char}</b>» (стоп: <code>.w stop</code>)",
                parse_mode="HTML"
            )

        await callback.answer()
    except Exception as e:
        logging.error(f"Ошибка запуска мини-игры {callback.data}: {e}")
        await callback.answer("⚠️ Не удалось запустить игру.", show_alert=True)


# --- Анимации печати ---
async def run_typing_animation(message: Message, mode: str, target_text: str):
    try:
        msg = await message.answer("⏳")
        if mode == "f":
            cur = ""
            for ch in target_text:
                cur += ch
                await msg.edit_text(f"{cur}▌")
                await asyncio.sleep(0.14)
            await msg.edit_text(target_text)
        elif mode == "hack":
            alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789@#$%&*"
            revealed = ""
            for ch in target_text:
                if ch != " ":
                    for _ in range(2):
                        noise = "".join(random.choice(alphabet) for _ in range(max(1, len(target_text) - len(revealed))))
                        await msg.edit_text(f"<code>{revealed}{noise}</code>", parse_mode="HTML")
                        await asyncio.sleep(0.08)
                revealed += ch
            await msg.edit_text(f"🔓 <b>{target_text}</b>", parse_mode="HTML")
        elif mode == "wave":
            clean = target_text.lower()
            for i in range(len(clean)):
                if clean[i] == " ":
                    continue
                waved = clean[:i] + clean[i].upper() + clean[i + 1:]
                await msg.edit_text(f"🌊 {waved}")
                await asyncio.sleep(0.12)
            await msg.edit_text(target_text)
        elif mode == "love":
            for fr in ["💓", "💗", "💖", "💘", "❤️"]:
                await msg.edit_text(f"{fr} {target_text} {fr}")
                await asyncio.sleep(0.22)
        elif mode == "glitch":
            marks = ["̷", "̸", "̶", "̴"]
            for _ in range(5):
                glitched = "".join(c + (random.choice(marks) if c != " " and random.random() < 0.5 else "") for c in target_text)
                await msg.edit_text(f"⚡ {glitched}")
                await asyncio.sleep(0.18)
            await msg.edit_text(target_text)
    except Exception as e:
        logging.warning(f"Ошибка анимации {mode}: {e}")


# --- Тематический тролль ---
async def troll_edit_loop(bot_instance: Bot, conn_id: str, chat_id: int, msg_id: int, original_text: str, style: str):
    def transform(s: str, step: int) -> str:
        if style == "anime":
            words = s.split()
            stuttered = [f"{w[0]}-{w}" if (len(w) > 2 and random.random() < 0.65) else w for w in words]
            suffixes = [" н-ня~ 🌸", " с-сенпай... 👉👈", " уву~ ✨", " б-бака!! 😳", " >w<"]
            return " ".join(stuttered) + random.choice(suffixes)
        if style == "boomer":
            prefixes = ["Ох, спина болит... ", "Вот в наше время такого не было: ", "Кхм-кхм, слушай сюда: "]
            return random.choice(prefixes) + s.lower() + " ...тьфу ты, молодёжь 👴"
        if style == "caps":
            endings = ["!!1!", " ААААА!!", " Я НЕ КРИЧУ!!", " 😱🔥"]
            return s.upper() + random.choice(endings)

        emojis = ["🤡", "💀", "🔥", "👹", "🤪", "💩"]
        marks = ["̷", "̸", "̶"]
        out = []
        for ch in s:
            if ch == " ":
                out.append(f" {random.choice(emojis)} " if random.random() < 0.35 else " ")
            else:
                c = ch.upper() if random.random() < 0.5 else ch.lower()
                if step >= 2 and random.random() < 0.4:
                    c += random.choice(marks)
                out.append(c)
        return f"{random.choice(emojis)} {''.join(out)} {random.choice(emojis)}"

    for step in range(1, 6):
        await asyncio.sleep(0.5)
        try:
            await bot_instance.edit_message_text(
                business_connection_id=conn_id,
                chat_id=chat_id,
                message_id=msg_id,
                text=transform(original_text, step)[:4000]
            )
        except Exception as e:
            logging.warning(f"Ошибка edit_message_text в тролле: {e}")
            break


# --- Инлайн-калькулятор ---
def build_calc_keyboard() -> InlineKeyboardMarkup:
    buttons = [
        [("C", "calc_C"), ("⌫", "calc_back"), ("(", "calc_("), (")", "calc_)")],
        [("7", "calc_7"), ("8", "calc_8"), ("9", "calc_9"), ("÷", "calc_/")],
        [("4", "calc_4"), ("5", "calc_5"), ("6", "calc_6"), ("×", "calc_*")],
        [("1", "calc_1"), ("2", "calc_2"), ("3", "calc_3"), ("−", "calc_-")],
        [("0", "calc_0"), (".", "calc_."), ("=", "calc_="), ("+", "calc_+")]
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in buttons]
    )


def safe_eval_calc(expr: str) -> str:
    allowed = set("0123456789+-*/.() ")
    if not expr or any(ch not in allowed for ch in expr):
        return "Ошибка"
    try:
        res = eval(expr, {"__builtins__": None}, {})
        if isinstance(res, float):
            res = round(res, 8)
            if res.is_integer():
                res = int(res)
        return str(res)
    except Exception:
        return "Ошибка"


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
    wins = [(0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6)]
    for a, b, c in wins:
        if board[a] != " " and board[a] == board[b] == board[c]:
            return board[a]
    return "draw" if " " not in board else None


def bot_choose_ttt_move(board: list[str]) -> int | None:
    free = [i for i, v in enumerate(board) if v == " "]
    if not free:
        return None
    # Пробуем выиграть сразу
    for i in free:
        copy = board[:]
        copy[i] = "⭕"
        if check_ttt_winner(copy) == "⭕":
            return i
    # Блокируем победный ход крестиков
    for i in free:
        copy = board[:]
        copy[i] = "❌"
        if check_ttt_winner(copy) == "❌":
            return i
    if 4 in free:
        return 4
    return random.choice(free)


def build_battleship_keyboard(hits: set[int], misses: set[int], size: int = 5) -> InlineKeyboardMarkup:
    rows = []
    for r in range(size):
        row = []
        for c in range(size):
            idx = r * size + c
            label = "💥" if idx in hits else ("💦" if idx in misses else "🌊")
            row.append(InlineKeyboardButton(text=label, callback_data=f"bs_{idx}"))
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_next_letter(word: str) -> str:
    for ch in reversed(word.lower()):
        if ch not in ("ь", "ъ", "ы", "й"):
            return ch
    return word[-1].lower()


def can_player_act(state: dict, clicker_id: int) -> tuple[bool, str]:
    owner_id = state["owner_id"]
    turn_role = state.get("turn_role") or state.get("turn")

    if state.get("solo") or state.get("mode") == "bot":
        if clicker_id != owner_id:
            return False, "⏳ Это игра владельца чата!"
        return True, ""

    if turn_role == "owner":
        if clicker_id != owner_id:
            return False, "⏳ Сейчас очередь игрока 1 (владельца)!"
        return True, ""

    if clicker_id == owner_id:
        return False, "⏳ Сейчас очередь второго игрока! Нельзя ходить за него."

    if state.get("opponent_id") is None:
        state["opponent_id"] = clicker_id
    elif clicker_id != state["opponent_id"]:
        return False, "🚫 В этой партии уже участвует другой игрок."

    return True, ""


# --- Подключение бизнес-аккаунта ---
@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    business_owners[connection.id] = connection.user.id
    await get_user_settings(connection.user.id)
    logging.info(f"✅ Бот подключен: {connection.user.full_name} (ID: {connection.user.id})")
    try:
        await bot.send_message(
            chat_id=connection.user.id,
            text="✅ Бизнес-аккаунт подключён! Выбери действие в меню:",
            reply_markup=await build_main_menu_keyboard(connection.user.id)
        )
    except Exception as e:
        logging.warning(f"Не удалось отправить меню в ЛС: {e}")


# --- Главный обработчик бизнес-сообщений ---
@router.business_message()
async def handle_business_message(message: Message, bot_instance: Bot):
    if not message.business_connection_id:
        return

    conn_id = message.business_connection_id
    owner_id = await get_owner_id(bot_instance, conn_id)
    if not owner_id:
        return

    cfg = await get_user_settings(owner_id)
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None
    user_name = message.from_user.full_name if message.from_user else "Юзер"
    chat_title = message.chat.full_name or message.chat.title or str(chat_id)
    content = message.text or message.caption
    text = (message.text or "").strip()
    text_lower = text.lower()
    now_ts = time.time()

    if user_id == owner_id:
        last_owner_seen[owner_id] = now_ts

    # 1. Сохраняем сообщение в БД для слежки и .clear_all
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

        await db_execute(
            "INSERT INTO cached_messages (conn_id, chat_id, message_id, text, user_id, user_name, chat_title, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(conn_id, message_id) DO UPDATE SET text = excluded.text, timestamp = excluded.timestamp",
            (conn_id, chat_id, message.message_id, content, user_id, user_name, chat_title, now_ts)
        )

    # 2. Если включён таймер автоудаления для входящих сообщений собеседника — ставим задачу в БД
    ttl = await get_chat_ttl(chat_id)
    if ttl > 0 and user_id != owner_id:
        await db_execute(
            "INSERT INTO scheduled_deletes (conn_id, chat_id, message_id, delete_at) VALUES (?, ?, ?, ?)",
            (conn_id, chat_id, message.message_id, now_ts + ttl)
        )

    # 3. Режим тролля
    if user_id == owner_id and chat_id in troll_mode:
        if now_ts > troll_mode[chat_id]["expires"]:
            del troll_mode[chat_id]
        elif text and not text_lower.startswith("."):
            style = troll_mode[chat_id]["style"]
            asyncio.create_task(troll_edit_loop(bot_instance, conn_id, chat_id, message.message_id, text, style))
            return

    # 4. Активная игра в слова
    if chat_id in word_games and text and not text_lower.startswith("."):
        try:
            game = word_games[chat_id]
            if not game.get("solo_bot"):
                if game["turn"] == "owner" and user_id != game["owner_id"]:
                    return
                if game["turn"] == "opponent" and user_id == game["owner_id"]:
                    await message.answer("⏳ Сейчас ход собеседника! Подожди его слово.")
                    return

            expected_letter = get_next_letter(game["last_word"])
            candidate = text_lower.split()[0].strip(".,!?ё")
            if text_lower.startswith("ё"):
                candidate = "е" + candidate[1:] if len(candidate) > 1 else "е"

            if candidate and candidate.startswith(expected_letter) and candidate not in game["used"]:
                game["used"].add(candidate)
                game["last_word"] = candidate
                next_char = get_next_letter(candidate)

                if game.get("solo_bot"):
                    bot_word = next(
                        (w for w in random.sample(WORDS_LIST, len(WORDS_LIST))
                         if w.startswith(next_char) and w not in game["used"]),
                        None
                    )
                    if bot_word:
                        game["used"].add(bot_word)
                        game["last_word"] = bot_word
                        await message.answer(
                            f"✅ Принято: <b>{candidate.capitalize()}</b>\n"
                            f"Мой ход: <b>{bot_word.capitalize()}</b> (тебе на «<b>{get_next_letter(bot_word).upper()}</b>»)",
                            parse_mode="HTML"
                        )
                    else:
                        del word_games[chat_id]
                        await record_game_result(user_id, user_name, True)
                        await message.answer(f"🏆 Я не знаю слов на «{next_char.upper()}»! Ты победил!")
                else:
                    game["turn"] = "opponent" if user_id == game["owner_id"] else "owner"
                    who_next = "собеседника" if game["turn"] == "opponent" else "владельца"
                    await message.answer(
                        f"✅ Слово <b>{candidate.capitalize()}</b> принято!\n"
                        f"Теперь ход <b>{who_next}</b> на букву «<b>{next_char.upper()}</b>».",
                        parse_mode="HTML"
                    )
            else:
                await message.answer(
                    f"❌ Нужно новое слово на букву «<b>{expected_letter.upper()}</b>» (стоп: <code>.w stop</code>).",
                    parse_mode="HTML"
                )
            return
        except Exception as e:
            logging.error(f"Ошибка в игре Слова: {e}")
            word_games.pop(chat_id, None)

    # 5. Команды владельца
    if user_id == owner_id:
        if text_lower == ".help":
            await message.answer(get_commands_text(), parse_mode="HTML")
            return

        elif text_lower.startswith(".autodel"):
            parts = text.split(maxsplit=1)
            if len(parts) < 2:
                cur_ttl = await get_chat_ttl(chat_id)
                await message.answer(
                    f"⏳ Текущий таймер автоудаления входящих: <b>{format_duration(cur_ttl)}</b>\n"
                    f"Пример: <code>.autodel 1h</code>, <code>.autodel 1d</code>, <code>.autodel off</code>",
                    parse_mode="HTML"
                )
                return
            seconds = parse_duration(parts[1])
            if seconds is None:
                await message.answer("❌ Неверный формат. Используй <code>10s</code>, <code>30m</code>, <code>1h</code>, <code>1d</code> или <code>off</code>.", parse_mode="HTML")
                return
            await set_chat_ttl(chat_id, seconds)
            if seconds == 0:
                await message.answer("🗑 Автоудаление входящих сообщений в этом чате <b>выключено</b>.", parse_mode="HTML")
            else:
                await message.answer(f"⏳ Автоудаление входящих сообщений включено: через <b>{format_duration(seconds)}</b>.", parse_mode="HTML")
            return

        elif text_lower == ".clear_all":
            rows = await db_fetchall(
                "SELECT message_id FROM cached_messages WHERE conn_id = ? AND chat_id = ?",
                (conn_id, chat_id)
            )
            msg_ids = [int(r[0]) for r in rows]
            if message.message_id not in msg_ids:
                msg_ids.append(message.message_id)

            deleted_ok = 0
            for i in range(0, len(msg_ids), 50):
                chunk = msg_ids[i:i + 50]
                try:
                    await bot_instance.delete_business_messages(
                        business_connection_id=conn_id,
                        message_ids=chunk
                    )
                    deleted_ok += len(chunk)
                except Exception as e:
                    logging.warning(f"Частичная ошибка при .clear_all в чате {chat_id}: {e}")

            await db_execute("DELETE FROM cached_messages WHERE conn_id = ? AND chat_id = ?", (conn_id, chat_id))
            await db_execute("DELETE FROM scheduled_deletes WHERE conn_id = ? AND chat_id = ?", (conn_id, chat_id))
            await message.answer(
                f"🧹 История чата в кэше очищена, отправлен запрос на удаление {deleted_ok} сообщений.\n"
                f"<i>Примечание: Telegram Business API позволяет боту удалять только сообщения, отправленные через бота; "
                f"сообщения участников в чужих/личных диалогах могут оставаться на стороне клиента.</i>",
                parse_mode="HTML"
            )
            return

        elif text_lower == ".calc":
            await safe_delete_business_msg(bot_instance, conn_id, message.message_id)
            calc_state[chat_id] = {"expr": "", "owner_id": owner_id}
            await message.answer("🧮 <b>Калькулятор</b>\n<code>0</code>", reply_markup=build_calc_keyboard(), parse_mode="HTML")
            return

        elif text_lower == ".q":
            await safe_delete_business_msg(bot_instance, conn_id, message.message_id)
            replied = message.reply_to_message
            if not replied:
                await message.answer("❌ Ответь командой <code>.q</code> на сообщение, чтобы сделать стикер.", parse_mode="HTML")
                return
            q_author = replied.from_user.full_name if replied.from_user else "Цитата"
            q_text = replied.text or replied.caption or "[Медиа]"
            webp_bytes = render_quote_webp(q_author, q_text)
            await message.answer_sticker(BufferedInputFile(webp_bytes, filename="quote.webp"))
            return

        elif text_lower == ".mute":
            muted_chats[chat_id] = True
            await message.answer("🔇 Мут включён.")
            return

        elif text_lower == ".unmute":
            muted_chats[chat_id] = False
            await message.answer("🔊 Мут выключен.")
            return

        elif text_lower.startswith(".troll"):
            parts = text_lower.split(maxsplit=1)
            style = parts[1].strip() if len(parts) > 1 and parts[1].strip() in ("anime", "boomer", "caps") else "classic"
            troll_mode[chat_id] = {"expires": now_ts + 30, "style": style}
            names = {"classic": "классический", "anime": "аниме 🌸", "boomer": "дед 👴", "caps": "капс 😱"}
            await message.answer(f"🤡 Режим Тролля (<b>{names[style]}</b>) включён на 30 секунд!", parse_mode="HTML")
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
                return

            await safe_delete_business_msg(bot_instance, conn_id, message.message_id)
            status_msg = await message.answer(f"📤 Отправка: [░░░░░░░░░░] 0% (0/{count})")
            update_step = max(1, count // 4)

            for i in range(1, count + 1):
                try:
                    await message.answer(spam_text)
                    await asyncio.sleep(0.03)
                except Exception:
                    await asyncio.sleep(1.0)

                if i % update_step == 0 or i == count:
                    percent = int((i / count) * 100)
                    filled = int(10 * i / count)
                    bar = "█" * filled + "░" * (10 - filled)
                    try:
                        await status_msg.edit_text(f"📤 Отправка: [{bar}] {percent}% ({i}/{count})")
                    except Exception:
                        pass

            await asyncio.sleep(0.4)
            await safe_delete_business_msg(bot_instance, conn_id, status_msg.message_id)
            return

        elif text_lower.startswith(".l "):
            heart_text = text[3:].strip()
            if heart_text:
                await safe_delete_business_msg(bot_instance, conn_id, message.message_id)
                await message.answer(make_heart_text(heart_text))
            return

        for cmd_prefix, mode in [(".f ", "f"), (".hack ", "hack"), (".wave ", "wave"), (".love ", "love"), (".glitch ", "glitch")]:
            if text_lower.startswith(cmd_prefix):
                anim_text = text[len(cmd_prefix):].strip()
                if anim_text:
                    await safe_delete_business_msg(bot_instance, conn_id, message.message_id)
                    asyncio.create_task(run_typing_animation(message, mode, anim_text))
                return

        # --- ИГРЫ ---
        if text_lower == ".or":
            games_state[chat_id] = {"game": "or", "owner_id": owner_id, "opponent_id": None, "p1": None, "p2": None, "turn": "owner"}
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🦅 Орёл", callback_data="or_p1_heads"),
                InlineKeyboardButton(text="🪙 Решка", callback_data="or_p1_tails")
            ]])
            await message.answer("🪙 <b>Орёл или Решка</b>!\nХод владельца — выбирай сторону:", reply_markup=kb, parse_mode="HTML")
            return

        elif text_lower == ".b":
            games_state[chat_id] = {
                "game": "b", "owner_id": owner_id, "opponent_id": None,
                "p1": None, "p2": None, "turn": "owner", "scores": {"owner": 0, "opponent": 0}, "round": 1
            }
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎲 Бросить кубик (Владелец)", callback_data="b_p1")]])
            await message.answer("🎲 <b>Кости (до 3 побед)</b> — Раунд 1!\nХод владельца:", reply_markup=kb, parse_mode="HTML")
            return

        elif text_lower == ".rps":
            games_state[chat_id] = {"game": "rps", "owner_id": owner_id, "opponent_id": None, "p1": None, "turn": "owner"}
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🪨", callback_data="rps_p1_rock"),
                InlineKeyboardButton(text="✂️", callback_data="rps_p1_scissors"),
                InlineKeyboardButton(text="📄", callback_data="rps_p1_paper")
            ]])
            await message.answer("✊✌️✋ <b>Камень, ножницы, бумага!</b>\nХод владельца:", reply_markup=kb, parse_mode="HTML")
            return

        elif text_lower == ".duel":
            games_state[chat_id] = {"game": "duel", "owner_id": owner_id, "opponent_id": None, "ready": False}
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🤝 Принять дуэль", callback_data="duel_join")]])
            await message.answer("🤠 <b>Ковбойская дуэль!</b>\nЖдём нажатия кнопки:", reply_markup=kb, parse_mode="HTML")
            return

        elif text_lower == ".w stop":
            if chat_id in word_games:
                del word_games[chat_id]
                await message.answer("🛑 Игра в слова остановлена.")
            return

        elif text_lower == ".w":
            start_word = random.choice(WORDS_LIST)
            word_games[chat_id] = {"last_word": start_word, "used": {start_word}, "owner_id": owner_id, "turn": "opponent"}
            next_char = get_next_letter(start_word).upper()
            await message.answer(
                f"🔤 <b>Игра в Слова!</b>\nСтартовое слово: <b>{start_word.capitalize()}</b>\n"
                f"Первым ходит <b>собеседник</b> на букву «<b>{next_char}</b>» (стоп: <code>.w stop</code>)",
                parse_mode="HTML"
            )
            return

        elif text_lower == ".x":
            board = [" "] * 9
            games_state[chat_id] = {"game": "ttt", "mode": "pvp", "board": board, "owner_id": owner_id, "opponent_id": None, "turn_role": "owner", "turn_symbol": "❌"}
            await message.answer("❌⭕ <b>Крестики-нолики!</b>\nХод владельца (❌):", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")
            return

        elif text_lower == ".s":
            ships = set(random.sample(range(25), 5))
            games_state[chat_id] = {
                "game": "bs", "size": 5, "ships": ships, "hits": set(), "misses": set(), "shots": 14,
                "owner_id": owner_id, "opponent_id": None, "turn_role": "owner", "scores": {"owner": 0, "opponent": 0}
            }
            await message.answer(
                "🚢 <b>Морской бой (5×5, 5 кораблей)</b>\nСтреляете по очереди! Сейчас ход <b>владельца</b>:",
                reply_markup=build_battleship_keyboard(set(), set(), 5),
                parse_mode="HTML"
            )
            return

    # 6. Мут чужих сообщений
    if muted_chats.get(chat_id, False) and user_id != owner_id:
        await safe_delete_business_msg(bot_instance, conn_id, message.message_id)
        return

    # 7. Автоответчик ИИ с учётом выбранного характера
    if user_id != owner_id and text and cfg["ai_autoreply"]:
        idle = now_ts - last_owner_seen.get(owner_id, 0)
        if idle >= cfg["ai_idle_sec"]:
            ai_reply = await ask_ai_reply(owner_id, chat_id, user_name, text)
            if ai_reply:
                p_icon = PERSONAS[cfg["ai_persona"]]["title"].split()[0]
                await message.answer(f"{p_icon} {ai_reply}")


# --- Обработка кнопок калькулятора ---
@router.callback_query(F.data.startswith("calc_"))
async def handle_calc_callbacks(callback: CallbackQuery):
    try:
        chat_id = callback.message.chat.id
        state = calc_state.get(chat_id)
        if not state:
            state = {"expr": "", "owner_id": callback.from_user.id}
            calc_state[chat_id] = state

        if callback.from_user.id != state["owner_id"]:
            await callback.answer("Это калькулятор владельца чата!", show_alert=True)
            return

        token = callback.data.split("_", 1)[1]
        expr = state["expr"]

        if token == "C":
            expr = ""
        elif token == "back":
            expr = expr[:-1]
        elif token == "=":
            expr = safe_eval_calc(expr)
            if expr == "Ошибка":
                state["expr"] = ""
                await callback.message.edit_text("🧮 <b>Калькулятор</b>\n<code>Ошибка вычисления</code>", reply_markup=build_calc_keyboard(), parse_mode="HTML")
                await callback.answer()
                return
        else:
            if len(expr) < 28:
                expr += token

        state["expr"] = expr
        display = expr if expr else "0"
        await callback.message.edit_text(f"🧮 <b>Калькулятор</b>\n<code>{display}</code>", reply_markup=build_calc_keyboard(), parse_mode="HTML")
        await callback.answer()
    except Exception as e:
        logging.error(f"Ошибка в калькуляторе: {e}")
        await callback.answer("⚠️ Ошибка калькулятора", show_alert=True)


# --- Обработка кнопок игр ---
@router.callback_query(
    F.data.startswith("or_") | F.data.startswith("b_") | F.data.startswith("ttt_")
    | F.data.startswith("bs_") | F.data.startswith("rps_") | F.data.startswith("duel_")
)
async def handle_game_callbacks(callback: CallbackQuery):
    try:
        chat_id = callback.message.chat.id
        clicker = callback.from_user
        clicker_id = clicker.id
        clicker_name = clicker.full_name or "Игрок"
        data = callback.data
        state = games_state.get(chat_id)

        if not state:
            await callback.answer("Игра не найдена или уже завершена.", show_alert=True)
            return

        # Дуэль
        if state["game"] == "duel":
            if data == "duel_join":
                if clicker_id == state["owner_id"]:
                    await callback.answer("Ждём нажатия второго игрока!", show_alert=True)
                    return
                state["opponent_id"] = clicker_id
                await callback.message.edit_text("🤠 Дуэль принята! Ждите сигнал <b>ОГОНЬ!</b>", parse_mode="HTML")
                await callback.answer()
                await asyncio.sleep(random.uniform(2.0, 4.5))
                if chat_id in games_state and games_state[chat_id]["game"] == "duel":
                    games_state[chat_id]["ready"] = True
                    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔫 ВЫСТРЕЛИТЬ!", callback_data="duel_shoot")]])
                    await callback.message.edit_text("🔥 <b>ОГОНЬ! ЖМИ НА КУРОК!</b>", reply_markup=kb, parse_mode="HTML")
                return

            elif data == "duel_shoot":
                if clicker_id not in (state["owner_id"], state["opponent_id"]):
                    await callback.answer("Ты не участвуешь в дуэли!", show_alert=True)
                    return
                if not state["ready"]:
                    await callback.answer("Фальстарт!", show_alert=True)
                    return
                won = clicker_id == state["owner_id"]
                await record_game_result(clicker_id, clicker_name, won)
                winner = "Владелец" if won else clicker_name
                await callback.message.edit_text(f"🏆 <b>Бах!</b> Побеждает <b>{winner}</b>!", parse_mode="HTML")
                del games_state[chat_id]
                await callback.answer()
                return

        allowed, err_msg = can_player_act(state, clicker_id)
        if not allowed:
            await callback.answer(err_msg, show_alert=True)
            return

        # Орёл или решка
        if state["game"] == "or":
            names = {"heads": "Орёл", "tails": "Решка"}
            if data.startswith("or_p1_"):
                choice = data.split("_")[2]
                if state.get("solo"):
                    bot_pick = random.choice(["heads", "tails"])
                    won = choice == bot_pick
                    await record_game_result(clicker_id, clicker_name, won)
                    res_text = "Ты победил! 🎉" if won else "Бот угадал, ты проиграл! 🤖"
                    await callback.message.edit_text(
                        f"🪙 Ты выбрал: <b>{names[choice]}</b>\n"
                        f"Бот загадал: <b>{names[bot_pick]}</b>\n"
                        f"Итог: <b>{res_text}</b>",
                        parse_mode="HTML"
                    )
                    del games_state[chat_id]
                else:
                    state["p1"] = choice
                    state["turn"] = "opponent"
                    kb = InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(text="🦅 Орёл", callback_data="or_p2_heads"),
                        InlineKeyboardButton(text="🪙 Решка", callback_data="or_p2_tails")
                    ]])
                    await callback.message.edit_text(f"Владелец выбрал: <b>{names[choice]}</b>\nОчередь <b>собеседника</b>:", reply_markup=kb, parse_mode="HTML")
            elif data.startswith("or_p2_"):
                p2 = data.split("_")[2]
                res = random.choice(["heads", "tails"])
                p1_w, p2_w = state["p1"] == res, p2 == res
                await record_game_result(state["owner_id"], "Владелец", p1_w)
                await record_game_result(clicker_id, clicker_name, p2_w)
                win = "Ничья!" if (p1_w and p2_w) else ("Победил владелец!" if p1_w else ("Победил собеседник!" if p2_w else "Никто не угадал!"))
                await callback.message.edit_text(
                    f"🪙 Выпало: <b>{names[res]}</b>\nВладелец: {names[state['p1']]} | Собеседник: {names[p2]}\nРезультат: <b>{win}</b>",
                    parse_mode="HTML"
                )
                del games_state[chat_id]
            await callback.answer()

        # Кости
        elif state["game"] == "b":
            if data == "b_p1":
                state["p1"] = random.randint(1, 6)
                state["turn"] = "opponent"
                kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎲 Бросить кубик (Собеседник)", callback_data="b_p2")]])
                await callback.message.edit_text(
                    f"🎲 Раунд {state['round']} | Счёт {state['scores']['owner']}:{state['scores']['opponent']}\n"
                    f"Владелец выбросил: <b>{state['p1']}</b>\nОчередь <b>собеседника</b>:",
                    reply_markup=kb, parse_mode="HTML"
                )
            elif data == "b_p2":
                p2 = random.randint(1, 6)
                p1 = state["p1"]
                if p1 > p2:
                    state["scores"]["owner"] += 1
                    r_msg = "Раунд за владельцем!"
                elif p2 > p1:
                    state["scores"]["opponent"] += 1
                    r_msg = "Раунд за собеседником!"
                else:
                    r_msg = "Ничья в раунде!"

                so, sp = state["scores"]["owner"], state["scores"]["opponent"]
                if so >= 3 or sp >= 3:
                    owner_won = so > sp
                    await record_game_result(state["owner_id"], "Владелец", owner_won)
                    await record_game_result(clicker_id, clicker_name, not owner_won)
                    champ = "Владелец" if owner_won else "Собеседник"
                    await callback.message.edit_text(
                        f"🏆 <b>Игра окончена! Победил {champ}!</b>\nФинальный счёт: {so} : {sp}",
                        parse_mode="HTML"
                    )
                    del games_state[chat_id]
                else:
                    state["round"] += 1
                    state["turn"] = "owner"
                    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎲 Бросить кубик (Владелец)", callback_data="b_p1")]])
                    await callback.message.edit_text(
                        f"🎲 Бросок: {p1} против {p2} — {r_msg}\nСчёт: <b>{so} : {sp}</b> (до 3 побед)\nРаунд {state['round']} — ход владельца:",
                        reply_markup=kb, parse_mode="HTML"
                    )
            await callback.answer()

        # Камень, ножницы, бумага
        elif state["game"] == "rps":
            if data.startswith("rps_p1_"):
                state["p1"] = data.split("_")[2]
                state["turn"] = "opponent"
                kb = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="🪨", callback_data="rps_p2_rock"),
                    InlineKeyboardButton(text="✂️", callback_data="rps_p2_scissors"),
                    InlineKeyboardButton(text="📄", callback_data="rps_p2_paper")
                ]])
                await callback.message.edit_text("✊✌️✋ Владелец сделал выбор!\nТеперь ход <b>собеседника</b>:", reply_markup=kb, parse_mode="HTML")
            elif data.startswith("rps_p2_"):
                p2 = data.split("_")[2]
                p1 = state["p1"]
                beats = {"rock": "scissors", "scissors": "paper", "paper": "rock"}
                if p1 == p2:
                    res = "Ничья!"
                elif beats[p1] == p2:
                    res = "Победил владелец!"
                    await record_game_result(state["owner_id"], "Владелец", True)
                    await record_game_result(clicker_id, clicker_name, False)
                else:
                    res = "Победил собеседник!"
                    await record_game_result(state["owner_id"], "Владелец", False)
                    await record_game_result(clicker_id, clicker_name, True)
                await callback.message.edit_text(
                    f"✊✌️✋ <b>Результат:</b>\nВладелец: {RPS_ITEMS[p1]}\nСобеседник: {RPS_ITEMS[p2]}\nИтог: <b>{res}</b>",
                    parse_mode="HTML"
                )
                del games_state[chat_id]
            await callback.answer()

        # Крестики-нолики (против бота или 2 игрока)
        elif state["game"] == "ttt":
            idx = int(data.split("_")[1])
            board = state["board"]
            if board[idx] != " ":
                await callback.answer("Клетка уже занята!")
                return

            if state.get("mode") == "bot":
                board[idx] = "❌"
                winner = check_ttt_winner(board)
                if not winner:
                    bot_idx = bot_choose_ttt_move(board)
                    if bot_idx is not None:
                        board[bot_idx] = "⭕"
                    winner = check_ttt_winner(board)

                if winner == "draw":
                    await callback.message.edit_text("❌⭕ Крестики-нолики — <b>Ничья!</b>", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")
                    del games_state[chat_id]
                elif winner == "❌":
                    await record_game_result(clicker_id, clicker_name, True)
                    await callback.message.edit_text("❌⭕ Крестики-нолики — <b>Ты победил! 🏆</b>", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")
                    del games_state[chat_id]
                elif winner == "⭕":
                    await record_game_result(clicker_id, clicker_name, False)
                    await callback.message.edit_text("❌⭕ Крестики-нолики — <b>Победил бот! 🤖</b>", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")
                    del games_state[chat_id]
                else:
                    await callback.message.edit_text("❌⭕ Крестики-нолики — твой ход (❌):", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")
            else:
                board[idx] = state["turn_symbol"]
                winner = check_ttt_winner(board)
                if winner == "draw":
                    await callback.message.edit_text("❌⭕ Крестики-нолики — <b>Ничья!</b>", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")
                    del games_state[chat_id]
                elif winner:
                    own_won = winner == "❌"
                    await record_game_result(state["owner_id"], "Владелец", own_won)
                    if state.get("opponent_id"):
                        await record_game_result(state["opponent_id"], "Игрок 2", not own_won)
                    win_name = "Владелец (❌)" if own_won else "Игрок 2 (⭕)"
                    await callback.message.edit_text(f"❌⭕ Крестики-нолики — <b>Победил {win_name}!</b>", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")
                    del games_state[chat_id]
                else:
                    if state["turn_role"] == "owner":
                        state["turn_role"], state["turn_symbol"], nxt = "opponent", "⭕", "Игрок 2 (⭕)"
                    else:
                        state["turn_role"], state["turn_symbol"], nxt = "owner", "❌", "Владелец (❌)"
                    await callback.message.edit_text(f"❌⭕ Крестики-нолики!\nХод: <b>{nxt}</b>", reply_markup=build_ttt_keyboard(board), parse_mode="HTML")
            await callback.answer()

        # Морской бой (3x3 или 5x5)
        elif state["game"] == "bs":
            size = state.get("size", 5)
            idx = int(data.split("_")[1])
            if idx in state["hits"] or idx in state["misses"]:
                await callback.answer("Сюда уже стреляли!")
                return
            shooter = state["turn_role"]
            state["shots"] -= 1
            if idx in state["ships"]:
                state["hits"].add(idx)
                state["scores"][shooter] += 1
                msg = "💥 Попадание!"
            else:
                state["misses"].add(idx)
                msg = "💦 Мимо!"

            left = len(state["ships"] - state["hits"])
            so, sp = state["scores"]["owner"], state["scores"]["opponent"]
            if left == 0 or state["shots"] <= 0:
                if state.get("solo"):
                    won = left == 0
                    await record_game_result(clicker_id, clicker_name, won)
                    res = "Ты победил! 🏆" if won else "Выстрелы закончились! 💀"
                else:
                    res = "Победил владелец!" if so > sp else ("Победил собеседник!" if sp > so else "Ничья!")
                    await record_game_result(state["owner_id"], "Владелец", so > sp)
                    if state.get("opponent_id"):
                        await record_game_result(state["opponent_id"], "Собеседник", sp > so)

                await callback.message.edit_text(
                    f"🏁 <b>Игра окончена! {res}</b>\nСчёт: {so} : {sp}",
                    reply_markup=build_battleship_keyboard(state["hits"] | state["ships"], state["misses"], size),
                    parse_mode="HTML"
                )
                del games_state[chat_id]
            else:
                if state.get("solo"):
                    nxt_line = "Стреляй дальше:"
                else:
                    state["turn_role"] = "opponent" if shooter == "owner" else "owner"
                    nxt = "собеседника" if state["turn_role"] == "opponent" else "владельца"
                    nxt_line = f"Ход <b>{nxt}</b>:"

                await callback.message.edit_text(
                    f"🚢 Морской бой ({size}×{size})! {msg}\nКораблей осталось: {left} | Выстрелов: {state['shots']}\n{nxt_line}",
                    reply_markup=build_battleship_keyboard(state["hits"], state["misses"], size),
                    parse_mode="HTML"
                )
            await callback.answer()
    except Exception as e:
        logging.error(f"Ошибка в обработчике игры {callback.data}: {e}")
        games_state.pop(callback.message.chat.id, None)
        await callback.answer("⚠️ Произошла ошибка в игре, состояние сброшено.", show_alert=True)


# --- Слежка за изменёнными сообщениями ---
@router.edited_business_message()
async def handle_edited_business_message(message: Message, bot_instance: Bot):
    if not message.business_connection_id:
        return
    conn_id = message.business_connection_id
    owner_id = await get_owner_id(bot_instance, conn_id)
    if not owner_id:
        return

    cfg = await get_user_settings(owner_id)
    row = await db_fetchone(
        "SELECT text, user_name, chat_title FROM cached_messages WHERE conn_id = ? AND message_id = ?",
        (conn_id, message.message_id)
    )
    old_text = row[0] if row else "(не было в кэше)"
    new_text = message.text or message.caption or "(медиа/без текста)"
    who = row[1] if row else (message.from_user.full_name if message.from_user else "Неизвестно")
    chat_title = row[2] if row else (message.chat.full_name or message.chat.title or str(message.chat.id))

    if cfg["notify_edited"] and old_text != new_text:
        try:
            await bot_instance.send_message(
                chat_id=owner_id,
                text=(
                    f"✏️ <b>Сообщение изменено</b>\n"
                    f"💬 Чат: {chat_title}\n"
                    f"👤 Кто: {who}\n"
                    f"📝 Было: <code>{old_text[:400]}</code>\n"
                    f"🆕 Стало: <code>{new_text[:400]}</code>"
                ),
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Ошибка отправки лога редактирования: {e}")

    await db_execute(
        "INSERT INTO cached_messages (conn_id, chat_id, message_id, text, user_id, user_name, chat_title, timestamp) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(conn_id, message_id) DO UPDATE SET text = excluded.text, timestamp = excluded.timestamp",
        (
            conn_id, message.chat.id, message.message_id, new_text,
            message.from_user.id if message.from_user else None,
            who, chat_title, time.time()
        )
    )


# --- Слежка за удалёнными сообщениями ---
@router.deleted_business_messages()
async def handle_deleted_business_messages(event: BusinessMessagesDeleted, bot_instance: Bot):
    if not event.business_connection_id:
        return
    conn_id = event.business_connection_id
    owner_id = await get_owner_id(bot_instance, conn_id)
    if not owner_id:
        return

    cfg = await get_user_settings(owner_id)
    chat_title = event.chat.full_name or event.chat.title or str(event.chat.id) if getattr(event, "chat", None) else "Чат"

    for msg_id in event.message_ids:
        row = await db_fetchone(
            "SELECT text, user_name, chat_title FROM cached_messages WHERE conn_id = ? AND message_id = ?",
            (conn_id, msg_id)
        )
        await db_execute("DELETE FROM cached_messages WHERE conn_id = ? AND message_id = ?", (conn_id, msg_id))
        await db_execute("DELETE FROM scheduled_deletes WHERE conn_id = ? AND message_id = ?", (conn_id, msg_id))

        if not cfg["notify_deleted"]:
            continue

        if row:
            text_info = (row[0] or "")[:400]
            who = row[1] or "Неизвестно"
            c_title = row[2] or chat_title
        else:
            text_info = "(сообщение было отправлено до запуска/перезапуска бота)"
            who = "Неизвестно"
            c_title = chat_title

        try:
            await bot_instance.send_message(
                chat_id=owner_id,
                text=(
                    f"🗑 <b>Сообщение удалено</b>\n"
                    f"💬 Чат: {c_title}\n"
                    f"👤 Кто: {who}\n"
                    f"📝 Текст: <code>{text_info}</code>"
                ),
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Ошибка отправки лога удаления: {e}")


# --- Запуск ---
async def main():
    logging.info("Бот запущен...")
    asyncio.create_task(autodelete_worker(bot))
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
