from pathlib import Path
import json
import os
import re
import ast
import operator
import asyncio
import logging
import random
import time
import sqlite3
import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    BusinessConnection, BusinessMessagesDeleted,
    LabeledPrice, PreCheckoutQuery
)

# Внешние модули категорий (основные и ИИ пока не вызываем — они встроены в этот файл)
from Minigams import games_router, handle_game_text

try:
    from clean_notes import clean_router, handle_clean_text
except ImportError:
    clean_router = None
    handle_clean_text = None

try:
    from fun_effects import fun_router, handle_fun_text
except ImportError:
    fun_router = None
    handle_fun_text = None

try:
    import llmf
except ImportError:
    llmf = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не задан!")

AI_API_KEY = (os.getenv("AI_API_KEY") or "").strip().strip('"').strip("'")
GROQ_API_KEY = (os.getenv("GROQ_API_KEY") or "").strip().strip('"').strip("'")


def _sanitize_base_url(raw: str) -> str:
    s = (raw or "").strip().strip('"').strip("'")
    m = re.search(r"\((https?://[^)]+)\)", s)
    if m:
        s = m.group(1)
    else:
        m2 = re.search(r"(https?://[^\s\]]+)", s)
        if m2:
            s = m2.group(1)
    return s.rstrip("/")


AI_BASE_URL = _sanitize_base_url(os.getenv("AI_BASE_URL") or "https://api.deepseek.com")
if AI_BASE_URL and not AI_BASE_URL.endswith("/v1") and "deepseek.com" in AI_BASE_URL.lower():
    AI_BASE_URL = f"{AI_BASE_URL}/v1"

AI_MODEL = (os.getenv("AI_MODEL") or "deepseek-chat").strip().strip('"').strip("'")

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
_env_groq_model = (os.getenv("GROQ_MODEL") or "").strip().strip('"').strip("'")
GROQ_MODELS = [
    m for m in [
        _env_groq_model,
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
    ] if m
]

_vol_path = (os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or "").strip().strip('"').strip("'")
if _vol_path:
    DATA_DIR = Path(_vol_path)
elif Path("/app/data").exists():
    DATA_DIR = Path("/app/data")
else:
    DATA_DIR = Path(".")
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    DATA_DIR = Path(".")

_default_db = str(DATA_DIR / "secretary_bot.db") if str(DATA_DIR) != "." else "secretary_bot.db"
DB_PATH = os.getenv("DB_PATH", _default_db)

SUB_PRICE_STARS = 20
WELCOME_AI_BONUS = 10
VIP_BUY_AI_BONUS = 10
VIP_DAILY_AI_LIMIT = 5
BASE_DAILY_AI_LIMIT = 0

PRIMARY_ADMIN_ID = 7326365411
ADMIN_IDS = {PRIMARY_ADMIN_ID} | {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()
}

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(games_router)
if clean_router is not None:
    dp.include_router(clean_router)
if fun_router is not None:
    dp.include_router(fun_router)
dp.include_router(router)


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
            ai_persona TEXT DEFAULT 'default',
            custom_prompt TEXT DEFAULT '',
            trial_started_at REAL DEFAULT 0,
            sub_until REAL DEFAULT 0,
            ai_quota INTEGER DEFAULT 0,
            ai_daily_used INTEGER DEFAULT 0,
            ai_daily_date TEXT DEFAULT '',
            is_connected INTEGER DEFAULT 0,
            last_conn_id TEXT DEFAULT '',
            ai_status TEXT DEFAULT 'afk'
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
        CREATE TABLE IF NOT EXISTS afk_status (
            owner_id INTEGER PRIMARY KEY,
            is_afk INTEGER DEFAULT 0,
            reason TEXT DEFAULT '',
            since_ts REAL DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS runtime_state (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL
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


async def save_runtime_kv(key: str, obj):
    await db_execute(
        "INSERT INTO runtime_state (key, value_json) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
        (key, json.dumps(obj, ensure_ascii=False))
    )


async def load_runtime_kv(key: str, default):
    row = await db_fetchone("SELECT value_json FROM runtime_state WHERE key = ?", (key,))
    if not row or not row[0]:
        return default
    try:
        return json.loads(row[0])
    except Exception:
        return default


COMMAND_CATEGORIES = {
    "main": {
        "title": "⚙️ Основные и ИИ",
        "desc": "Автоответчик в ЛС, AFK-режим, выбор/рандом и поиск по переписке.",
        "commands": {
            "ai": {
                "btn": "🤖 Вопрос помощнику",
                "syntax": ".ai [вопрос]",
                "desc": "Отвечает на любой вопрос прямо в чате без лишней воды.",
                "example": ".ai сколько цифр в числе пи?"
            },
            "autoreply": {
                "btn": "💬 Автоответчик",
                "syntax": ".autoreply on / off",
                "desc": "Включает или выключает помощника, который общается с собеседниками.",
                "example": ".autoreply on"
            },
            "status_ai": {
                "btn": "📡 Статус для автоответчика",
                "syntax": ".status afk / online",
                "desc": "Переключает статус автоответчика: в AFK отвечает, в Онлайн — молчит.",
                "example": ".status afk"
            },
            "prompt": {
                "btn": "📝 Характер и промпт ИИ",
                "syntax": ".prompt [текст] / .prompt reset",
                "desc": "Задаёт собственный характер или инструкцию для автоответчика.",
                "example": ".prompt Общайся легко и с юмором"
            },
            "afk": {
                "btn": "💤 Режим AFK (Отошёл)",
                "syntax": ".afk [причина]  |  .unafk",
                "desc": "Включает статус «Отошёл» и предупреждает собеседников.",
                "example": ".afk ушёл спать"
            },
            "rand_pick": {
                "btn": "🎲 Случайное число и выбор",
                "syntax": ".roll [макс]  |  .choose a, b, c",
                "desc": "Случайное число или выбор из списка через запятую.",
                "example": ".choose пицца, роллы"
            },
            "find": {
                "btn": "🔎 Поиск по сообщениям",
                "syntax": ".find [слово]",
                "desc": "Ищет сообщения по ключевому слову среди сохранённых в чате.",
                "example": ".find пароль"
            },
            "stats": {
                "btn": "📊 Статистика чата",
                "syntax": ".stats",
                "desc": "Показывает статистику кэша, AFK и автоответчика.",
                "example": ".stats"
            },
        }
    },
    "clean": {
        "title": "🗑 Очистка и заметки",
        "desc": "Модуль clean_notes.py (таймер автоудаления, мут, заметки).",
        "commands": {}
    },
    "fun": {
        "title": "✨ Утилиты и эффекты",
        "desc": "Модуль fun_effects.py (цитаты, перевод, калькулятор, анимации, тролль).",
        "commands": {}
    },
    "games": {
        "title": "🎮 Мини-игры",
        "desc": "Модуль Minigams.py (интерактивные игры на двоих).",
        "commands": {}
    },
}

PERSONAS = {
    "default": {
        "title": "🤖 Помощник создателя",
        "prompt": "Ты живой, дружелюбный помощник в личной переписке. Отвечай коротко (1–3 предложения) на русском, без ** и *."
    },
    "anime": {
        "title": "🌸 Аниме",
        "prompt": "Ты милый и дружелюбный помощник с лёгкими эмодзи 🌸✨. Отвечай коротко на русском, без ** и *."
    },
    "strict": {
        "title": "⚖️ Деловой",
        "prompt": "Ты вежливый деловой помощник. Отвечай кратко и по делу на русском, без ** и *."
    },
    "musk": {
        "title": "🚀 Энергичный",
        "prompt": "Ты харизматичный техно-помощник с лёгким юмором. Отвечай коротко на русском, без ** и *."
    },
    "romantic": {
        "title": "💖 Романтик",
        "prompt": "Ты нежный и тёплый собеседник. Отвечай коротко на русском, без ** и *."
    },
}
PERSONA_ORDER = ["default", "anime", "strict", "musk", "romantic"]

business_owners: dict[str, int] = {}
ai_history: dict[int, list[dict]] = {}
last_owner_seen: dict[int, float] = {}
last_ai_reply_ts: dict[tuple[int, int], float] = {}
afk_notified_chats: dict[tuple[int, int], bool] = {}
bot_deleted_messages: dict[tuple[str, int], float] = {}


def escape_html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _today_str() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def clean_ai_text(raw: str) -> str:
    cleaned = re.sub(r"```[\s\S]*?```", "", raw)
    cleaned = re.sub(r"\*{1,3}([^*\n]+?)\*{1,3}", r"\1", cleaned)
    return cleaned.replace("**", "").strip()


async def restore_persisted_state():
    global business_owners
    raw_owners = await load_runtime_kv("business_owners", {})
    if isinstance(raw_owners, dict):
        business_owners.update({str(k): int(v) for k, v in raw_owners.items()})


async def get_user_settings(owner_id: int) -> dict:
    row = await db_fetchone(
        "SELECT notify_deleted, notify_edited, ai_autoreply, ai_idle_sec, ai_persona, custom_prompt, "
        "trial_started_at, sub_until, ai_quota, ai_daily_used, ai_daily_date, is_connected, last_conn_id, ai_status "
        "FROM user_settings WHERE owner_id = ?",
        (owner_id,)
    )
    now_ts = time.time()
    today = _today_str()
    if not row:
        await db_execute(
            "INSERT OR IGNORE INTO user_settings "
            "(owner_id, trial_started_at, sub_until, ai_quota, ai_daily_used, ai_daily_date, is_connected, last_conn_id, ai_status) "
            "VALUES (?, ?, 0, ?, 0, ?, 0, '', 'afk')",
            (owner_id, now_ts, WELCOME_AI_BONUS, today)
        )
        return {
            "notify_deleted": True, "notify_edited": True, "ai_autoreply": False,
            "ai_idle_sec": 60, "ai_persona": "default", "custom_prompt": "",
            "trial_started_at": now_ts, "sub_until": 0.0, "ai_quota": WELCOME_AI_BONUS,
            "ai_daily_used": 0, "ai_daily_date": today, "is_connected": False,
            "last_conn_id": "", "ai_status": "afk",
        }
    return {
        "notify_deleted": bool(row[0]), "notify_edited": bool(row[1]), "ai_autoreply": bool(row[2]),
        "ai_idle_sec": int(row[3]), "ai_persona": row[4] if row[4] in PERSONAS else "default",
        "custom_prompt": row[5] or "", "trial_started_at": float(row[6] or now_ts),
        "sub_until": float(row[7] or 0.0), "ai_quota": int(row[8] or 0),
        "ai_daily_used": int(row[9] or 0), "ai_daily_date": row[10] or today,
        "is_connected": bool(row[11]), "last_conn_id": row[12] or "",
        "ai_status": row[13] if row[13] in ("afk", "online") else "afk",
    }


async def update_user_setting(owner_id: int, field: str, value):
    await get_user_settings(owner_id)
    allowed = {
        "notify_deleted", "notify_edited", "ai_autoreply", "ai_idle_sec",
        "ai_persona", "custom_prompt", "sub_until", "ai_quota",
        "ai_daily_used", "ai_daily_date", "is_connected", "last_conn_id", "ai_status"
    }
    if field in allowed:
        await db_execute(f"UPDATE user_settings SET {field} = ? WHERE owner_id = ?", (value, owner_id))


def evaluate_subscription_from_cfg(owner_id: int, cfg: dict) -> dict:
    if owner_id in ADMIN_IDS:
        return {"active": True, "mode": "admin", "remaining": 999 * 86400}
    now = time.time()
    if cfg["sub_until"] > now:
        return {"active": True, "mode": "paid", "remaining": cfg["sub_until"] - now}
    return {"active": True, "mode": "free", "remaining": 0.0}


async def consume_ai_quota(owner_id: int) -> bool:
    cfg = await get_user_settings(owner_id)
    st = evaluate_subscription_from_cfg(owner_id, cfg)
    daily_limit = VIP_DAILY_AI_LIMIT if st["mode"] == "paid" else BASE_DAILY_AI_LIMIT
    if cfg["ai_daily_used"] < daily_limit:
        await update_user_setting(owner_id, "ai_daily_used", cfg["ai_daily_used"] + 1)
        return True
    if cfg["ai_quota"] > 0:
        await update_user_setting(owner_id, "ai_quota", cfg["ai_quota"] - 1)
        return True
    return False


async def grant_ai_quota(owner_id: int, amount: int) -> int:
    cfg = await get_user_settings(owner_id)
    new_q = max(0, cfg["ai_quota"] + amount)
    await update_user_setting(owner_id, "ai_quota", new_q)
    return new_q


async def grant_subscription_days(owner_id: int, days: int = 30) -> float:
    cfg = await get_user_settings(owner_id)
    base = max(time.time(), cfg["sub_until"])
    new_until = base + days * 86400
    await update_user_setting(owner_id, "sub_until", new_until)
    return new_until


async def get_afk_status(owner_id: int) -> dict:
    row = await db_fetchone("SELECT is_afk, reason, since_ts FROM afk_status WHERE owner_id = ?", (owner_id,))
    if not row:
        return {"is_afk": False, "reason": "", "since_ts": 0.0}
    return {"is_afk": bool(row[0]), "reason": row[1] or "", "since_ts": float(row[2] or 0.0)}


async def set_afk_status(owner_id: int, is_afk: bool, reason: str = "", since_ts: float = 0.0):
    await db_execute(
        "INSERT INTO afk_status (owner_id, is_afk, reason, since_ts) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(owner_id) DO UPDATE SET is_afk = excluded.is_afk, reason = excluded.reason, since_ts = excluded.since_ts",
        (owner_id, 1 if is_afk else 0, reason, since_ts)
    )


async def get_owner_id(bot_instance: Bot, conn_id: str) -> int | None:
    if conn_id in business_owners:
        return business_owners[conn_id]
    try:
        conn = await bot_instance.get_business_connection(conn_id)
        business_owners[conn_id] = conn.user.id
        await save_runtime_kv("business_owners", business_owners)
        return conn.user.id
    except Exception as e:
        logging.error(f"Ошибка получения business_connection {conn_id}: {e}")
        return None


async def send_business_reply(message: Message, text: str, parse_mode: str | None = None) -> Message:
    return await message.answer(text, parse_mode=parse_mode) if parse_mode else await message.answer(text)


async def ask_ai_direct(question: str) -> str | None:
    messages = [
        {"role": "system", "content": PERSONAS["default"]["prompt"]},
        {"role": "user", "content": question}
    ]
    timeout = aiohttp.ClientTimeout(total=35, connect=10, sock_read=25)
    if AI_API_KEY and AI_BASE_URL and AI_MODEL:
        url = f"{AI_BASE_URL.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"}
        payload = {"model": AI_MODEL, "messages": messages, "max_tokens": 120, "temperature": 0.4}
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=payload, headers=headers) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        choices = data.get("choices") or []
                        if choices:
                            txt = ((choices[0].get("message") or {}).get("content") or "").strip()
                            if txt:
                                return clean_ai_text(txt)
        except Exception as e:
            logging.warning(f"AI API error: {e}")

    if GROQ_API_KEY:
        url = f"{GROQ_BASE_URL}/chat/completions"
        headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for model_name in GROQ_MODELS:
                try:
                    async with session.post(
                        url,
                        json={"model": model_name, "messages": messages, "max_tokens": 120, "temperature": 0.5},
                        headers=headers,
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            choices = data.get("choices") or []
                            if choices:
                                txt = ((choices[0].get("message") or {}).get("content") or "").strip()
                                if txt:
                                    return clean_ai_text(txt)
                except Exception:
                    continue

    if llmf is not None and hasattr(llmf, "chat"):
        try:
            res = await asyncio.to_thread(llmf.chat, messages)
            if isinstance(res, str) and res.strip():
                return clean_ai_text(res)
        except Exception:
            pass
    return None


async def ask_ai_reply(owner_id: int, chat_id: int, sender_tag: str, user_text: str) -> str | None:
    cfg = await get_user_settings(owner_id)
    prompt = cfg["custom_prompt"].strip() or PERSONAS[cfg["ai_persona"]]["prompt"]
    hist = ai_history.setdefault(chat_id, [])
    hist.append({"role": "user", "content": f"{sender_tag}: {user_text}"})
    if len(hist) > 10:
        hist[:] = hist[-10:]
    ans = await ask_ai_direct(f"{prompt}\n\nДиалог:\n" + "\n".join(f"{m['role']}: {m['content']}" for m in hist))
    if ans:
        hist.append({"role": "assistant", "content": ans})
    return ans


def build_main_menu_keyboard(owner_id: int | None = None, is_connected: bool = False) -> InlineKeyboardMarkup:
    rows = [[
        InlineKeyboardButton(text="📋 Команды", callback_data="cmd_cats"),
        InlineKeyboardButton(text="⚙️ Настройки", callback_data="open_settings"),
        InlineKeyboardButton(text="⭐️ Донат", callback_data="open_tariffs"),
    ]]
    if not is_connected:
        rows.append([InlineKeyboardButton(text="⚙️ Настройки Telegram", url="tg://settings")])
    if owner_id == PRIMARY_ADMIN_ID:
        rows.append([InlineKeyboardButton(text="🛡 Админ-панель", callback_data="admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_categories_keyboard() -> InlineKeyboardMarkup:
    keys = list(COMMAND_CATEGORIES.keys())
    rows = [[InlineKeyboardButton(text=COMMAND_CATEGORIES[k]["title"], callback_data=f"cat_{k}") for k in keys[i:i + 2]] for i in range(0, len(keys), 2)]
    rows.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def build_settings_keyboard(owner_id: int) -> InlineKeyboardMarkup:
    cfg = await get_user_settings(owner_id)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🗑 Удаление: {'ВКЛ' if cfg['notify_deleted'] else 'ВЫКЛ'}", callback_data="cfg_toggle_deleted")],
        [InlineKeyboardButton(text=f"✏️ Изменение: {'ВКЛ' if cfg['notify_edited'] else 'ВЫКЛ'}", callback_data="cfg_toggle_edited")],
        [InlineKeyboardButton(text=f"🤖 Автоответчик: {'ВКЛ' if cfg['ai_autoreply'] else 'ВЫКЛ'}", callback_data="cfg_toggle_ai")],
        [InlineKeyboardButton(text=f"🎭 Характер: {PERSONAS[cfg['ai_persona']]['title']}", callback_data="cfg_cycle_persona")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")],
    ])


@router.message(Command("start", "settings", "commands", "tariffs", "pay", "connect"))
async def cmd_start(message: Message):
    owner_id = message.from_user.id
    cfg = await get_user_settings(owner_id)
    is_conn = cfg["is_connected"] or (owner_id in business_owners.values())
    await message.answer(
        "👋 <b>SpookyHelperbot</b>\nВыбери раздел:",
        reply_markup=build_main_menu_keyboard(owner_id, is_connected=is_conn),
        parse_mode="HTML"
    )


@router.callback_query(F.data == "buy_sub_stars")
async def handle_buy_sub_stars(callback: CallbackQuery):
    await callback.answer()
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title="ВИП-подписка (30 дней)",
        description="Расширенные лимиты и бонусы ИИ.",
        payload=f"sub_30d_{callback.from_user.id}",
        currency="XTR",
        prices=[LabeledPrice(label="ВИП на 30 дней", amount=SUB_PRICE_STARS)],
    )


@router.pre_checkout_query()
async def handle_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    await pre_checkout_query.answer(ok=True)


@router.message(F.successful_payment)
async def handle_successful_payment(message: Message):
    owner_id = message.from_user.id
    await grant_subscription_days(owner_id, 30)
    await grant_ai_quota(owner_id, VIP_BUY_AI_BONUS)
    await message.answer("🎉 ВИП активирован на 30 дней!")


@router.callback_query(F.data.in_({"open_main_menu", "open_settings", "cmd_cats", "open_tariffs", "cfg_toggle_deleted", "cfg_toggle_edited", "cfg_toggle_ai", "cfg_cycle_persona"}) | F.data.startswith("cat_") | F.data.startswith("cmdinfo_"))
async def handle_menu_cb(callback: CallbackQuery):
    owner_id = callback.from_user.id
    data = callback.data
    if data == "open_main_menu":
        cfg = await get_user_settings(owner_id)
        is_conn = cfg["is_connected"] or (owner_id in business_owners.values())
        await callback.message.edit_text("👋 <b>Главное меню</b>", reply_markup=build_main_menu_keyboard(owner_id, is_conn), parse_mode="HTML")
    elif data == "cmd_cats":
        await callback.message.edit_text("📋 <b>Категории команд</b>", reply_markup=build_categories_keyboard(), parse_mode="HTML")
    elif data.startswith("cat_"):
        ck = data.split("_", 1)[1]
        cat = COMMAND_CATEGORIES.get(ck)
        if cat:
            rows = [[InlineKeyboardButton(text=info["btn"], callback_data=f"cmdinfo_{ck}_{k}")] for k, info in cat["commands"].items()]
            rows.append([InlineKeyboardButton(text="⬅️ К категориям", callback_data="cmd_cats")])
            await callback.message.edit_text(f"<b>{cat['title']}</b>\n<i>{cat['desc']}</i>", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
    elif data.startswith("cmdinfo_"):
        _, ck, cmdk = data.split("_", 2)
        info = COMMAND_CATEGORIES[ck]["commands"][cmdk]
        await callback.message.edit_text(f"<code>{escape_html(info['syntax'])}</code>\n{escape_html(info['desc'])}", reply_markup=build_categories_keyboard(), parse_mode="HTML")
    elif data == "open_settings":
        await callback.message.edit_text("⚙️ <b>Настройки</b>", reply_markup=await build_settings_keyboard(owner_id), parse_mode="HTML")
    elif data == "open_tariffs":
        cfg = await get_user_settings(owner_id)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"⭐️ Купить ВИП на 30 дней — {SUB_PRICE_STARS} ⭐️", callback_data="buy_sub_stars")],
            [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")],
        ])
        await callback.message.edit_text(f"⭐️ <b>Донат</b>\nЗапросов ИИ: <b>{cfg['ai_quota']}</b>", reply_markup=kb, parse_mode="HTML")
    elif data == "cfg_toggle_deleted":
        cfg = await get_user_settings(owner_id)
        await update_user_setting(owner_id, "notify_deleted", 0 if cfg["notify_deleted"] else 1)
        await callback.message.edit_text("⚙️ <b>Настройки</b>", reply_markup=await build_settings_keyboard(owner_id), parse_mode="HTML")
    elif data == "cfg_toggle_edited":
        cfg = await get_user_settings(owner_id)
        await update_user_setting(owner_id, "notify_edited", 0 if cfg["notify_edited"] else 1)
        await callback.message.edit_text("⚙️ <b>Настройки</b>", reply_markup=await build_settings_keyboard(owner_id), parse_mode="HTML")
    elif data == "cfg_toggle_ai":
        cfg = await get_user_settings(owner_id)
        await update_user_setting(owner_id, "ai_autoreply", 0 if cfg["ai_autoreply"] else 1)
        await callback.message.edit_text("⚙️ <b>Настройки</b>", reply_markup=await build_settings_keyboard(owner_id), parse_mode="HTML")
    elif data == "cfg_cycle_persona":
        cfg = await get_user_settings(owner_id)
        nxt = PERSONA_ORDER[(PERSONA_ORDER.index(cfg["ai_persona"]) + 1) % len(PERSONA_ORDER)]
        await update_user_setting(owner_id, "ai_persona", nxt)
        await callback.message.edit_text("⚙️ <b>Настройки</b>", reply_markup=await build_settings_keyboard(owner_id), parse_mode="HTML")
    await callback.answer()


@router.business_connection()
async def handle_business_connection(conn: BusinessConnection):
    owner_id = conn.user.id
    conn_id = conn.id
    if conn.is_enabled:
        business_owners[conn_id] = owner_id
        await save_runtime_kv("business_owners", business_owners)
        await update_user_setting(owner_id, "is_connected", 1)
        await update_user_setting(owner_id, "last_conn_id", conn_id)
        try:
            await bot.send_message(owner_id, "✅ Бизнес-аккаунт подключён!")
        except Exception:
            pass
    else:
        business_owners.pop(conn_id, None)
        await save_runtime_kv("business_owners", business_owners)
        await update_user_setting(owner_id, "is_connected", 0)


@router.business_message()
async def handle_business_message(message: Message):
    conn_id = message.business_connection_id
    if not conn_id:
        return
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return

    sender = message.from_user
    is_owner = bool(sender and sender.id == owner_id)
    chat_id = message.chat.id
    text = (message.text or message.caption or "").strip()

    if text:
        await db_execute(
            "INSERT OR REPLACE INTO cached_messages (conn_id, chat_id, message_id, text, user_id, user_name, chat_title, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                conn_id, chat_id, message.message_id, text,
                sender.id if sender else 0,
                sender.full_name if sender else "Unknown",
                message.chat.title or message.chat.full_name or "Чат",
                time.time()
            )
        )

    if is_owner:
        last_owner_seen[chat_id] = time.time()
        afk_st = await get_afk_status(owner_id)
        if afk_st["is_afk"] and not text.startswith(".afk"):
            await set_afk_status(owner_id, False)
            afk_notified_chats.clear()

        # Вызов внешних модулей категорий (игры, очистка/заметки, утилиты/эффекты)
        if await handle_game_text(message, owner_id):
            return
        if handle_clean_text is not None and await handle_clean_text(message, owner_id):
            return
        if handle_fun_text is not None and await handle_fun_text(message, owner_id):
            return

        # Основные и ИИ — встроены напрямую, без внешних вызовов
        low = text.lower()
        if low.startswith(".ai "):
            q = text[4:].strip()
            if not await consume_ai_quota(owner_id):
                await send_business_reply(message, "⚠️ Лимит запросов ИИ исчерпан.")
                return
            ans = await ask_ai_direct(q)
            await send_business_reply(message, ans or "Не удалось получить ответ.")
            return

        if low.startswith(".autoreply "):
            arg = low.split(maxsplit=1)[1].strip()
            val = 1 if arg in ("on", "1", "да") else 0
            await update_user_setting(owner_id, "ai_autoreply", val)
            await send_business_reply(message, f"💬 Автоответчик: {'ВКЛ' if val else 'ВЫКЛ'}")
            return

        if low.startswith(".status "):
            arg = low.split(maxsplit=1)[1].strip()
            if arg in ("afk", "online"):
                await update_user_setting(owner_id, "ai_status", arg)
                await send_business_reply(message, f"📡 Статус: {arg}")
            return

        if low.startswith(".prompt"):
            arg = text[7:].strip()
            if arg in ("", "reset"):
                await update_user_setting(owner_id, "custom_prompt", "")
                await send_business_reply(message, "📝 Промпт сброшен.")
            else:
                await update_user_setting(owner_id, "custom_prompt", arg)
                await send_business_reply(message, "📝 Промпт сохранён.")
            return

        if low.startswith(".afk"):
            reason = text[4:].strip()
            await set_afk_status(owner_id, True, reason, time.time())
            await send_business_reply(message, f"💤 AFK включён{': ' + reason if reason else ''}.")
            return

        if low == ".unafk":
            await set_afk_status(owner_id, False)
            afk_notified_chats.clear()
            await send_business_reply(message, "✅ AFK выключен.")
            return

        if low.startswith(".roll"):
            arg = text[5:].strip()
            mx = int(arg) if arg.isdigit() and int(arg) > 0 else 100
            await send_business_reply(message, f"🎲 Выпало: <b>{random.randint(1, mx)}</b>", parse_mode="HTML")
            return

        if low.startswith(".choose "):
            opts = [o.strip() for o in text[8:].split(",") if o.strip()]
            if opts:
                await send_business_reply(message, f"🎯 Выбор: <b>{escape_html(random.choice(opts))}</b>", parse_mode="HTML")
            return

        if low.startswith(".find "):
            q = text[6:].strip().lower()
            rows = await db_fetchall("SELECT user_name, text FROM cached_messages WHERE chat_id = ? AND LOWER(text) LIKE ? LIMIT 10", (chat_id, f"%{q}%"))
            if not rows:
                await send_business_reply(message, "Ничего не найдено.")
            else:
                lines = [f"• <b>{escape_html(u or 'Anon')}</b>: {escape_html((t or '')[:120])}" for u, t in rows]
                await send_business_reply(message, "\n".join(lines), parse_mode="HTML")
            return

        if low == ".stats":
            row = await db_fetchone("SELECT COUNT(*) FROM cached_messages WHERE chat_id = ?", (chat_id,))
            cnt = row[0] if row else 0
            cfg = await get_user_settings(owner_id)
            await send_business_reply(message, f"📊 Кэш: {cnt} | Автоответчик: {cfg['ai_autoreply']} | Статус: {cfg['ai_status']}")
            return
        return

    afk_st = await get_afk_status(owner_id)
    if afk_st["is_afk"]:
        key = (owner_id, chat_id)
        if not afk_notified_chats.get(key):
            afk_notified_chats[key] = True
            reason_part = f" ({afk_st['reason']})" if afk_st["reason"] else ""
            await send_business_reply(message, f"💤 Владелец сейчас отошёл{reason_part}.")

    cfg = await get_user_settings(owner_id)
    if cfg["ai_autoreply"] and cfg["ai_status"] == "afk" and text:
        last_seen = last_owner_seen.get(chat_id, 0.0)
        if time.time() - last_seen >= cfg["ai_idle_sec"]:
            now_t = time.time()
            if now_t - last_ai_reply_ts.get((owner_id, chat_id), 0.0) >= 8.0:
                reply = await ask_ai_reply(owner_id, chat_id, sender.full_name if sender else "Собеседник", text)
                if reply:
                    last_ai_reply_ts[(owner_id, chat_id)] = time.time()
                    await send_business_reply(message, reply)


@router.edited_business_message()
async def handle_edited_business_message(message: Message):
    conn_id = message.business_connection_id
    if not conn_id:
        return
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return
    cfg = await get_user_settings(owner_id)
    if not cfg["notify_edited"] or (message.from_user and message.from_user.id == owner_id):
        return
    row = await db_fetchone("SELECT text FROM cached_messages WHERE conn_id = ? AND message_id = ?", (conn_id, message.message_id))
    old_text = row[0] if row else "(неизвестно)"
    new_text = message.text or message.caption or "(медиа)"
    await db_execute("UPDATE cached_messages SET text = ? WHERE conn_id = ? AND message_id = ?", (new_text, conn_id, message.message_id))
    try:
        await bot.send_message(
            owner_id,
            f"✏️ <b>Изменено сообщение</b> от {escape_html(message.from_user.full_name if message.from_user else 'Собеседник')}\n"
            f"Было: {escape_html(old_text[:500])}\nСтало: {escape_html(new_text[:500])}",
            parse_mode="HTML"
        )
    except Exception:
        pass


@router.deleted_business_messages()
async def handle_deleted_business_messages(event: BusinessMessagesDeleted):
    conn_id = event.business_connection_id
    if not conn_id:
        return
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return
    cfg = await get_user_settings(owner_id)
    if not cfg["notify_deleted"]:
        return
    for mid in event.message_ids:
        if (conn_id, int(mid)) in bot_deleted_messages:
            continue
        row = await db_fetchone("SELECT user_name, text FROM cached_messages WHERE conn_id = ? AND message_id = ?", (conn_id, mid))
        if not row:
            continue
        uname, txt = row
        try:
            await bot.send_message(
                owner_id,
                f"🗑 <b>Удалено сообщение</b> от {escape_html(uname or 'Собеседник')}:\n{escape_html((txt or '')[:800])}",
                parse_mode="HTML"
            )
        except Exception:
            pass


async def main():
    await restore_persisted_state()
    logging.info("Бот запущен...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
