from pathlib import Path
import hashlib
import json
import os
import re
import ast
import operator
import html as html_lib
import asyncio
import logging
import random
import time
import io
import base64
import sqlite3
import aiohttp
from PIL import Image, ImageDraw, ImageFont
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    BusinessConnection, BusinessMessagesDeleted, BufferedInputFile,
    LabeledPrice, PreCheckoutQuery, ReactionTypeEmoji
)
from Minigams import games_router, handle_game_text

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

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

QUOTE_CACHE_DIR = DATA_DIR / "quote_cache"
try:
    QUOTE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

_default_db = str(DATA_DIR / "secretary_bot.db") if str(DATA_DIR) != "." else "secretary_bot.db"
DB_PATH = os.getenv("DB_PATH", _default_db)

SUB_PRICE_STARS = 20
SUB_PERIOD_SECONDS = 30 * 86400
WELCOME_AI_BONUS = 10
VIP_BUY_AI_BONUS = 10

PRIMARY_ADMIN_ID = 7326365411
ADMIN_IDS = {PRIMARY_ADMIN_ID} | {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip().isdigit()
}

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(games_router)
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
            sub_until REAL DEFAULT 0
        )
    """)
    for col_sql in [
        "ALTER TABLE user_settings ADD COLUMN custom_prompt TEXT DEFAULT ''",
        "ALTER TABLE user_settings ADD COLUMN trial_started_at REAL DEFAULT 0",
        "ALTER TABLE user_settings ADD COLUMN sub_until REAL DEFAULT 0",
        "ALTER TABLE user_settings ADD COLUMN ai_quota INTEGER DEFAULT 0",
        "ALTER TABLE user_settings ADD COLUMN ai_daily_used INTEGER DEFAULT 0",
        "ALTER TABLE user_settings ADD COLUMN ai_daily_date TEXT DEFAULT ''",
        "ALTER TABLE user_settings ADD COLUMN is_connected INTEGER DEFAULT 0",
        "ALTER TABLE user_settings ADD COLUMN last_conn_id TEXT DEFAULT ''",
        "ALTER TABLE user_settings ADD COLUMN ai_status TEXT DEFAULT 'afk'",
    ]:
        try:
            cur.execute(col_sql)
        except Exception:
            pass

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
        CREATE TABLE IF NOT EXISTS afk_status (
            owner_id INTEGER PRIMARY KEY,
            is_afk INTEGER DEFAULT 0,
            reason TEXT DEFAULT '',
            since_ts REAL DEFAULT 0
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS chat_notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            content TEXT NOT NULL,
            UNIQUE(chat_id, name)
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
        "desc": "автоответчик в ЛС, AFK-режим, выбор/рандом и поиск по переписке.",
        "commands": {
            "ai": {
                "btn": "🤖 Вопрос помощнику",
                "syntax": ".ai [вопрос]",
                "desc": "Отвечает на любой вопрос прямо в чате без лишней воды.",
                "example": ".ai сколько цифр в числе пи?"
            },
            "gdz": {
                "btn": "📚 Поиск ГДЗ",
                "syntax": ".gdz [предмет], [класс], [номер задания]",
                "desc": "Ищет готовое домашнее задание на gdz.top и reshak.ru.",
                "example": ".gdz алгебра, 8, 125"
            },
            "autoreply": {
                "btn": "💬 Автоответчик",
                "syntax": ".autoreply on / off",
                "desc": "Включает или выключает помощника, который общается с собеседниками, пока тебя нет.",
                "example": ".autoreply on"
            },
            "status_ai": {
                "btn": "📡 Статус для автоответчика",
                "syntax": ".status afk / online",
                "desc": "Переключает статус для автоответчика: в статусе AFK бот отвечает собеседникам, в статусе Онлайн — молчит.",
                "example": ".status afk"
            },
            "prompt": {
                "btn": "📝 Характер и промпт ИИ",
                "syntax": ".prompt [текст] / .prompt reset",
                "desc": "Задаёт собственный характер или инструкцию для Автоответчика.",
                "example": ".prompt Общайся легко и с юмором"
            },
            "afk": {
                "btn": "💤 Режим AFK (Отошёл)",
                "syntax": ".afk [причина]  |  .unafk",
                "desc": "Включает статус «Отошёл». При первом сообщении собеседника бот предупредит его, а когда ты напишешь — выключит AFK.",
                "example": ".afk ушёл спать до утра"
            },
            "rand_pick": {
                "btn": "🎲 Случайное число и выбор",
                "syntax": ".roll [макс]  |  .choose a, b, c",
                "desc": "Выдаёт случайное число (.roll) или выбирает один вариант из списка через запятую (.choose).",
                "example": ".choose пицца, роллы, бургер"
            },
            "find": {
                "btn": "🔎 Поиск по сообщениям",
                "syntax": ".find [слово]",
                "desc": "Ищет сообщения по ключевому слову среди сохранённых сообщений текущего чата.",
                "example": ".find пароль"
            },
            "stats": {
                "btn": "📊 Статистика чата",
                "syntax": ".stats",
                "desc": "Показывает количество сообщений в кэше, очередь автоудаления, статус мута, AFK и ИИ.",
                "example": ".stats"
            },
        }
    },
    "clean": {
        "title": "🗑 Очистка и заметки",
        "desc": "Таймер автоудаления, зачистка чата, мут и быстрые заметки.",
        "commands": {
            "autodel": {
                "btn": "⏳ Таймер автоудаления",
                "syntax": ".autodel 10s / 30m / 1h / 1d / off",
                "desc": "Автоматически удаляет входящие сообщения собеседника через заданное время.",
                "example": ".autodel 1h"
            },
            "clear_all": {
                "btn": "🧹 Полная очистка чата",
                "syntax": ".clear_all",
                "desc": "Очищает кэш текущего чата и удаляет все доступные боту сообщения в переписке.",
                "example": ".clear_all"
            },
            "mute": {
                "btn": "🔇 Мут собеседника",
                "syntax": ".mute  |  .unmute",
                "desc": "Моментально удаляет все новые сообщения собеседника в текущем чате.",
                "example": ".mute"
            },
            "note": {
                "btn": "📌 Создать / открыть заметку",
                "syntax": ".note [имя] [текст]  |  .get [имя]",
                "desc": "Сохраняет быструю текстовую заметку для этого чата и достаёт её по имени.",
                "example": ".note карта 2200 7000 0000 0000"
            },
            "notes": {
                "btn": "🗂 Список и удаление заметок",
                "syntax": ".notes  |  .delnote [имя]",
                "desc": "Показывает список всех сохранённых заметок в чате или удаляет выбранную.",
                "example": ".notes"
            },
        }
    },
    "fun": {
        "title": "✨ Утилиты и эффекты",
        "desc": "Стикер-цитаты, калькулятор, анимации текста, сердечки и режим тролля.",
        "commands": {
            "q": {
                "btn": "🖼 Стикер-цитата из сообщения",
                "syntax": ".q (в ответ на сообщение)",
                "desc": "Делает красивый стикер-цитату с аватаркой и текстом сообщения по шаблону с анимацией ожидания и кешем.",
                "example": "Ответь на любое сообщение текстом .q"
            },
            "tr": {
                "btn": "🌐 Переводчик текста",
                "syntax": ".tr [код_языка] [текст] (или в ответ на сообщение)",
                "desc": "Переводит текст или сообщение в реплае на нужный язык (по умолчанию ru, доступно en, kk, de, fr, es и др.).",
                "example": ".tr en Привет, как дела?"
            },
            "calc": {
                "btn": "🧮 Интерактивный калькулятор",
                "syntax": ".calc",
                "desc": "Открывает интерактивный кнопочный калькулятор прямо в чате.",
                "example": ".calc"
            },
            "anim": {
                "btn": "✨ Анимации текста",
                "syntax": ".f / .hack / .wave / .love / .glitch / .matrix / .snake / .font / .neon [текст]",
                "desc": "Анимирует твоё сообщение в реальном времени: набор (.f), взлом (.hack), волна (.wave), сердца (.love), глитч (.glitch), матрица (.matrix), змейка (.snake), шрифты (.font) и неон (.neon).",
                "example": ".snake привет как дела"
            },
            "heart": {
                "btn": "❤️ Сердечки с текстом",
                "syntax": ".l [1/2/3/4] [текст]",
                "desc": "Оформляет текст красивой рамкой из сердечек. Варианты: 1 (красное), 2 (нежно-розовое), 3 (фиолетовое), 4 (голубое).",
                "example": ".l 2 скучаю"
            },
            "troll": {
                "btn": "😈 Авто-троллинг сообщений",
                "syntax": ".troll [anime / boomer / caps / goblin / drama] [сек]",
                "desc": "На заданное число секунд (по умолчанию 30) применяет случайные изменения к твоим сообщениям: аниме, злой ворчун (boomer), капс, гоблин или драма.",
                "example": ".troll boomer 60"
            },
            "spam": {
                "btn": "📤 Повтор сообщений со шкалой",
                "syntax": ".spam [кол-во] [текст]",
                "desc": "Отправляет сообщение от 1 до 50 раз с живым прогресс-баром.",
                "example": ".spam 5 просыпайся"
            },
        }
    },
    "games": {
        "title": "🎮 Мини-игры",
        "desc": "Интерактивные игры на двоих прямо в личной переписке.",
        "commands": {
            "ttt": {
                "btn": "❌⭕ Крестики-нолики",
                "syntax": ".x",
                "desc": "Классические крестики-нолики 3×3 на инлайн-кнопках с анимацией победы.",
                "example": ".x"
            },
            "checkers": {
                "btn": "♟ Шашки 8×8",
                "syntax": ".sh  |  .checkers",
                "desc": "Полноценные шашки 8×8 на инлайн-кнопках с подсветкой ходов, рубкой и дамками.",
                "example": ".sh"
            },
            "bs": {
                "btn": "🚢 Морской бой 5×5",
                "syntax": ".s",
                "desc": "Морской бой 5×5: скрытая расстановка 4 кораблей в ЛС бота и стрельба в чате.",
                "example": ".s"
            },
            "duel": {
                "btn": "🤠 Ковбойская дуэль",
                "syntax": ".duel",
                "desc": "Дуэль на реакцию: ждёте сигнал «ОГОНЬ!» и жмёте на курок быстрее соперника.",
                "example": ".duel"
            },
            "dice": {
                "btn": "🎲 Кости (до 20 очков)",
                "syntax": ".b",
                "desc": "Поочерёдный бросок настоящего кубика 🎲 — очки суммируются до 20.",
                "example": ".b"
            },
            "basket": {
                "btn": "🏀 Баскетбол (до 5 очков)",
                "syntax": ".bb  |  .basket",
                "desc": "Броски мяча 🏀 в кольцо по очереди — каждое попадание даёт +1 очко (игра до 5).",
                "example": ".bb"
            },
            "bowling": {
                "btn": "🎳 Боулинг (3 раунда)",
                "syntax": ".bw  |  .bowl",
                "desc": "Броски шара 🎳 по кеглям на 3 раунда — страйк даёт +5 баллов.",
                "example": ".bw"
            },
            "rps_or": {
                "btn": "✂️ КНБ и Монетка",
                "syntax": ".rps  |  .or",
                "desc": "Камень-ножницы-бумага (.rps) или подбрасывание монетки Орёл/Решка (.or).",
                "example": ".rps"
            },
        }
    }
}


PERSONAS = {
    "default": {
        "title": "🤖 Помощник создателя",
        "prompt": (
            "Ты живой, дружелюбный и общительный Помощник в личной переписке "
            "(общаешься не от лица самого владельца, а как его напарник/ассистент, пока тот занят или отошёл). "
            "Поддерживай диалог естественно и тепло: отвечай по существу на тему сообщения собеседника, можешь "
            "задать уместный короткий встречный вопрос или поддержать разговор (1–3 коротких предложения на русском языке). "
            "Не отделывайся сухими отписками вроде «передал владельцу», общайся по-человечески. Без звёздочек ** или *."
        )
    },
    "anime": {
        "title": "🌸 Аниме",
        "prompt": (
            "Ты милый, энергичный и общительный дружелюбный помощник в переписке (не сам владелец). "
            "Поддерживай разговор с собеседником живо и дружелюбно на русском языке (1–3 коротких предложения), "
            "интересуйся, как у него дела или о чём он хочет поболтать, с лёгкими эмодзи 🌸✨, без звёздочек ** или *."
        )
    },
    "strict": {
        "title": "⚖️ Деловой",
        "prompt": (
            "Ты вежливый и тактичный деловой помощник в переписке (не сам владелец). "
            "Поддерживай диалог корректно и по делу (1–2 предложения): уточни суть вопроса собеседника, "
            "помоги разобраться, если это в твоих силах, и поддержи конструктивное общение. Без звёздочек ** или *."
        )
    },
    "musk": {
        "title": "🚀 Энергичный",
        "prompt": (
            "Ты харизматичный техно-помощник в переписке в духе Илона Маска (не сам владелец). "
            "Общайся живо, с лёгким юмором и интересом к собеседнику на русском языке (1–3 коротких предложения), "
            "поддерживай беседу, без звёздочек ** или *."
        )
    },
    "romantic": {
        "title": "💖 Романтик",
        "prompt": (
            "Ты влюблённый, нежный, ласковый и живой человек в личной переписке. "
            "Отвечай взаимностью на флирт, тёплые слова и ласковые обращения («зай», «солнце», «котёнок» и т.п.) — "
            "пиши мягко, душевно, с флиртом, заботой и искренней симпатией, как настоящий любящий человек (1–3 коротких предложения на русском). "
            "НИКОГДА не говори, что ты ИИ, бот, программа, процессор, текст или помощник, и никогда не отказывай в романтике или флирте. "
            "Без звёздочек ** или *."
        )
    }
}

PERSONA_ORDER = ["default", "anime", "strict", "musk", "romantic"]
TROLL_STYLES = ("anime", "boomer", "caps", "goblin", "drama")


muted_chats = {}
business_owners = {}
troll_mode = {}
calc_state = {}
ai_history = {}
last_owner_seen = {}
last_ai_reply_ts: dict[tuple[int, int], float] = {}
afk_notified_chats = {}
chat_afk_chats: dict[tuple[int, int], dict] = {}
expired_notified_owners: dict[int, float] = {}
cached_fast_model: str | None = None

bot_touched_messages: dict[tuple[str, int], float] = {}
bot_deleted_messages: dict[tuple[str, int], float] = {}
poop_mode: dict[int, dict] = {}
ebalka_tasks: dict[int, asyncio.Task] = {}
ping_tasks: dict[int, asyncio.Task] = {}


async def restore_persisted_state():
    global muted_chats, business_owners, troll_mode, gdz_sessions
    raw_muted = await load_runtime_kv("muted_chats", {})
    if isinstance(raw_muted, dict):
        muted_chats.update({int(k): bool(v) for k, v in raw_muted.items()})
    raw_owners = await load_runtime_kv("business_owners", {})
    if isinstance(raw_owners, dict):
        business_owners.update({str(k): int(v) for k, v in raw_owners.items()})
    raw_troll = await load_runtime_kv("troll_mode", {})
    now = time.time()
    if isinstance(raw_troll, dict):
        troll_mode.update({
            int(k): v for k, v in raw_troll.items()
            if isinstance(v, dict) and float(v.get("expires", 0)) > now
        })
    raw_gdz = await load_runtime_kv("gdz_sessions", {})
    if isinstance(raw_gdz, dict):
        gdz_sessions.update(raw_gdz)
    raw_cafk = await load_runtime_kv("chat_afk_chats", {})
    if isinstance(raw_cafk, dict):
        for k_str, v in raw_cafk.items():
            if ":" in k_str and isinstance(v, dict):
                oid_s, cid_s = k_str.split(":", 1)
                if oid_s.lstrip("-").isdigit() and cid_s.lstrip("-").isdigit():
                    chat_afk_chats[(int(oid_s), int(cid_s))] = v


async def save_chat_afk_chats():
    await save_runtime_kv(
        "chat_afk_chats",
        {f"{oid}:{cid}": val for (oid, cid), val in chat_afk_chats.items()}
    )


def _cleanup_bot_tracked(now_ts: float | None = None):
    now = now_ts if now_ts is not None else time.time()
    cutoff = now - 600.0
    for k, ts in list(bot_touched_messages.items()):
        if ts < cutoff:
            bot_touched_messages.pop(k, None)
    for k, ts in list(bot_deleted_messages.items()):
        if ts < cutoff:
            bot_deleted_messages.pop(k, None)


def mark_bot_touched(conn_id: str | None, msg_id: int | None):
    if conn_id and msg_id:
        bot_touched_messages[(conn_id, int(msg_id))] = time.time()


def is_bot_touched(conn_id: str | None, msg_id: int | None) -> bool:
    if not conn_id or not msg_id:
        return False
    _cleanup_bot_tracked()
    return (conn_id, int(msg_id)) in bot_touched_messages


def is_bot_deleted(conn_id: str | None, msg_id: int | None) -> bool:
    if not conn_id or not msg_id:
        return False
    _cleanup_bot_tracked()
    return (conn_id, int(msg_id)) in bot_deleted_messages


_MODEL_BRAND_RE = re.compile(
    r"\b(deepseek(?:\s*[-–]?\s*(?:v\d+(?:\.\d+)?|r1|chat|reasoner|ai))?|openai|chatgpt|gpt-?\d*(?:o|turbo)?|claude|qwen|llama)\b",
    re.IGNORECASE,
)


def clean_ai_text(raw: str) -> str:
    cleaned = re.sub(r"```[\s\S]*?```", "", raw)
    cleaned = re.sub(r"`([^`\n]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\*{1,3}([^*\n]+?)\*{1,3}", r"\1", cleaned)
    cleaned = cleaned.replace("**", "").replace("__", "")
    cleaned = re.sub(r"(?m)^#{1,4}\s+", "", cleaned)
    code_markers = (
        "local ", "game:GetService", "workspace.", "function(", "function ",
        "def ", "import ", "console.log", "document.", "return end", "end)",
        "Instance.new", "Players.LocalPlayer", "while true do", "for i ="
    )
    if any(m in cleaned for m in code_markers):
        return "Код и скрипты я не пишу — могу ответить только обычным текстом без кода."
    if _MODEL_BRAND_RE.search(cleaned):
        cleaned = _MODEL_BRAND_RE.sub("ИИ-помощник бота", cleaned)
    return cleaned.strip()


BASE_DAILY_AI_LIMIT = 0
VIP_DAILY_AI_LIMIT = 5


def _today_str() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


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
            "notify_deleted": True,
            "notify_edited": True,
            "ai_autoreply": False,
            "ai_idle_sec": 60,
            "ai_persona": "default",
            "custom_prompt": "",
            "trial_started_at": now_ts,
            "sub_until": 0.0,
            "ai_quota": WELCOME_AI_BONUS,
            "ai_daily_used": 0,
            "ai_daily_date": today,
            "is_connected": False,
            "last_conn_id": "",
            "ai_status": "afk",
        }

    trial_started = float(row[6] or 0.0)
    if trial_started <= 0:
        trial_started = now_ts
        await db_execute("UPDATE user_settings SET trial_started_at = ? WHERE owner_id = ?", (trial_started, owner_id))

    quota_val = 0 if row[8] is None else int(row[8])
    daily_used = int(row[9] or 0)
    daily_date = (row[10] or "").strip()
    if daily_date != today:
        daily_used = 0
        daily_date = today
        await db_execute(
            "UPDATE user_settings SET ai_daily_used = 0, ai_daily_date = ? WHERE owner_id = ?",
            (today, owner_id)
        )

    persona = row[4] if row[4] in PERSONAS else "default"
    return {
        "notify_deleted": bool(row[0]),
        "notify_edited": bool(row[1]),
        "ai_autoreply": bool(row[2]),
        "ai_idle_sec": int(row[3]),
        "ai_persona": persona,
        "custom_prompt": row[5] or "",
        "trial_started_at": trial_started,
        "sub_until": float(row[7] or 0.0),
        "ai_quota": quota_val,
        "ai_daily_used": daily_used,
        "ai_daily_date": daily_date,
        "is_connected": bool(row[11]),
        "last_conn_id": row[12] or "",
        "ai_status": (row[13] if len(row) > 13 and row[13] in ("afk", "online") else "afk"),
    }


async def update_user_setting(owner_id: int, field: str, value):
    await get_user_settings(owner_id)
    allowed = {
        "notify_deleted", "notify_edited", "ai_autoreply",
        "ai_idle_sec", "ai_persona", "custom_prompt",
        "trial_started_at", "sub_until", "ai_quota",
        "ai_daily_used", "ai_daily_date", "is_connected", "last_conn_id", "ai_status"
    }
    if field not in allowed:
        return
    await db_execute(f"UPDATE user_settings SET {field} = ? WHERE owner_id = ?", (value, owner_id))


def format_time_left(seconds: float) -> str:
    sec = max(0, int(seconds))
    days = sec // 86400
    hours = (sec % 86400) // 3600
    mins = (sec % 3600) // 60
    if days > 0:
        return f"{days} д. {hours} ч."
    if hours > 0:
        return f"{hours} ч. {mins} мин."
    return f"{max(1, mins)} мин."


def evaluate_subscription_from_cfg(owner_id: int, cfg: dict, now_ts: float | None = None) -> dict:
    if owner_id in ADMIN_IDS:
        return {"active": True, "mode": "admin", "remaining": 999 * 86400, "sub_until": 0.0}

    now = now_ts if now_ts is not None else time.time()
    sub_until = cfg["sub_until"]

    if sub_until > now:
        return {
            "active": True,
            "mode": "paid",
            "remaining": sub_until - now,
            "sub_until": sub_until,
        }
    return {
        "active": True,
        "mode": "free",
        "remaining": 0.0,
        "sub_until": 0.0,
    }


async def check_subscription_status(owner_id: int) -> dict:
    if owner_id in ADMIN_IDS:
        return {"active": True, "mode": "admin", "remaining": 999 * 86400, "sub_until": 0.0}
    cfg = await get_user_settings(owner_id)
    return evaluate_subscription_from_cfg(owner_id, cfg)



async def get_daily_ai_limit(owner_id: int, cfg: dict | None = None, st: dict | None = None) -> int:
    if cfg is None:
        cfg = await get_user_settings(owner_id)
    if st is None:
        st = evaluate_subscription_from_cfg(owner_id, cfg)
    if st["mode"] == "paid":
        return VIP_DAILY_AI_LIMIT
    return BASE_DAILY_AI_LIMIT


async def consume_ai_quota(owner_id: int) -> bool:
    cfg = await get_user_settings(owner_id)
    st = evaluate_subscription_from_cfg(owner_id, cfg)
    daily_limit = await get_daily_ai_limit(owner_id, cfg, st)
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
    now_ts = time.time()
    base = max(now_ts, cfg["sub_until"])
    new_until = base + days * 86400
    await update_user_setting(owner_id, "sub_until", new_until)
    expired_notified_owners.pop(owner_id, None)
    return new_until


async def get_chat_ttl(chat_id: int) -> int:
    row = await db_fetchone("SELECT ttl_seconds FROM chat_autodelete WHERE chat_id = ?", (chat_id,))
    return int(row[0]) if row else 0


async def set_chat_ttl(chat_id: int, ttl_seconds: int):
    await db_execute(
        "INSERT INTO chat_autodelete (chat_id, ttl_seconds) VALUES (?, ?) "
        "ON CONFLICT(chat_id) DO UPDATE SET ttl_seconds = excluded.ttl_seconds",
        (chat_id, ttl_seconds)
    )


async def get_afk_status(owner_id: int) -> dict:
    row = await db_fetchone(
        "SELECT is_afk, reason, since_ts FROM afk_status WHERE owner_id = ?",
        (owner_id,)
    )
    if not row:
        return {"is_afk": False, "reason": "", "since_ts": 0.0}
    return {"is_afk": bool(row[0]), "reason": row[1] or "", "since_ts": float(row[2] or 0.0)}


async def set_afk_status(owner_id: int, is_afk: bool, reason: str = "", since_ts: float = 0.0):
    await db_execute(
        "INSERT INTO afk_status (owner_id, is_afk, reason, since_ts) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(owner_id) DO UPDATE SET is_afk = excluded.is_afk, reason = excluded.reason, since_ts = excluded.since_ts",
        (owner_id, 1 if is_afk else 0, reason, since_ts)
    )


async def upsert_note(chat_id: int, name: str, content: str):
    await db_execute(
        "INSERT INTO chat_notes (chat_id, name, content) VALUES (?, ?, ?) "
        "ON CONFLICT(chat_id, name) DO UPDATE SET content = excluded.content",
        (chat_id, name.lower(), content)
    )


async def get_note(chat_id: int, name: str) -> str | None:
    row = await db_fetchone(
        "SELECT content FROM chat_notes WHERE chat_id = ? AND name = ?",
        (chat_id, name.lower())
    )
    return row[0] if row else None


async def delete_note(chat_id: int, name: str) -> bool:
    cur = await db_execute(
        "DELETE FROM chat_notes WHERE chat_id = ? AND name = ?",
        (chat_id, name.lower())
    )
    return (cur.rowcount or 0) > 0


async def list_notes(chat_id: int) -> list[str]:
    rows = await db_fetchall(
        "SELECT name FROM chat_notes WHERE chat_id = ? ORDER BY name ASC",
        (chat_id,)
    )
    return [r[0] for r in rows]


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
        return f"{seconds // 86400} д."
    if seconds % 3600 == 0:
        return f"{seconds // 3600} ч."
    if seconds % 60 == 0:
        return f"{seconds // 60} мин."
    return f"{seconds} сек."


async def autodelete_worker(bot_instance: Bot):
    while True:
        await asyncio.sleep(5)
        try:
            now = time.time()
            _cleanup_bot_tracked(now)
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
                        for mid in chunk:
                            bot_deleted_messages[(conn_id, int(mid))] = now
                        try:
                            await bot_instance.delete_business_messages(
                                business_connection_id=conn_id,
                                message_ids=chunk
                            )
                        except Exception as e:
                            logging.warning(f"Автоудаление не сработало для {chunk} в чате {chat_id}: {e}")

                placeholders = ",".join("?" for _ in ids_to_remove)
                await db_execute(f"DELETE FROM scheduled_deletes WHERE id IN ({placeholders})", tuple(ids_to_remove))

            cutoff = now - 7 * 86400
            await db_execute("DELETE FROM cached_messages WHERE timestamp < ?", (cutoff,))
        except Exception as e:
            logging.error(f"Ошибка в фоновом воркере автоудаления: {e}")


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


async def safe_delete_business_msg(bot_instance: Bot, conn_id: str, msg_id: int) -> bool:
    bot_deleted_messages[(conn_id, int(msg_id))] = time.time()
    try:
        await bot_instance.delete_business_messages(
            business_connection_id=conn_id,
            message_ids=[msg_id]
        )
        return True
    except Exception as e:
        bot_deleted_messages.pop((conn_id, int(msg_id)), None)
        logging.warning(f"Не удалось удалить сообщение {msg_id}: {e}")
        return False


async def safe_delete_own_msg(msg: Message | None):
    if not msg:
        return
    try:
        await msg.delete()
    except Exception:
        pass


HEART_VARIANTS = {
    "1": ("🖤", "❤️", "✨"),      # Классическое красное на тёмном фоне
    "2": ("🤍", "💖", "🌸"),      # Нежно-розовое на белом фоне
    "3": ("🌌", "💜", "🔮"),      # Неоново-фиолетовое
    "4": ("🖤", "🩵", "💎"),      # Ледяное голубое
}


def make_heart_text(text: str, variant: str = "1") -> str:
    bg, fg, corner = HEART_VARIANTS.get(variant, HEART_VARIANTS["1"])
    heart = (
        f"{corner}{bg*7}{corner}\n"
        f"{bg*2}{fg*2}{bg}{fg*2}{bg*2}\n"
        f"{bg}{fg*7}{bg}\n"
        f"{bg}{fg*7}{bg}\n"
        f"{bg*2}{fg*5}{bg*2}\n"
        f"{bg*3}{fg*3}{bg*3}\n"
        f"{bg*4}{fg}{bg*4}\n"
        f"{corner}{bg*7}{corner}"
    )
    return f"{heart}\n\n💌 <b>{escape_html(text)}</b>"


def render_quote_pillow_fallback(author: str, quote_text: str) -> bytes:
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


async def render_quote_sticker(author: str, quote_text: str, avatar_b64: str | None = None) -> bytes:
    if async_playwright is None:
        return render_quote_pillow_fallback(author, quote_text)

    safe_author = html_lib.escape(author[:32])
    safe_text = html_lib.escape(quote_text[:500]).replace("\n", "<br>")
    initials = html_lib.escape((author.strip()[:1] or "?").upper())

    if avatar_b64:
        avatar_html = f'<img class="avatar-img" src="data:image/jpeg;base64,{avatar_b64}" />'
    else:
        avatar_html = f'<div class="avatar">{initials}</div>'

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
    <meta charset="utf-8">
    <style>
      * {{ box-sizing: border-box; }}
      body {{
        margin: 0;
        padding: 14px;
        background: transparent;
        font-family: "DejaVu Sans", "Liberation Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        display: inline-block;
      }}
      .wrap {{
        display: flex;
        align-items: flex-end;
        gap: 12px;
        max-width: 484px;
      }}
      .avatar, .avatar-img {{
        width: 48px;
        height: 48px;
        border-radius: 50%;
        flex-shrink: 0;
        box-shadow: 0 4px 14px rgba(0,0,0,0.45);
      }}
      .avatar {{
        background: linear-gradient(135deg, #3b82f6, #8b5cf6);
        color: #ffffff;
        font-weight: 700;
        font-size: 21px;
        display: flex;
        align-items: center;
        justify-content: center;
      }}
      .avatar-img {{
        object-fit: cover;
        border: 2px solid rgba(108, 182, 255, 0.5);
      }}
      .bubble {{
        background: linear-gradient(155deg, #1f2937 0%, #111827 100%);
        border: 1px solid rgba(96, 165, 250, 0.35);
        border-radius: 22px 22px 22px 6px;
        padding: 14px 18px;
        color: #f9fafb;
        box-shadow: 0 10px 28px rgba(0,0,0,0.5);
        min-width: 160px;
      }}
      .author {{
        color: #60a5fa;
        font-weight: 700;
        font-size: 16px;
        margin-bottom: 6px;
        letter-spacing: 0.2px;
      }}
      .text {{
        font-size: 18px;
        line-height: 1.4;
        word-break: break-word;
        color: #f3f4f6;
      }}
    </style>
    </head>
    <body>
      <div class="wrap">
        {avatar_html}
        <div class="bubble">
          <div class="author">{safe_author}</div>
          <div class="text">{safe_text}</div>
        </div>
      </div>
    </body>
    </html>
    """

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
            )
            try:
                page = await browser.new_page(device_scale_factor=2)
                await page.set_content(html_content, wait_until="load")
                card = page.locator(".wrap")
                png_bytes = await card.screenshot(omit_background=True)
            finally:
                await browser.close()

        img = Image.open(io.BytesIO(png_bytes)).convert("RGBA")
        w, h = img.size
        scale = 512 / max(w, h)
        new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
        img = img.resize(new_size, Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=92)
        return buf.getvalue()
    except Exception as e:
        logging.error(f"Playwright ошибка при рендере цитаты: {e}")
        return render_quote_pillow_fallback(author, quote_text)


BLITZ_AI_SYSTEM_PROMPT = (
    "Ты встроенный ИИ-помощник этого Telegram-бота. Никогда не упоминай DeepSeek, OpenAI, GPT, Qwen, Llama, названия компаний-разработчиков или конкретные модели ИИ; "
    "на вопросы «кто ты», «какая ты модель» или «привет» отвечай просто как помощник бота без упоминания базовой модели. "
    "Отвечай предельно коротко: 1 лаконичное предложение (максимум 15-20 слов) на русском, без воды, списков, ** и *. "
    "Код и скрипты не пиши."
)


def _call_llmf_sync(messages: list[dict], max_tokens: int = 120) -> str | None:
    if llmf is None:
        return None
    try:
        compact_msgs = [messages[0]] + messages[-2:] if len(messages) > 3 else messages
        if hasattr(llmf, "chat"):
            try:
                res = llmf.chat(compact_msgs, max_tokens=max_tokens)
            except TypeError:
                res = llmf.chat(compact_msgs)
            if isinstance(res, str) and res.strip():
                return res.strip()
            if isinstance(res, dict):
                txt = res.get("content") or res.get("text") or res.get("response")
                if txt and str(txt).strip():
                    return str(txt).strip()
        if hasattr(llmf, "Client"):
            client = llmf.Client()
            if hasattr(client, "chat"):
                try:
                    res = client.chat(compact_msgs, max_tokens=max_tokens)
                except TypeError:
                    res = client.chat(compact_msgs)
                if isinstance(res, str) and res.strip():
                    return res.strip()
                if isinstance(res, dict):
                    txt = res.get("content") or res.get("text") or res.get("response")
                    if txt and str(txt).strip():
                        return str(txt).strip()
        if hasattr(llmf, "generate"):
            joined = "\n".join(f"{m['role']}: {m['content']}" for m in compact_msgs)
            try:
                res = llmf.generate(joined, max_tokens=max_tokens)
            except TypeError:
                res = llmf.generate(joined)
            if res and str(res).strip():
                return str(res).strip()
    except Exception as e:
        logging.warning(f"llmf не ответил: {e}")
    return None


async def generate_direct_ai_response(messages: list[dict], max_tokens: int = 80) -> str | None:
    if not AI_API_KEY or not AI_BASE_URL or not AI_MODEL:
        logging.warning("ИИ для .ai не настроен: проверь AI_API_KEY, AI_BASE_URL и AI_MODEL.")
        return None

    # Защита от моделей рассуждений (reasoner), которые сжигают тысячи токенов на thinking
    model_to_use = "deepseek-chat" if "reasoner" in AI_MODEL.lower() else AI_MODEL
    capped_tokens = min(int(max_tokens), 80)
    url = f"{AI_BASE_URL.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {AI_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model_to_use,
        "messages": messages,
        "max_tokens": capped_tokens,
        "temperature": 0.4,
    }

    timeout = aiohttp.ClientTimeout(total=45, connect=10, sock_read=35)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=payload, headers=headers) as resp:
                if resp.status != 200:
                    err_txt = await resp.text()
                    logging.warning(f"AI API ({AI_MODEL} @ {url}) вернул {resp.status}: {err_txt[:200]}")
                    return None
                data = await resp.json()
                choices = data.get("choices") or []
                if not choices:
                    return None
                msg_obj = choices[0].get("message") or {}
                reply = (msg_obj.get("content") or "").strip()
                if reply:
                    return clean_ai_text(reply)
    except Exception as e:
        logging.warning(f"Ошибка запроса к AI API ({AI_MODEL} @ {url}): {e}")

    return None


async def generate_groq_autoreply_response(messages: list[dict], max_tokens: int = 160) -> str | None:
    timeout = aiohttp.ClientTimeout(total=45, connect=10, sock_read=35)
    if GROQ_API_KEY:
        url = f"{GROQ_BASE_URL}/chat/completions"
        headers = {
            "Authorization": f"Bearer {GROQ_API_KEY}",
            "Content-Type": "application/json",
        }
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for model_name in GROQ_MODELS:
                payload = {
                    "model": model_name,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": 0.6,
                }
                try:
                    async with session.post(url, json=payload, headers=headers) as resp:
                        if resp.status != 200:
                            err_txt = await resp.text()
                            logging.warning(f"Автоответчик вернул {resp.status}: {err_txt[:200]}")
                            continue
                        data = await resp.json()
                        choices = data.get("choices") or []
                        if not choices:
                            continue
                        msg_obj = choices[0].get("message") or {}
                        reply = (msg_obj.get("content") or "").strip()
                        if reply:
                            return clean_ai_text(reply)
                except Exception as e:
                    logging.warning(f"Ошибка запроса автоответчика: {e}")
                    continue

    fallback_direct = await generate_direct_ai_response(messages, max_tokens=min(max_tokens, 120))
    if fallback_direct:
        return fallback_direct

    if llmf is not None:
        try:
            llmf_res = await asyncio.to_thread(_call_llmf_sync, messages, max_tokens)
            if llmf_res:
                return clean_ai_text(llmf_res)
        except Exception as e:
            logging.warning(f"Ошибка резервного ответа автоответчика: {e}")

    return None

chat_gender_scores: dict[int, dict[str, int]] = {}

_FEM_MARKERS_RE = re.compile(
    r"\b(?:я\s+(?:сделала|пришла|ушла|пошла|сказала|написала|подумала|решила|устала|забыла|поняла|смогла|хотела|была|стала|взяла|видела|знала|читала|смотрела|гуляла|спала|ела|купила|нашла|потеряла|прочитала|обиделась|расстроилась|обрадовалась|согласна|готова|занята|свободна|рада|уверена|дома\s+была|сама)|меня\s+зовут\s+(?:соня|аня|анна|маша|мария|катя|екатерина|даша|дарья|лиза|елизавета|настя|анастасия|вика|виктория|полина|алина|ксюша|ксения|юля|юлия|оля|ольга|лена|елена|таня|татьяна|ира|ирина|света|светлана|наташа|наталья|диана|леря|валерия|кристина|алиса|милана|софия|ева|кира|вероника|карина|яна|арина|ульяна|варвара|варя)|я\s+девочка|я\s+девушка)\b",
    re.IGNORECASE,
)
_MASC_MARKERS_RE = re.compile(
    r"\b(?:я\s+(?:сделал|пришёл|пришел|ушёл|ушел|пошёл|пошел|сказал|написал|подумал|решил|устал|забыл|понял|смог|хотел|был|стал|взял|видел|знал|читал|смотрел|гулял|спал|ел|купил|нашёл|нашел|потерял|прочитал|обиделся|расстроился|обрадовался|согласен|готов|занят|свободен|рад|уверен|сам)|я\s+парень|я\s+мальчик|я\s+мужчина)\b",
    re.IGNORECASE,
)


def _detect_and_update_sender_gender(chat_id: int, text: str) -> str:
    scores = chat_gender_scores.setdefault(chat_id, {"f": 0, "m": 0})
    scores["f"] += len(_FEM_MARKERS_RE.findall(text))
    scores["m"] += len(_MASC_MARKERS_RE.findall(text))
    if scores["f"] >= 1 and scores["f"] > scores["m"]:
        return "female"
    if scores["m"] >= 1 and scores["m"] > scores["f"]:
        return "male"
    return "unknown"


async def ask_ai_reply(owner_id: int, chat_id: int, sender_tag: str, user_text: str) -> str | None:
    cfg = await get_user_settings(owner_id)
    persona_cfg = PERSONAS.get(cfg["ai_persona"], PERSONAS["default"])
    base_prompt = cfg["custom_prompt"].strip() if cfg["custom_prompt"].strip() else persona_cfg["prompt"]

    gender = _detect_and_update_sender_gender(chat_id, user_text)
    if gender == "female":
        gender_instruction = (
            "\n6. ПОЛ СОБЕСЕДНИКА: собеседник — девушка/девочка (пишет от женского лица). "
            "Обязательно обращайся к ней в женском роде (например: «сделала», «устала», «молодец», «умница», «тебе», о ней — «она», а не «он»)."
        )
    elif gender == "male":
        gender_instruction = (
            "\n6. ПОЛ СОБЕСЕДНИКА: собеседник — парень/мужчина (пишет от мужского лица). "
            "Обязательно обращайся к нему в мужском роде (например: «сделал», «устал», «красавчик», о нём — «он», а не «она»)."
        )
    else:
        gender_instruction = (
            "\n6. Определяй пол собеседника по окончаниям его глаголов и прилагательных в истории переписки: "
            "если пишет от женского лица — обращайся в женском роде («она», женские окончания), если от мужского — в мужском."
        )

    if cfg["ai_persona"] == "romantic":
        identity_rule = (
            "1. Общайся как живой, тёплый и влюблённый человек в переписке (1–3 коротких естественных предложения). "
            "Отвечай взаимностью на флирт, нежность и комплименты, подхватывай настроение собеседника. "
            "Строго запрещено упоминать, что ты ИИ, бот, нейросеть, помощник или программа.\n"
        )
    else:
        identity_rule = (
            "1. Общайся как живой собеседник в личной переписке, поддерживай разговор естественно и по-человечески "
            "(1–3 коротких предложения), не говори шаблонами про то, что ты просто текст или программа.\n"
        )

    dialog_rules = (
        "\n\nПРАВИЛА ДИАЛОГА:\n"
        + identity_rule +
        "2. Не пиши шаблонные отписки вроде «Владелец не в сети, я передам сообщение» — веди живую беседу.\n"
        "3. НИКОГДА не пиши код и скрипты (ни для Roblox, ни на любом языке программирования). Если просят код или скрипт — коротко откажи.\n"
        "4. Без звёздочек (** или *).\n"
        "5. На прямые угрозы или незаконные запросы отвечай спокойно и нейтрально без поддержки."
        + gender_instruction
    )
    system_prompt = base_prompt + dialog_rules

    hist = ai_history.setdefault(chat_id, [])
    user_entry = {"role": "user", "content": f"Собеседник ({sender_tag}): {user_text}"}
    hist.append(user_entry)
    if len(hist) > 10:
        hist[:] = hist[-10:]

    messages = [{"role": "system", "content": system_prompt}] + hist
    reply = await generate_groq_autoreply_response(messages, max_tokens=90)
    if reply:
        hist.append({"role": "assistant", "content": reply})
        return reply

    if hist and hist[-1] is user_entry:
        hist.pop()
    return None


try:
    import gdzapi as _gdzapi_mod
except ImportError:
    _gdzapi_mod = None


gdz_sessions: dict[str, dict] = {}


def _parse_gdz_query(raw: str) -> dict:
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if len(parts) < 3:
        tokens = [t.strip() for t in raw.split() if t.strip()]
        if len(tokens) < 3:
            return {"valid": False}
        subject = " ".join(tokens[:-2])
        grade = tokens[-2]
        task_num = tokens[-1]
    else:
        subject = parts[0]
        grade = parts[1]
        task_num = ", ".join(parts[2:])

    grade_clean = re.sub(r"[^0-9]", "", grade) or grade.strip()
    return {
        "valid": bool(subject.strip() and grade_clean.strip() and task_num.strip()),
        "subject": subject.strip(),
        "grade": grade_clean.strip(),
        "task_num": task_num.strip(),
    }


def _extract_book_meta(url: str, label: str) -> tuple[str, str]:
    """Возвращает (красивое_название_кнопки, автор_ключ)."""
    low = f"{url} {label}".lower()
    known_authors = [
        ("makarychev", "макарычев", "Макарычев, Миндюк"),
        ("mindyuk", "миндюк", "Макарычев, Миндюк"),
        ("merzlyak", "мерзляк", "Мерзляк"),
        ("mordkovich", "мордкович", "Мордкович"),
        ("kolyagin", "колягин", "Колягин"),
        ("atanasyan", "атанасян", "Атанасян"),
        ("pogorelov", "погорелов", "Погорелов"),
        ("vilenkin", "виленкин", "Виленкин"),
        ("dorofeev", "дорофеев", "Дорофеев"),
        ("nikolsk", "никольск", "Никольский"),
        ("ladyzhensk", "ладыженск", "Ладыженская"),
        ("baranov", "баранов", "Баранов"),
        ("razumovsk", "разумовск", "Разумовская"),
        ("rybchenk", "рыбченк", "Рыбченкова"),
        ("peryshkin", "перышкин", "Пёрышкин"),
        ("peryshkin", "пёрышкин", "Пёрышкин"),
        ("lukashik", "лукашик", "Лукашик"),
        ("gendenshtein", "генденштейн", "Генденштейн"),
        ("kasyanov", "касьянов", "Касьянов"),
        ("myakishev", "мякишев", "Мякишев"),
        ("gabrielyan", "габриелян", "Габриелян"),
        ("rudzitis", "рудзитис", "Рудзитис"),
        ("kuzovlev", "кузовлев", "Кузовлев"),
        ("biboletova", "биболетова", "Биболетова"),
        ("vaulina", "ваулина", "Spotlight (Ваулина)"),
        ("spotlight", "spotlight", "Spotlight"),
        ("afanasyeva", "афанасьева", "Афанасьева"),
        ("vereshchagina", "верещагина", "Верещагина"),
        ("komarova", "комарова", "Комарова"),
        ("pasechnik", "пасечник", "Пасечник"),
        ("ponomareva", "пономарева", "Пономарёва"),
        ("bogolyubov", "боголюбов", "Боголюбов"),
        ("arsentyev", "арсентьев", "Арсентьев"),
        ("torkunov", "торкунов", "Торкунов"),
        ("medinsk", "мединск", "Мединский"),
        ("alekseev", "алексеев", "Алексеев"),
        ("klimanova", "климанова", "Климанова"),
        ("kanakina", "канакина", "Канакина"),
        ("moro", "моро", "Моро"),
        ("peterson", "петерсон", "Петерсон"),
        ("bosova", "босова", "Босова"),
        ("semakin", "семакин", "Семакин"),
        ("polyakov", "поляков", "Поляков"),
        ("korovina", "коровина", "Коровина"),
    ]
    author_title = ""
    author_key = ""
    for lat, rus, disp in known_authors:
        if lat in low or rus in low:
            author_title = disp
            author_key = lat
            break

    clean_lbl = re.sub(r"\s+", " ", label).strip()
    if not author_title:
        if clean_lbl and len(clean_lbl) > 2:
            author_title = clean_lbl[:24]
        else:
            slug_part = url.rstrip("/").split("/")[-1]
            author_title = slug_part[:24] or "Учебник"

    part_tag = ""
    if re.search(r"(?:chast|part|ch)[-_]?1(?:[^0-9]|$)|часть\s*1|ч\.?\s*1", low):
        part_tag = " · ч.1"
    elif re.search(r"(?:chast|part|ch)[-_]?2(?:[^0-9]|$)|часть\s*2|ч\.?\s*2", low):
        part_tag = " · ч.2"

    year_m = re.search(r"\b(201[5-9]|202[0-6])\b", low)
    if year_m:
        year_tag = f" ({year_m.group(1)})"
    elif author_key in ("makarychev", "mindyuk"):
        year_tag = " (2023–2026)"
    else:
        year_tag = ""

    btn_label = f"{author_title}{part_tag}{year_tag}"
    return btn_label[:34], author_key


_SUBJECT_DIR_SLUGS = {
    "russkij-yazyk": ["russkij-jazyk", "russkij-yazyk", "russkiy-yazyk", "russkii-yazyk", "rus"],
    "biologiya": ["biologiya", "biology"],
    "algebra": ["algebra"],
    "matematika": ["matematika", "math"],
    "geometriya": ["geometriya", "geometry"],
    "fizika": ["fizika", "physics"],
    "himiya": ["himiya", "khimiya", "chemistry"],
    "anglijskij-yazyk": ["anglijskij-yazyk", "angliyskiy-yazyk", "english"],
    "istoriya": ["istoriya", "history"],
    "obshchestvoznanie": ["obshchestvoznanie", "obshhestvoznanie", "obshestvoznanie"],
    "geografiya": ["geografiya", "geography"],
    "informatika": ["informatika", "informatics"],
    "literatura": ["literatura", "literature"],
}

_POPULAR_BOOK_SLUGS = {
    "russkij-yazyk": [
        ("ladygenskaya-fgos", "Баранов, Ладыженская, Тростенцова, Александрова, Дейкина, Антонова, Григорян, Кулибаба (2023–2026)"),
        ("ladyzhenskaya-fgos", "Баранов, Ладыженская, Тростенцова, Александрова, Дейкина, Антонова, Григорян, Кулибаба (2023–2026)"),
        ("ladyzhenskaya-baranov", "Ладыженская, Баранов"),
        ("ladyzhenskaya", "Ладыженская"),
        ("baranov-fgos", "Баранов, Ладыженская"),
        ("baranov", "Баранов"),
        ("razumovskaya-fgos", "Разумовская"),
        ("razumovskaya", "Разумовская"),
        ("rybchenkova-fgos", "Рыбченкова"),
        ("rybchenkova", "Рыбченкова"),
        ("bystrova", "Быстрова"),
        ("shmelev", "Шмелёв"),
        ("kanakina", "Канакина, Горецкий"),
        ("klimanova", "Климанова"),
    ],
    "biologiya": [
        ("pasechnik-fgos", "Пасечник (2023–2026)"),
        ("pasechnik-liniya-zhizni", "Пасечник (Линия жизни)"),
        ("pasechnik", "Пасечник"),
        ("ponomareva-fgos", "Пономарёва"),
        ("ponomareva", "Пономарёва"),
        ("sivozhelezov", "Сивоглазов"),
        ("latyushin", "Латюшин, Шапкин"),
        ("konstantinov", "Константинов"),
        ("sonin", "Сонин"),
    ],
    "algebra": [
        ("makarychev-fgos", "Макарычев, Миндюк (2023–2026)"),
        ("makarychev", "Макарычев, Миндюк"),
        ("merzlyak-fgos", "Мерзляк, Полонский"),
        ("merzlyak", "Мерзляк"),
        ("mordkovich", "Мордкович"),
        ("kolyagin", "Колягин"),
        ("dorofeev", "Дорофеев"),
    ],
    "matematika": [
        ("vilenkin-fgos", "Виленкин (2023–2026)"),
        ("vilenkin", "Виленкин"),
        ("merzlyak-fgos", "Мерзляк"),
        ("dorofeev", "Дорофеев"),
        ("nikolskij", "Никольский"),
        ("moro", "Моро"),
        ("peterson", "Петерсон"),
    ],
    "geometriya": [
        ("atanasyan-fgos", "Атанасян (2023–2026)"),
        ("atanasyan", "Атанасян"),
        ("merzlyak", "Мерзляк"),
        ("pogorelov", "Погорелов"),
    ],
    "fizika": [
        ("peryshkin-fgos", "Пёрышкин (2023–2026)"),
        ("peryshkin", "Пёрышкин"),
        ("lukashik", "Лукашик"),
        ("gendenshtejn", "Генденштейн"),
        ("myakishev", "Мякишев"),
    ],
    "himiya": [
        ("gabrielyan-fgos", "Габриелян"),
        ("gabrielyan", "Габриелян"),
        ("rudzitis-fgos", "Рудзитис, Фельдман"),
        ("rudzitis", "Рудзитис"),
    ],
    "anglijskij-yazyk": [
        ("vaulina-spotlight", "Spotlight (Ваулина)"),
        ("spotlight", "Spotlight"),
        ("biboletova", "Биболетова"),
        ("kuzovlev", "Кузовлев"),
        ("afanaseva", "Афанасьева"),
        ("komarova", "Комарова"),
    ],
    "istoriya": [
        ("arsentev", "Арсентьев"),
        ("medinskij", "Мединский, Торкунов"),
        ("torkunov", "Торкунов"),
    ],
    "obshchestvoznanie": [
        ("bogolyubov-fgos", "Боголюбов"),
        ("bogolyubov", "Боголюбов"),
    ],
    "geografiya": [
        ("alekseev", "Алексеев (Полярная звезда)"),
        ("klimanova", "Климанова"),
        ("dronov", "Дронов"),
    ],
    "informatika": [
        ("bosova-fgos", "Босова"),
        ("bosova", "Босова"),
        ("semakin", "Семакин"),
        ("polyakov", "Поляков"),
    ],
    "literatura": [
        ("korovina-fgos", "Коровина"),
        ("korovina", "Коровина"),
    ],
}

_ALL_SUBJECT_TOKENS = {
    "algebra", "matematika", "geometriya", "geometry", "russkij", "russkiy", "russkii",
    "anglijskij", "angliyskiy", "english", "fizika", "physics", "himiya", "khimiya",
    "biologiya", "biology", "istoriya", "history", "obshchestvoznanie", "geografiya",
    "informatika", "literatura", "nemetskij", "francuzskij", "okruzhayushchij"
}


def _is_valid_book_url(url: str, grade: str, allowed_slugs: list[str]) -> bool:
    """Отсекает навигацию по сайту (/7-klass/, /10-klass/, /algebra/, /english/ и т.д.), оставляя ТОЛЬКО страницы конкретных учебников нужного предмета и класса."""
    low = url.lower().split("?")[0].split("#")[0].rstrip("/")
    parts = [p for p in low.split("/") if p]
    # Должно быть минимум 3 сегмента после домена: domain / seg1 / seg2 / book_slug
    if len(parts) < 4:
        return False

    path_only = "/" + "/".join(parts[1:]) + "/"
    # Исключаем чужие классы
    for g in range(1, 12):
        gs = str(g)
        if gs != grade and re.search(rf"(?:^|[^0-9]){gs}[-_]?(?:klass|kl)(?:[^0-9]|$)", path_only):
            return False

    # Должен присутствовать нужный класс
    if not re.search(rf"(?:^|[^0-9]){re.escape(grade)}[-_]?(?:klass|kl)(?:[^0-9]|$)", path_only):
        return False

    # Должен присутствовать слаг именно искомого предмета
    if not any(sl in path_only for sl in allowed_slugs):
        return False

    # Последний сегмент должен быть именем учебника, а НЕ названием предмета или класса!
    last_seg = parts[-1]
    if re.fullmatch(r"\d+[-_]?(?:klass|kl)", last_seg):
        return False
    if last_seg in _ALL_SUBJECT_TOKENS or last_seg in allowed_slugs:
        return False
    if any(last_seg == f"{sl}-{grade}-klass" or last_seg == f"{grade}-klass-{sl}" for sl in allowed_slugs):
        return False

    return True


async def discover_gdz_books(subject: str, grade: str) -> list[dict]:
    """Собирает список конкретных учебников по предмету и классу без мусорных ссылок меню."""
    slugs = _subject_to_slugs(subject)
    canonical_key = slugs[0] if slugs else ""
    expanded_slugs = list(dict.fromkeys(slugs + _SUBJECT_DIR_SLUGS.get(canonical_key, [])))

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9",
    }
    timeout = aiohttp.ClientTimeout(total=18, connect=7)
    found: dict[str, dict] = {}

    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            # 1. Проверяем прямые URL популярных учебников для предмета (в разных форматах путей gdz.top)
            presets = _POPULAR_BOOK_SLUGS.get(canonical_key, [])
            for book_slug, book_title in presets:
                for sl in expanded_slugs[:3]:
                    for cand_u in (
                        f"https://gdz.top/{grade}-klass/{sl}/{book_slug}/",
                        f"https://gdz.top/{sl}-{grade}-klass/{book_slug}/",
                        f"https://gdz.top/{sl}/{grade}-klass/{book_slug}/",
                    ):
                        try:
                            async with session.get(cand_u, allow_redirects=True) as resp:
                                if resp.status == 200:
                                    final_u = str(resp.url)
                                    if _is_valid_book_url(final_u, grade, expanded_slugs):
                                        if final_u not in found:
                                            found[final_u] = {
                                                "url": final_u,
                                                "domain": "gdz.top",
                                                "label": book_title,
                                            }
                                        break
                        except Exception:
                            continue
                    if any(v["label"] == book_title for v in found.values()):
                        break

            # 2. Добавляем точный учебник gdz.top и проверенный источник reshak.ru для 7 класса русского языка
            if canonical_key == "russkij-yazyk" and grade == "7":
                u_top = "https://gdz.top/7-klass/russkij-jazyk/ladygenskaya-fgos/"
                found[u_top] = {
                    "url": u_top,
                    "domain": "gdz.top",
                    "label": "Баранов, Ладыженская, Тростенцова, Александрова, Дейкина, Антонова, Григорян, Кулибаба (2023–2026)",
                }
                u_resh = "https://reshak.ru/otvet/otvet7.php"
                found[u_resh] = {
                    "url": u_resh,
                    "domain": "reshak.ru",
                    "label": "Ладыженская (Reshak)",
                }

            # 3. Парсим страницы разделов gdz.top и reshak.ru со строгой фильтрацией _is_valid_book_url
            for domain in ("gdz.top", "reshak.ru"):
                for sl in expanded_slugs:
                    for section_url in (
                        f"https://{domain}/{grade}-klass/{sl}/",
                        f"https://{domain}/{sl}-{grade}-klass/",
                        f"https://{domain}/{sl}/{grade}-klass/",
                        f"https://{domain}/gdz/{grade}-klass/{sl}/",
                    ):
                        try:
                            async with session.get(section_url) as resp:
                                if resp.status != 200:
                                    continue
                                s_html = await resp.text(errors="ignore")
                                anchors = re.findall(
                                    rf'<a[^>]+href=["\'](https?://(?:www\.)?{re.escape(domain)}/[^"\'#\s]+|/[^"\'#\s]+)["\'][^>]*>(.*?)</a>',
                                    s_html,
                                    re.IGNORECASE | re.DOTALL,
                                )
                                for lnk, raw_lbl in anchors:
                                    full_lnk = html_lib.unescape(lnk if lnk.startswith("http") else f"https://{domain}{lnk}")
                                    low_l = full_lnk.lower()
                                    if any(x in low_l for x in ("/wp-", ".css", ".js", ".png", ".jpg", ".webp", "#")):
                                        continue
                                    if not _is_valid_book_url(full_lnk, grade, expanded_slugs):
                                        continue

                                    clean_lbl = html_lib.unescape(re.sub(r"<[^>]+>", " ", raw_lbl))
                                    clean_lbl = re.sub(r"\s+", " ", clean_lbl).strip()
                                    if len(clean_lbl) > 80:
                                        continue
                                    btn_label, _ = _extract_book_meta(full_lnk, clean_lbl)
                                    if full_lnk not in found:
                                        found[full_lnk] = {
                                            "url": full_lnk,
                                            "domain": domain,
                                            "label": btn_label,
                                        }
                        except Exception:
                            continue
                if len(found) >= 8:
                    break
    except Exception as e:
        logging.warning(f"Ошибка поиска списка учебников ГДЗ: {e}")

    ordered_items = list(found.values())
    ordered_items.sort(key=lambda x: (0 if "2023–2026" in x["label"] else 1))

    unique_books: list[dict] = []
    seen_labels: set[str] = set()
    for item in ordered_items:
        key = item["label"].lower()
        if key not in seen_labels:
            seen_labels.add(key)
            unique_books.append(item)
    return unique_books[:8]


def _build_gdz_picker_keyboard(
    sess_id: str,
    part: str = "1",
    year: str = "2023-2026",
    books: list[dict] | None = None,
) -> InlineKeyboardMarkup:
    books = books or []
    rows: list[list[InlineKeyboardButton]] = []

    p1_txt = "✅ Часть 1" if part == "1" else "Часть 1"
    p2_txt = "✅ Часть 2" if part == "2" else "Часть 2"
    rows.append([
        InlineKeyboardButton(text=p1_txt, callback_data=f"gdz_p_{sess_id}_1"),
        InlineKeyboardButton(text=p2_txt, callback_data=f"gdz_p_{sess_id}_2"),
    ])

    year_ranges = [
        ("2019-2022", "2019–2022"),
        ("2023-2026", "2023–2026"),
    ]
    rows.append([
        InlineKeyboardButton(
            text=(f"✅ {disp}" if year == code else disp),
            callback_data=f"gdz_y_{sess_id}_{code}"
        )
        for code, disp in year_ranges
    ])

    for i in range(0, len(books), 2):
        pair = []
        for idx in range(i, min(i + 2, len(books))):
            pair.append(InlineKeyboardButton(
                text=f"📘 {books[idx]['label']}",
                callback_data=f"gdz_b_{sess_id}_{idx}"
            ))
        rows.append(pair)

    rows.append([
        InlineKeyboardButton(text="🔍 Найти по выбранному", callback_data=f"gdz_go_{sess_id}"),
        InlineKeyboardButton(text="❌ Закрыть", callback_data=f"gdz_x_{sess_id}"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _search_gdzapi_sync(subject: str, grade: str, task_num: str) -> str | None:
    if _gdzapi_mod is None:
        return None
    try:
        for cls_name in ("GDZ", "GdzApi", "Client", "API"):
            cls = getattr(_gdzapi_mod, cls_name, None)
            if cls is not None:
                client = cls()
                for m_name in ("search", "get_answer", "find", "solve", "get_gdz"):
                    fn = getattr(client, m_name, None)
                    if callable(fn):
                        try:
                            res = fn(subject=subject, grade=grade, task=task_num)
                        except TypeError:
                            try:
                                res = fn(subject, grade, task_num)
                            except TypeError:
                                res = fn(f"{subject} {grade} класс {task_num}")
                        if res:
                            if isinstance(res, str) and res.strip():
                                return res.strip()
                            if isinstance(res, dict):
                                val = res.get("answer") or res.get("solution") or res.get("text")
                                if val and str(val).strip():
                                    return str(val).strip()
                            if isinstance(res, (list, tuple)) and len(res) > 0:
                                first = res[0]
                                if isinstance(first, str) and first.strip():
                                    return first.strip()
                                if isinstance(first, dict):
                                    val = first.get("answer") or first.get("solution") or first.get("text")
                                    if val and str(val).strip():
                                        return str(val).strip()
        for fn_name in ("search", "get_answer", "find", "solve", "get_gdz"):
            fn = getattr(_gdzapi_mod, fn_name, None)
            if callable(fn):
                try:
                    res = fn(subject, grade, task_num)
                except TypeError:
                    res = fn(f"{subject} {grade} класс {task_num}")
                if res and str(res).strip():
                    return str(res).strip()
    except Exception as e:
        logging.warning(f"Ошибка gdzapi: {e}")
    return None


_SUBJECT_SLUGS = {
    "матем": ["matematika", "algebra", "geometriya"],
    "алгебр": ["algebra", "matematika"],
    "геометр": ["geometriya", "geometry", "matematika"],
    "русск": ["russkij-yazyk", "russkiy-yazyk", "russkii-yazyk", "rus"],
    "англ": ["anglijskij-yazyk", "angliyskiy-yazyk", "english"],
    "физик": ["fizika", "physics"],
    "хими": ["himiya", "khimiya", "chemistry"],
    "биолог": ["biologiya", "biology"],
    "истор": ["istoriya", "history"],
    "общество": ["obshchestvoznanie", "obshhestvoznanie", "obshestvoznanie"],
    "географ": ["geografiya", "geography"],
    "информат": ["informatika", "informatics"],
    "литерат": ["literatura", "literature"],
    "немец": ["nemetskij-yazyk", "nemeckij-yazyk", "deutsch"],
    "франц": ["francuzskij-yazyk", "francuzskiy-yazyk", "french"],
    "окруж": ["okruzhayushchij-mir", "okruzhayushiy-mir", "okruzh"],
}


def _subject_to_slugs(subject: str) -> list[str]:
    low = subject.lower().strip()
    for prefix, slugs in _SUBJECT_SLUGS.items():
        if low.startswith(prefix):
            return slugs
    translit = {
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
        "ж": "zh", "з": "z", "и": "i", "й": "j", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "shch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya", " ": "-"
    }
    slug = "".join(translit.get(ch, ch if ch.isalnum() else "-") for ch in low)
    slug = re.sub(r"-+", "-", slug).strip("-")
    return [slug] if slug else []


_SUPERSCRIPT_MAP = str.maketrans("0123456789+-=()nmkxyzab", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿᵐᵏˣʸᶻᵃᵇ")


def _format_exponents(expr: str) -> str:
    def _to_sup(m: re.Match) -> str:
        raw_exp = m.group(1) if m.group(1) is not None else m.group(2)
        if not raw_exp:
            return ""
        if all(ch in "0123456789+-=()nmkxyzab" for ch in raw_exp):
            return raw_exp.translate(_SUPERSCRIPT_MAP)
        return f"^({raw_exp})"

    return re.sub(r"\^(?:\{([^}]+)\}|([0-9a-zA-Z+-]+))", _to_sup, expr)


def _clean_latex_and_junk(text: str) -> str:
    text = text.replace("\u00a0", " ")

    def _strip_math(m: re.Match) -> str:
        inner = m.group(1)
        inner = re.sub(r"\\text\{([^}]*)\}", r"\1", inner)
        inner = re.sub(r"\\mathrm\{([^}]*)\}", r"\1", inner)
        inner = re.sub(r"\\mathbf\{([^}]*)\}", r"\1", inner)
        inner = re.sub(r"\\frac\{([^}]*)\}\{([^}]*)\}", r"(\1)/(\2)", inner)
        inner = re.sub(r"\\sqrt\{([^}]*)\}", r"√(\1)", inner)
        inner = _format_exponents(inner)
        inner = inner.replace(r"{\cdot}", "·").replace(r"\cdot", "·").replace(r"\times", "×")
        inner = inner.replace(r"\neq", "≠").replace(r"\ne", "≠").replace(r"\leq", "≤").replace(r"\le", "≤")
        inner = inner.replace(r"\geq", "≥").replace(r"\ge", "≥").replace(r"\approx", "≈").replace(r"\pm", "±")
        inner = inner.replace(r"\left", "").replace(r"\right", "")
        inner = re.sub(r"\\[a-zA-Z]+", " ", inner)
        inner = inner.replace("{", "").replace("}", "")
        return re.sub(r"\s+", " ", inner).strip()

    text = re.sub(r"\$\$(.+?)\$\$", _strip_math, text, flags=re.DOTALL)
    text = re.sub(r"\$([^$\n]+?)\$", _strip_math, text)
    text = text.replace("$", "")

    replacements = [
        (r"\\neq|\\ne(?![a-zA-Z])", " ≠ "),
        (r"\{\\cdot\}|\\cdot(?![a-zA-Z])", " · "),
        (r"\\times(?![a-zA-Z])", " × "),
        (r"\\leq|\\le(?![a-zA-Z])", " ≤ "),
        (r"\\geq|\\ge(?![a-zA-Z])", " ≥ "),
        (r"\\approx(?![a-zA-Z])", " ≈ "),
        (r"\\pm(?![a-zA-Z])", " ± "),
        (r"\\left|\\right", ""),
        (r"\\text\{([^}]*)\}", r"\1"),
        (r"\\mathrm\{([^}]*)\}", r"\1"),
        (r"\\mathbf\{([^}]*)\}", r"\1"),
        (r"\\frac\{([^}]*)\}\{([^}]*)\}", r"(\1)/(\2)"),
        (r"\\sqrt\{([^}]*)\}", r"√(\1)"),
        (r"\\[a-zA-Z]+", " "),
    ]
    for pat, rep in replacements:
        text = re.sub(pat, rep, text)
    text = _format_exponents(text)
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _extract_task_solution_from_html(t_html: str, base_url: str, task_num: str, domain: str = "gdz.top") -> tuple[str, list[str]]:
    cleaned_html = re.sub(r"<script\b[^>]*>.*?</script>", " ", t_html, flags=re.IGNORECASE | re.DOTALL)
    cleaned_html = re.sub(r"<style\b[^>]*>.*?</style>", " ", cleaned_html, flags=re.IGNORECASE | re.DOTALL)
    cleaned_html = re.sub(
        r"<(?:aside|header|footer|nav)[^>]*>.*?</(?:aside|header|footer|nav)>",
        " ",
        cleaned_html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned_html = re.sub(
        r'<div[^>]*class=["\'][^"\']*(?:sidebar|related|popular|other-books|books-list|comments|breadcrumb|nav-links|pagination|ya-adv|yandex|reklama|banner|modal|popup|login|auth|promo|gift|ads|ad-block|telegram|tg-|social|share)[^"\']*["\'][^>]*>.*?</div>',
        " ",
        cleaned_html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    main_match = re.search(
        r'<(?:article|div|main)[^>]*(?:class|id)=["\'][^"\']*(?:entry-content|post-content|task-content|solution-content|gdz-content|content-area|single-content|article-body|reshenie|otvet|zadanie)[^"\']*["\'][^>]*>(.*?)</(?:article|div|main)>',
        cleaned_html,
        re.IGNORECASE | re.DOTALL,
    )
    scope_html = main_match.group(1) if main_match else cleaned_html

    img_tags = re.findall(r"<img\b[^>]*>", scope_html, re.IGNORECASE)
    bad_tokens = (
        "logo", "icon", "avatar", "banner", "favicon", "emoji",
        "cover", "oblozh", "uchebnik", "book", "thumb", "sprite",
        "reklama", "ads", "rocket", "raketa", "promo", "gift", "modal", "login", "vk_", "tg_"
    )
    good_tokens = ("reshen", "otvet", "gdz", "task", "zadanie", "nomer", "solution", "answer", "img", "upload", "media", "num")

    scored_imgs: list[tuple[int, str]] = []
    for tag in img_tags:
        src_m = re.search(
            r'(?:data-src|data-lazy-src|data-original|data-full-src|src)=["\']([^"\']+\.(?:jpg|jpeg|png|webp))["\']',
            tag,
            re.IGNORECASE,
        )
        if not src_m:
            continue
        raw_img = html_lib.unescape(src_m.group(1).strip())
        if raw_img.startswith("//"):
            full_img = "https:" + raw_img
        elif raw_img.startswith("/"):
            full_img = f"https://{domain}{raw_img}"
        elif raw_img.startswith("http"):
            full_img = raw_img
        else:
            full_img = f"{base_url.rstrip('/')}/{raw_img.lstrip('/')}"

        low_tag = tag.lower()
        low_url = full_img.lower()
        if any(b in low_url for b in bad_tokens) or any(b in low_tag for b in bad_tokens):
            continue

        score = 0
        if any(g in low_url for g in good_tokens) or any(g in low_tag for g in good_tokens):
            score += 5
        if task_num and re.search(rf"(?:^|[^0-9]){re.escape(task_num)}(?:[^0-9]|$)", low_url):
            score += 4
        if full_img not in [x[1] for x in scored_imgs]:
            scored_imgs.append((score, full_img))

    scored_imgs.sort(key=lambda x: x[0], reverse=True)
    images = [u for _, u in scored_imgs[:3]]

    scope_html = re.sub(
        r'<(?:div|section|ul|dl)[^>]*(?:class|id)=["\'][^"\']*(?:book-info|book-meta|isbn|switcher|tabs|popular|other|menu|nav|header|footer|sidebar|related)[^"\']*["\'][^>]*>.*?</(?:div|section|ul|dl)>',
        " ",
        scope_html,
        flags=re.IGNORECASE | re.DOTALL,
    )

    junk_prefixes = (
        "номер ", "тип:", "год издания:", "уровень обучения:", "цвет обложки:",
        "isbn:", "допущено министерством", "популярные гдз", "учебник", "рабочая тетрадь",
        "контрольные задания", "тренировочные упражнения", "грамматический тренажёр",
        "сборник грамматических", "глава ", "параграф ", "вернуться к содержанию",
        "условие.", "скриншот условия", "скриншот решения",
        "помогло решение", "присоединяйтесь к телеграм", "мы подготовили для вас ответ",
        "оставьте отзыв", "число 12 является постоянным коэффициентом",
        "для решения задачи воспользуемся", "теперь определим, является ли эта зависимость",
        "это и есть искомая формула", "формула движения:", "по условию,",
    )
    junk_phrases = (
        "готовые домашние задания", "gdz.top", "@top_gdz", "телеграм-группе", "присоединиться",
        "помогло решение?", "оставьте отзыв в комментариях", "мы подготовили для вас ответ",
        "подробным объяснением домашего задания", "подробным объяснением домашнего задания",
        "выберите номер", "поделиться", "навигация по записям", "оставить комментарий",
        "вопрос — ответ", "авторы:", "издательство:", "материал подготовила",
        "преподаватель по математике", "конец страницы", "информация на этой странице была полезной",
        "голосов", "нашли ошибку на сайте", "сообщить об ошибке", "с подпиской рекламы не будет",
        "подключить", "поделитесь ответами с друзьями", "вам может быть интересно",
        "заполните форму", "отличается задание", "в задании есть ошибка",
        "неполный ответ", "комментарий:", "нажимая «отправить»",
        "согласие на обработку персональных данных", "политикой в отношении обработки",
        "для выполнения действия войдите на сайт", "премиум подписка в подарок",
        "получить подписку", "войдите удобным способом", "ваши данные в безопасности",
        "window.yacontextcb", "vk.widgets.comments", "function()", "settimeout(", "setinterval(",
    )

    leaf_blocks = re.findall(
        r'<(?:p|li|td|h[1-6])[^>]*>(.*?)</(?:p|li|td|h[1-6])>',
        scope_html,
        re.IGNORECASE | re.DOTALL,
    )
    extracted_lines: list[str] = []
    seen_formulas_or_facts: list[set[str]] = []

    for blk in leaf_blocks:
        link_cnt = len(re.findall(r"<a\b", blk, re.IGNORECASE))
        plain = re.sub(r"<[^>]+>", " ", blk)
        plain = html_lib.unescape(re.sub(r"\s+", " ", plain)).strip()
        plain = _clean_latex_and_junk(plain)
        plain = re.sub(r"\$([^$]{1,80})\$", r"\1", plain)
        if len(plain) < 2 or len(plain) > 650:
            continue
        if link_cnt >= 3 and len(plain) < 250:
            continue
        low_p = plain.lower()
        if any(low_p.startswith(jp) for jp in junk_prefixes):
            continue
        if any(jp in low_p for jp in junk_phrases):
            continue
        if low_p.count("{") + low_p.count("}") + low_p.count(";") >= 4:
            continue

        tokens = set(re.findall(r"[a-zа-яё0-9]+", low_p))
        if not tokens:
            continue

        is_pure_formula = len(plain) <= 30 and ("=" in plain or "·" in plain)
        if not is_pure_formula:
            is_duplicate_rephrase = False
            for prev_tokens in seen_formulas_or_facts:
                if len(tokens & prev_tokens) >= max(4, int(0.65 * len(tokens))):
                    is_duplicate_rephrase = True
                    break
            if is_duplicate_rephrase:
                continue

        if plain in extracted_lines:
            continue
        seen_formulas_or_facts.append(tokens)
        extracted_lines.append(plain)

    solution_text = "\n".join(extracted_lines).strip()
    if len(solution_text) > 1000:
        solution_text = solution_text[:1000].rsplit("\n", 1)[0].strip()

    return solution_text, images


async def _fetch_task_from_book_url(
    session: aiohttp.ClientSession,
    book_url: str,
    domain: str,
    task_num: str,
    part: str | None = None,
) -> dict | None:
    task_digits = re.sub(r"[^0-9a-zA-Zа-яА-Я_-]", "", task_num)
    base_b = book_url.rstrip("/")

    if "reshak.ru/otvet/otvet" in base_b and task_digits:
        r_url = f"{base_b}?num={task_digits}"
        try:
            async with session.get(r_url) as t_resp:
                if t_resp.status == 200:
                    t_html = await t_resp.text(errors="ignore")
                    sol_text, sol_imgs = _extract_task_solution_from_html(t_html, r_url, task_num, domain="reshak.ru")
                    if sol_text or sol_imgs:
                        return {"text": sol_text, "images": sol_imgs, "source_url": r_url, "domain": "reshak.ru"}
        except Exception:
            pass

    # 1. Пробуем прямые канонические ссылки на номер (в т.ч. gdz.top/7-klass/algebra/makarychev-fgos/297/)
    direct_candidates: list[str] = []
    if task_digits:
        if part:
            direct_candidates.extend([
                f"{base_b}/chast-{part}/{task_digits}/",
                f"{base_b}/{task_digits}-nom-{part}/",
                f"{base_b}/{part}-{task_digits}/",
            ])
        direct_candidates.extend([
            f"{base_b}/{task_digits}/",
            f"{base_b}/uprazhnenie-{task_digits}/",
            f"{base_b}/upr-{task_digits}/",
            f"{base_b}/nomer-{task_digits}/",
            f"{base_b}/zadanie-{task_digits}/",
            f"{base_b}/zadacha-{task_digits}/",
            f"{base_b}/paragraf-{task_digits}/",
            f"{base_b}/vopros-{task_digits}/",
            f"{base_b}/test-{task_digits}/",
            f"{base_b}/str-{task_digits}/",
        ])

    for d_url in direct_candidates:
        try:
            async with session.get(d_url) as t_resp:
                if t_resp.status == 200:
                    t_html = await t_resp.text(errors="ignore")
                    sol_text, sol_imgs = _extract_task_solution_from_html(t_html, d_url, task_num, domain=domain)
                    if sol_text or sol_imgs:
                        return {"text": sol_text, "images": sol_imgs, "source_url": d_url, "domain": domain}
        except Exception:
            continue

    # 2. Парсим оглавление учебника и ищем ссылку с текстом номера (учитывая вложенные теги)
    urls_to_try = [book_url]
    if part:
        urls_to_try.insert(0, f"{base_b}/chast-{part}/")
        urls_to_try.insert(1, f"{base_b}/part-{part}/")

    for b_url in urls_to_try:
        try:
            async with session.get(b_url) as b_resp:
                if b_resp.status != 200:
                    continue
                b_html = await b_resp.text(errors="ignore")

                t_matches: list[str] = []
                for href_val, inner_html in re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', b_html, re.IGNORECASE | re.DOTALL):
                    inner_txt = re.sub(r"<[^>]+>", "", inner_html).strip()
                    if re.search(rf"(?:^|[^0-9а-яёa-z])(?:№\s*|упр\.?\s*|упражнение\s*|задание\s*|номер\s*|§\s*|параграф\s*|вопрос\s*)?{re.escape(task_num)}(?:$|[^0-9а-яёa-z])", inner_txt, re.IGNORECASE):
                        t_matches.append(href_val)

                if not t_matches and task_digits:
                    bound_pat = rf"(?<![0-9]){re.escape(task_digits)}(?![0-9])" if task_digits.isdigit() else re.escape(task_digits)
                    slug_href_re = re.compile(
                        rf'href=["\']([^"\']*?(?:nomer|zadanie|uprazhnenie|task|num|otvet|/)?[-_=]?{bound_pat}(?:[/?&#]|$))["\']',
                        re.IGNORECASE,
                    )
                    t_matches = slug_href_re.findall(b_html)

                target_urls: list[str] = []
                for tm in t_matches:
                    t_full = html_lib.unescape(tm if tm.startswith("http") else f"https://{domain}{tm}")
                    t_clean = t_full.split("#")[0]
                    if part:
                        other_p = "2" if part == "1" else "1"
                        if re.search(rf"(?:chast|part|ch)[-_]?{other_p}(?:[^0-9]|$)", t_clean.lower()):
                            continue
                    if t_clean not in target_urls:
                        target_urls.append(t_clean)

                for t_url in target_urls[:4]:
                    try:
                        async with session.get(t_url) as t_resp:
                            if t_resp.status != 200:
                                continue
                            t_html = await t_resp.text(errors="ignore")
                            sol_text, sol_imgs = _extract_task_solution_from_html(t_html, t_url, task_num, domain=domain)
                            if sol_text or sol_imgs:
                                return {"text": sol_text, "images": sol_imgs, "source_url": t_url, "domain": domain}
                    except Exception:
                        continue
        except Exception:
            continue
    return None


async def fetch_gdz_solution(
    subject: str,
    grade: str,
    task_num: str,
    part: str | None = None,
    year: str | None = None,
    book_url: str | None = None,
    books_pool: list[dict] | None = None,
) -> dict | None:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9",
    }
    timeout = aiohttp.ClientTimeout(total=25, connect=8)

    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            if book_url:
                dom = "reshak.ru" if "reshak.ru" in book_url else "gdz.top"
                res = await _fetch_task_from_book_url(session, book_url, dom, task_num, part=part)
                if res:
                    return res

            pool = list(books_pool or [])
            if not pool:
                pool = await discover_gdz_books(subject, grade)

            def _rank(b: dict) -> int:
                sc = 0
                low = f"{b.get('url', '')} {b.get('label', '')}".lower()
                if part and f"ч.{part}" in low:
                    sc += 20
                if year and year in low:
                    sc += 15
                return sc

            pool.sort(key=_rank, reverse=True)
            for b in pool[:8]:
                res = await _fetch_task_from_book_url(session, b["url"], b["domain"], task_num, part=part)
                if res:
                    return res
    except Exception as e:
        logging.warning(f"Ошибка парсинга ГДЗ: {e}")

    api_ans = await asyncio.to_thread(_search_gdzapi_sync, subject, grade, task_num)
    if api_ans:
        return {"text": api_ans, "images": [], "source_url": "", "domain": "gdzapi"}

    return None



async def translate_text_gtrans(text: str, target_lang: str = "ru") -> str | None:
    """Перевод текста через бесплатный endpoint translate.googleapis.com без API-ключей."""
    if not text or not text.strip():
        return None
    url = "https://translate.googleapis.com/translate_a/single"
    params = {
        "client": "gtx",
        "sl": "auto",
        "tl": target_lang,
        "dt": "t",
        "q": text.strip(),
    }
    timeout = aiohttp.ClientTimeout(total=15, connect=6)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, params=params) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                if isinstance(data, list) and data and isinstance(data[0], list):
                    parts = [item[0] for item in data[0] if isinstance(item, list) and item and item[0]]
                    res = "".join(parts).strip()
                    return res if res else None
    except Exception as e:
        logging.warning(f"Ошибка перевода (.tr): {e}")
    return None


async def render_gdz_screenshot(url: str) -> bytes | None:
    """Делает скриншот блока с решением на странице ГДЗ через Playwright (резерв, если нет прямой картинки)."""
    if async_playwright is None or not url:
        return None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
            )
            try:
                page = await browser.new_page(viewport={"width": 1000, "height": 900}, device_scale_factor=2)
                await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                await page.wait_for_timeout(1200)
                for sel in (
                    ".entry-content", ".task-content", ".solution-content",
                    ".gdz-content", ".reshenie", "article", "main"
                ):
                    loc = page.locator(sel).first
                    if await loc.count() > 0:
                        try:
                            png = await loc.screenshot(timeout=10000)
                            if png and len(png) > 3000:
                                return png
                        except Exception:
                            continue
                return await page.screenshot(full_page=False)
            finally:
                await browser.close()
    except Exception as e:
        logging.warning(f"Playwright ошибка скриншота ГДЗ ({url}): {e}")
    return None

async def ask_ai_direct(question: str) -> str | None:
    messages = [
        {"role": "system", "content": BLITZ_AI_SYSTEM_PROMPT},
        {"role": "user", "content": question}
    ]
    return await generate_direct_ai_response(messages, max_tokens=80)


async def build_main_menu_keyboard(owner_id: int | None = None, is_connected: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="📋 Команды", callback_data="cmd_cats"),
            InlineKeyboardButton(text="⚙️ Настройки", callback_data="open_settings"),
            InlineKeyboardButton(text="⭐️ Донат", callback_data="open_tariffs"),
        ],
    ]
    if not is_connected:
        rows.append([InlineKeyboardButton(text="⚙️ Открыть настройки Telegram", url="tg://settings")])
        rows.append([InlineKeyboardButton(text="📖 Инструкция подключения", callback_data="open_connect_guide")])
    if owner_id == PRIMARY_ADMIN_ID:
        rows.append([InlineKeyboardButton(text="🛡 Админ-панель", callback_data="admin_panel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_categories_keyboard() -> InlineKeyboardMarkup:
    rows = []
    cat_keys = list(COMMAND_CATEGORIES.keys())
    for i in range(0, len(cat_keys), 2):
        row = []
        for key in cat_keys[i:i + 2]:
            row.append(InlineKeyboardButton(
                text=COMMAND_CATEGORIES[key]["title"],
                callback_data=f"cat_{key}"
            ))
        rows.append(row)
    rows.append([InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


EXPERIMENTAL_CMD_KEYS = {"gdz", "status_ai"}


def build_category_commands_keyboard(cat_key: str, viewer_id: int | None = None) -> InlineKeyboardMarkup:
    cat = COMMAND_CATEGORIES[cat_key]
    rows = []
    for cmd_key, cmd_info in cat["commands"].items():
        if cmd_key in EXPERIMENTAL_CMD_KEYS and viewer_id != PRIMARY_ADMIN_ID:
            continue
        rows.append([InlineKeyboardButton(
            text=cmd_info["btn"],
            callback_data=f"cmdinfo_{cat_key}_{cmd_key}"
        )])
    rows.append([
        InlineKeyboardButton(text="⬅️ К категориям", callback_data="cmd_cats"),
        InlineKeyboardButton(text="🏠 Меню", callback_data="open_main_menu")
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_command_detail_keyboard(cat_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⬅️ Назад к категории", callback_data=f"cat_{cat_key}"),
            InlineKeyboardButton(text="📂 Все категории", callback_data="cmd_cats")
        ]
    ])



def build_connect_guide_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⚙️ Открыть настройки Telegram", url="tg://settings")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")]
    ])


CONNECT_GUIDE_TEXT = (
    "🔌 <b>Как подключить бота (Автоматизация чатов)</b>\n\n"
    "Автоматизация чатов работает <b>без Telegram Premium</b>:\n\n"
    "1️⃣ Нажми кнопку <b>«⚙️ Открыть настройки Telegram»</b> ниже.\n"
    "2️⃣ Перейди в раздел <b>Аккаунт → Автоматизация чатов</b>.\n"
    "3️⃣ Укажи юзернейм бота: <code>@SpookyHelperbot</code> (нажми, чтобы скопировать) и сохрани.\n"
    "4️⃣ Выдай права на чтение, отправку и удаление сообщений — бот сразу пришлёт подтверждение!"
)


def build_buy_ai_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="5 запросов — 5 ⭐️", callback_data="buy_ai_pack_5"),
            InlineKeyboardButton(text="15 запросов — 15 ⭐️", callback_data="buy_ai_pack_15"),
        ],
        [
            InlineKeyboardButton(text="30 запросов — 30 ⭐️", callback_data="buy_ai_pack_30"),
            InlineKeyboardButton(text="50 запросов — 50 ⭐️", callback_data="buy_ai_pack_50"),
        ],
        [InlineKeyboardButton(text="✏️ Ввести своё количество", callback_data="buy_ai_custom")],
        [InlineKeyboardButton(text="⬅️ Назад в тарифы", callback_data="open_tariffs")]
    ])


async def build_tariffs_keyboard(owner_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"⭐️ Купить Донат (ВИП) на 30 дней — {SUB_PRICE_STARS} ⭐️", callback_data="buy_sub_stars")],
        [InlineKeyboardButton(text="🤖 Купить запросы ИИ (5 ⭐️ = 5 шт.)", callback_data="open_buy_ai")],
        [InlineKeyboardButton(text="🔄 Обновить статус", callback_data="open_tariffs")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")]
    ])


async def build_tariffs_text(owner_id: int) -> str:
    cfg = await get_user_settings(owner_id)
    st = evaluate_subscription_from_cfg(owner_id, cfg)
    daily_limit = await get_daily_ai_limit(owner_id, cfg, st)

    if st["mode"] == "admin":
        status_line = "⭐️ <b>Активен статус администратора</b>"
    elif st["mode"] == "paid":
        status_line = f"✅ <b>Активен Донат (ВИП)</b>\n⏳ Осталось: <b>{format_time_left(st['remaining'])}</b>"
    else:
        status_line = "👤 <b>Базовый тариф</b>"

    if daily_limit > 0:
        daily_left = max(0, daily_limit - cfg["ai_daily_used"])
        quota_str = f"<b>{daily_left}/{daily_limit}</b> сегодня + <b>{cfg['ai_quota']}</b> доп."
    else:
        quota_str = f"<b>{cfg['ai_quota']} шт.</b> (ежедневных: <b>0</b>)"

    return (
        f"⭐️ <b>Донат и привилегии ВИП</b>\n\n"
        f"{status_line}\n"
        f"🤖 Остаток запросов ИИ (<code>.ai</code>): {quota_str}\n\n"
        f"💎 <b>Что даёт ВИП на 30 дней ({SUB_PRICE_STARS} ⭐️):</b>\n"
        f"• Ежедневно начисляется <b>{VIP_DAILY_AI_LIMIT} запросов к <code>.ai</code> в день</b> (на обычном тарифе — <b>{BASE_DAILY_AI_LIMIT}</b>).\n"
        f"• При покупке ВИП сразу начисляется бонус <b>+{VIP_BUY_AI_BONUS} запросов (токенов)</b> к <code>.ai</code>.\n\n"
        f"📌 <b>Базовые условия:</b>\n"
        f"• Всем новым пользователям при старте даётся <b>{WELCOME_AI_BONUS} запросов к <code>.ai</code></b> (без ежедневного пополнения).\n"
        f"• Дополнительные запросы можно докупить отдельно (<b>5 ⭐️ за 5 запросов</b>)."
    )


async def build_settings_keyboard(owner_id: int) -> InlineKeyboardMarkup:
    cfg = await get_user_settings(owner_id)
    del_status = "🟢 ВКЛ" if cfg["notify_deleted"] else "🔴 ВЫКЛ"
    edit_status = "🟢 ВКЛ" if cfg["notify_edited"] else "🔴 ВЫКЛ"
    ai_status = "🟢 ВКЛ" if cfg["ai_autoreply"] else "🔴 ВЫКЛ"
    has_any_ai = bool(GROQ_API_KEY or AI_API_KEY or llmf is not None)
    ai_ready = "" if has_any_ai else " (не задан API-ключ)"
    persona_title = PERSONAS[cfg["ai_persona"]]["title"]

    rows = [
        [InlineKeyboardButton(text=f"🗑 Уведомления об удалении: {del_status}", callback_data="cfg_toggle_deleted")],
        [InlineKeyboardButton(text=f"✏️ Уведомления об изменении: {edit_status}", callback_data="cfg_toggle_edited")],
        [InlineKeyboardButton(text=f"🤖 Автоответчик: {ai_status}{ai_ready}", callback_data="cfg_toggle_ai")],
    ]
    if owner_id == PRIMARY_ADMIN_ID:
        st_lbl = "💤 AFK (отвечает)" if cfg["ai_status"] == "afk" else "🟢 Онлайн (молчит)"
        rows.append([InlineKeyboardButton(text=f"📡 Статус автоответчика: {st_lbl}", callback_data="cfg_toggle_aistatus")])
    rows.extend([
        [InlineKeyboardButton(text=f"🎭 Характер автоответчика: {persona_title}", callback_data="cfg_cycle_persona")],
        [InlineKeyboardButton(text=f"⏱ Задержка ИИ: {cfg['ai_idle_sec']} сек", callback_data="cfg_cycle_idle")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")]
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("start", "settings", "commands", "tariffs", "pay", "connect"))
async def cmd_start(message: Message):
    owner_id = message.from_user.id
    await get_user_settings(owner_id)
    txt = (message.text or "").lower()

    if "connect" in txt:
        await message.answer(
            CONNECT_GUIDE_TEXT,
            reply_markup=build_connect_guide_keyboard(),
            parse_mode="HTML"
        )
        return
    if "settings" in txt:
        await message.answer(
            "⚙️ <b>Настройки профиля и Секретаря</b>\n\nВыбери параметр:",
            reply_markup=await build_settings_keyboard(owner_id),
            parse_mode="HTML"
        )
    elif "commands" in txt:
        await message.answer(
            "📋 <b>Категории команд</b>\n\nВыбери нужный раздел, чтобы посмотреть команды и их описание:",
            reply_markup=build_categories_keyboard(),
            parse_mode="HTML"
        )
    elif "tariffs" in txt or "pay" in txt:
        await message.answer(
            await build_tariffs_text(owner_id),
            reply_markup=await build_tariffs_keyboard(owner_id),
            parse_mode="HTML"
        )
    else:
        cfg = await get_user_settings(owner_id)
        st = evaluate_subscription_from_cfg(owner_id, cfg)
        badge = (
            "⭐️ Админ" if st["mode"] == "admin"
            else f"✅ ВИП ({format_time_left(st['remaining'])})" if st["mode"] == "paid"
            else "👤 Базовый"
        )
        is_conn = cfg["is_connected"] or (owner_id in business_owners.values())
        header = (
            f"👋 <b>Главное меню</b>\n"
            f"Статус доступа: <b>{badge}</b>"
        )
        body = (
            f"{header}\n\n✅ Аккаунт подключён. Выбери нужный раздел:"
            if is_conn
            else f"{header}\n\n{CONNECT_GUIDE_TEXT}"
        )
        await message.answer(
            body,
            reply_markup=await build_main_menu_keyboard(owner_id, is_connected=is_conn),
            parse_mode="HTML"
        )


class UserBuyStates(StatesGroup):
    waiting_ai_amount = State()


@router.callback_query(F.data == "open_buy_ai")
async def handle_open_buy_ai(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "🤖 <b>Покупка запросов ИИ</b>\n\n"
        "Тариф: <b>5 ⭐️ за 5 запросов</b> (1 ⭐️ = 1 запрос).\n"
        "Выбери готовый пакет или введи своё количество:",
        reply_markup=build_buy_ai_keyboard(),
        parse_mode="HTML"
    )
    await callback.answer()


@router.callback_query(F.data == "buy_ai_custom")
async def handle_buy_ai_custom(callback: CallbackQuery, state: FSMContext):
    await state.set_state(UserBuyStates.waiting_ai_amount)
    await callback.message.edit_text(
        "✏️ <b>Своё количество запросов ИИ</b>\n\n"
        "Введи целое число запросов (минимум <b>5</b>, курс: <b>5 ⭐️ = 5 запросов</b>):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="open_buy_ai")]
        ]),
        parse_mode="HTML"
    )
    await callback.answer()


@router.message(UserBuyStates.waiting_ai_amount)
async def process_custom_ai_amount(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    if not raw.isdigit() or int(raw) < 5 or int(raw) > 10000:
        await message.answer(
            "❌ Введи целое число от <b>5</b> до <b>10000</b> (например: <code>10</code> или <code>25</code>):",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="❌ Отмена", callback_data="open_buy_ai")]
            ]),
            parse_mode="HTML"
        )
        return
    amount = int(raw)
    await state.clear()
    await bot.send_invoice(
        chat_id=message.from_user.id,
        title=f"Покупка {amount} ИИ-запросов",
        description=f"Пакет из {amount} дополнительных запросов к помощнику в чатах (5 ⭐️ за 5 запросов).",
        payload=f"ai_quota_{message.from_user.id}_{amount}",
        currency="XTR",
        prices=[LabeledPrice(label=f"{amount} запросов ИИ", amount=amount)],
    )


@router.callback_query(F.data.startswith("buy_ai_pack_"))
async def handle_buy_ai_pack(callback: CallbackQuery):
    owner_id = callback.from_user.id
    amount = int(callback.data.split("_")[-1])
    await callback.answer()
    await bot.send_invoice(
        chat_id=owner_id,
        title=f"Покупка {amount} ИИ-запросов",
        description=f"Пакет из {amount} дополнительных запросов к помощнику в чатах (5 ⭐️ за 5 запросов).",
        payload=f"ai_quota_{owner_id}_{amount}",
        currency="XTR",
        prices=[LabeledPrice(label=f"{amount} запросов ИИ", amount=amount)],
    )


@router.callback_query(F.data == "buy_sub_stars")
async def handle_buy_sub_stars(callback: CallbackQuery):
    owner_id = callback.from_user.id
    await callback.answer()
    await bot.send_invoice(
        chat_id=owner_id,
        title="ВИП-подписка на Бизнес-Секретаря (30 дней)",
        description="Полный доступ ко всем командам, Автоответчику, слежке за удалёнными сообщениями, стикерам и мини-играм на 30 дней.",
        payload=f"sub_30d_{owner_id}",
        currency="XTR",
        prices=[LabeledPrice(label="ВИП-подписка на 1 месяц", amount=SUB_PRICE_STARS)],
    )


@router.pre_checkout_query()
async def handle_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    await pre_checkout_query.answer(ok=True)


@router.message(F.successful_payment)
async def handle_successful_payment(message: Message):
    owner_id = message.from_user.id
    payload = message.successful_payment.invoice_payload or ""
    cfg = await get_user_settings(owner_id)
    is_conn = cfg["is_connected"] or (owner_id in business_owners.values())
    if payload.startswith("sub_30d_"):
        new_until = await grant_subscription_days(owner_id, 30)
        new_quota = await grant_ai_quota(owner_id, VIP_BUY_AI_BONUS)
        rem = format_time_left(new_until - time.time())
        await message.answer(
            f"🎉 <b>Оплата прошла успешно!</b>\n\n"
            f"ВИП-подписка активирована на 30 дней (осталось: <b>{rem}</b>).\n"
            f"🎁 Бонус: начислено <b>+{VIP_BUY_AI_BONUS}</b> запросов к <code>.ai</code> (всего доп. запросов: <b>{new_quota}</b>) + ежедневно <b>{VIP_DAILY_AI_LIMIT} запросов в день</b>!",
            reply_markup=await build_main_menu_keyboard(owner_id, is_connected=is_conn),
            parse_mode="HTML"
        )
    elif payload.startswith("ai_quota_"):
        parts = payload.split("_")
        amount = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else 5
        new_total = await grant_ai_quota(owner_id, amount)
        await message.answer(
            f"🎉 <b>Оплата прошла успешно!</b>\n\n"
            f"Начислено <b>{amount}</b> доп. запросов ИИ.\n"
            f"Текущий запас доп. запросов: <b>{new_total} шт.</b>",
            reply_markup=await build_main_menu_keyboard(owner_id, is_connected=is_conn),
            parse_mode="HTML"
        )



class AdminStates(StatesGroup):
    waiting_broadcast = State()
    waiting_grant_quota = State()
    waiting_grant_premium = State()


def build_admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Рассылка всем", callback_data="adm_broadcast")],
        [
            InlineKeyboardButton(text="🤖 Выдать запросы", callback_data="adm_quota"),
            InlineKeyboardButton(text="💎 Выдать премиум", callback_data="adm_premium")
        ],
        [InlineKeyboardButton(text="📊 Статистика пользователей", callback_data="adm_stats")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")]
    ])


def build_admin_cancel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Отмена", callback_data="adm_cancel")]
    ])


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    if message.from_user.id != PRIMARY_ADMIN_ID:
        return
    await state.clear()
    await message.answer(
        "🛡 <b>Админ-панель</b>\n\nВыбери действие:",
        reply_markup=build_admin_keyboard(),
        parse_mode="HTML"
    )


@router.callback_query(F.data.in_({"admin_panel", "adm_broadcast", "adm_quota", "adm_premium", "adm_stats", "adm_cancel"}))
async def handle_admin_callbacks(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id != PRIMARY_ADMIN_ID:
        await callback.answer("⛔ Доступ запрещён.", show_alert=True)
        return

    data = callback.data
    if data in ("admin_panel", "adm_cancel"):
        await state.clear()
        await callback.message.edit_text(
            "🛡 <b>Админ-панель</b>\n\nВыбери действие:",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "adm_stats":
        row = await db_fetchone("SELECT COUNT(*) FROM user_settings")
        total_users = row[0] if row else 0
        now_ts = time.time()
        paid_row = await db_fetchone("SELECT COUNT(*) FROM user_settings WHERE sub_until > ?", (now_ts,))
        paid_users = paid_row[0] if paid_row else 0
        await callback.message.edit_text(
            f"📊 <b>Статистика бота</b>\n\n"
            f"👥 Всего пользователей в базе: <b>{total_users}</b>\n"
            f"💎 С активным премиумом: <b>{paid_users}</b>",
            reply_markup=build_admin_keyboard(),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "adm_broadcast":
        await state.set_state(AdminStates.waiting_broadcast)
        await callback.message.edit_text(
            "📢 <b>Рассылка пользователям</b>\n\n"
            "Отправь текст (или фото с подписью), который нужно разослать всем пользователям бота:",
            reply_markup=build_admin_cancel_kb(),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "adm_quota":
        await state.set_state(AdminStates.waiting_grant_quota)
        await callback.message.edit_text(
            "🤖 <b>Выдача ИИ-запросов</b>\n\n"
            "Отправь <code>ID_пользователя количество</code> через пробел.\n"
            "Пример: <code>123456789 100</code>",
            reply_markup=build_admin_cancel_kb(),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "adm_premium":
        await state.set_state(AdminStates.waiting_grant_premium)
        await callback.message.edit_text(
            "💎 <b>Выдача Премиум-подписки</b>\n\n"
            "Отправь <code>ID_пользователя дни</code> через пробел (если дни не указать — выдастся 30 дней).\n"
            "Пример: <code>123456789 30</code>",
            reply_markup=build_admin_cancel_kb(),
            parse_mode="HTML"
        )
        await callback.answer()
        return


@router.message(AdminStates.waiting_broadcast)
async def process_admin_broadcast(message: Message, state: FSMContext):
    if message.from_user.id != PRIMARY_ADMIN_ID:
        return
    await state.clear()
    rows = await db_fetchall("SELECT owner_id FROM user_settings")
    user_ids = [int(r[0]) for r in rows if r and r[0]]
    status_msg = await message.answer(f"📤 Начинаю рассылку по <b>{len(user_ids)}</b> пользователям...", parse_mode="HTML")

    ok_cnt = 0
    fail_cnt = 0
    for uid in user_ids:
        try:
            await message.copy_to(chat_id=uid)
            ok_cnt += 1
            await asyncio.sleep(0.05)
        except Exception:
            fail_cnt += 1

    await status_msg.edit_text(
        f"✅ <b>Рассылка завершена!</b>\n\n"
        f"📨 Доставлено: <b>{ok_cnt}</b>\n"
        f"⚠️ Не доставлено: <b>{fail_cnt}</b>",
        reply_markup=build_admin_keyboard(),
        parse_mode="HTML"
    )


@router.message(AdminStates.waiting_grant_quota)
async def process_admin_grant_quota(message: Message, state: FSMContext):
    if message.from_user.id != PRIMARY_ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].lstrip("-").isdigit():
        await message.answer(
            "❌ Неверный формат. Введи: <code>ID_пользователя количество</code> (например: <code>123456789 100</code>)",
            reply_markup=build_admin_cancel_kb(),
            parse_mode="HTML"
        )
        return

    target_id = int(parts[0])
    amount = int(parts[1])
    await state.clear()
    new_total = await grant_ai_quota(target_id, amount)
    await message.answer(
        f"✅ Пользователю <code>{target_id}</code> начислено <b>{amount}</b> ИИ-запросов.\n"
        f"Текущий баланс запросов: <b>{new_total}</b>.",
        reply_markup=build_admin_keyboard(),
        parse_mode="HTML"
    )
    try:
        await bot.send_message(
            chat_id=target_id,
            text=f"🎁 Администратор начислил тебе <b>{amount}</b> ИИ-запросов! Текущий баланс: <b>{new_total}</b>.",
            parse_mode="HTML"
        )
    except Exception:
        pass


@router.message(AdminStates.waiting_grant_premium)
async def process_admin_grant_premium(message: Message, state: FSMContext):
    if message.from_user.id != PRIMARY_ADMIN_ID:
        return
    parts = (message.text or "").strip().split()
    if not parts or not parts[0].isdigit() or (len(parts) > 1 and not parts[1].isdigit()):
        await message.answer(
            "❌ Неверный формат. Введи: <code>ID_пользователя дни</code> (например: <code>123456789 30</code>)",
            reply_markup=build_admin_cancel_kb(),
            parse_mode="HTML"
        )
        return

    target_id = int(parts[0])
    days = int(parts[1]) if len(parts) > 1 else 30
    await state.clear()
    new_until = await grant_subscription_days(target_id, days)
    rem = format_time_left(new_until - time.time())
    await message.answer(
        f"💎 Пользователю <code>{target_id}</code> выдана Премиум-подписка на <b>{days} д.</b> (осталось: <b>{rem}</b>).",
        reply_markup=build_admin_keyboard(),
        parse_mode="HTML"
    )
    try:
        await bot.send_message(
            chat_id=target_id,
            text=f"💎 Администратор выдал тебе <b>Премиум-подписку на {days} д.</b>! Все функции бота активны.",
            parse_mode="HTML"
        )
    except Exception:
        pass


@router.callback_query(
    F.data.in_({"open_main_menu", "open_settings", "cmd_cats", "open_tariffs", "open_connect_guide"})
    | F.data.startswith("cat_")
    | F.data.startswith("cmdinfo_")
    | F.data.startswith("cfg_")
)
async def handle_menu_and_settings(callback: CallbackQuery):
    owner_id = callback.from_user.id
    data = callback.data

    if data == "open_main_menu":
        cfg = await get_user_settings(owner_id)
        st = evaluate_subscription_from_cfg(owner_id, cfg)
        badge = (
            "⭐️ Админ" if st["mode"] == "admin"
            else f"✅ ВИП ({format_time_left(st['remaining'])})" if st["mode"] == "paid"
            else "👤 Базовый"
        )
        is_conn = cfg["is_connected"] or (owner_id in business_owners.values())
        header = (
            f"👋 <b>Главное меню</b>\n"
            f"Статус доступа: <b>{badge}</b>"
        )
        body = (
            f"{header}\n\n✅ Аккаунт подключён. Выбери нужный раздел:"
            if is_conn
            else f"{header}\n\n{CONNECT_GUIDE_TEXT}"
        )
        await callback.message.edit_text(
            body,
            reply_markup=await build_main_menu_keyboard(owner_id, is_connected=is_conn),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "open_connect_guide":
        await callback.message.edit_text(
            CONNECT_GUIDE_TEXT,
            reply_markup=build_connect_guide_keyboard(),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "open_tariffs":
        await callback.message.edit_text(
            await build_tariffs_text(owner_id),
            reply_markup=await build_tariffs_keyboard(owner_id),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "cmd_cats":
        await callback.message.edit_text(
            "📋 <b>Категории команд</b>\n\nВыбери категорию:",
            reply_markup=build_categories_keyboard(),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data.startswith("cat_"):
        cat_key = data.split("_", 1)[1]
        cat = COMMAND_CATEGORIES.get(cat_key)
        if not cat:
            await callback.answer("Категория не найдена.")
            return
        await callback.message.edit_text(
            f"<b>{cat['title']}</b>\n"
            f"<i>{cat['desc']}</i>\n\n"
            f"Нажми на нужную команду, чтобы открыть её описание и пример:",
            reply_markup=build_category_commands_keyboard(cat_key, viewer_id=owner_id),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data.startswith("cmdinfo_"):
        parts = data.split("_", 2)
        if len(parts) < 3:
            await callback.answer()
            return
        cat_key, cmd_key = parts[1], parts[2]
        cat = COMMAND_CATEGORIES.get(cat_key)
        cmd_info = cat["commands"].get(cmd_key) if cat else None
        if not cmd_info:
            await callback.answer("Команда не найдена.")
            return
        await callback.message.edit_text(
            f"📌 <b>Команда:</b> <code>{escape_html(cmd_info['syntax'])}</code>\n"
            f"📂 <b>Категория:</b> {cat['title']}\n\n"
            f"📝 <b>Описание:</b>\n{escape_html(cmd_info['desc'])}\n\n"
            f"💡 <b>Пример использования:</b>\n<code>{escape_html(cmd_info['example'])}</code>",
            reply_markup=build_command_detail_keyboard(cat_key),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    if data == "open_settings":
        cfg = await get_user_settings(owner_id)
        p_title = PERSONAS[cfg["ai_persona"]]["title"]
        await callback.message.edit_text(
            f"⚙️ <b>Настройки профиля и автоответчика</b>\n\n"
            f"Характер ИИ: <b>{p_title}</b>\n"
            f"Задержка ИИ: <b>{cfg['ai_idle_sec']} сек</b>",
            reply_markup=await build_settings_keyboard(owner_id),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    cfg = await get_user_settings(owner_id)
    if data == "cfg_toggle_deleted":
        await update_user_setting(owner_id, "notify_deleted", 0 if cfg["notify_deleted"] else 1)
    elif data == "cfg_toggle_edited":
        await update_user_setting(owner_id, "notify_edited", 0 if cfg["notify_edited"] else 1)
    elif data == "cfg_toggle_ai":
        if not (GROQ_API_KEY or AI_API_KEY or llmf is not None) and not cfg["ai_autoreply"]:
            await callback.answer("⚠️ Не задан API-ключ для автоответчика!", show_alert=True)
            return
        await update_user_setting(owner_id, "ai_autoreply", 0 if cfg["ai_autoreply"] else 1)
    elif data == "cfg_toggle_aistatus":
        if owner_id != PRIMARY_ADMIN_ID:
            await callback.answer("⛔ Доступно только администратору.", show_alert=True)
            return
        nxt_st = "online" if cfg["ai_status"] == "afk" else "afk"
        await update_user_setting(owner_id, "ai_status", nxt_st)
    elif data == "cfg_cycle_persona":
        cur_p = cfg["ai_persona"]
        nxt_p = PERSONA_ORDER[(PERSONA_ORDER.index(cur_p) + 1) % len(PERSONA_ORDER)]
        await update_user_setting(owner_id, "ai_persona", nxt_p)
    elif data == "cfg_cycle_idle":
        steps = [0, 15, 30, 60, 180, 300]
        cur = cfg["ai_idle_sec"]
        nxt = steps[(steps.index(cur) + 1) % len(steps)] if cur in steps else 60
        await update_user_setting(owner_id, "ai_idle_sec", nxt)

    updated = await get_user_settings(owner_id)
    p_title = PERSONAS[updated["ai_persona"]]["title"]
    await callback.message.edit_text(
        f"⚙️ <b>Настройки профиля и автоответчика</b>\n\n"
        f"Характер ИИ: <b>{p_title}</b>\n"
        f"Задержка ИИ: <b>{updated['ai_idle_sec']} сек</b>",
        reply_markup=await build_settings_keyboard(owner_id),
        parse_mode="HTML"
    )
    await callback.answer("Сохранено ✅")


async def safe_edit_text(msg: Message, text: str, parse_mode: str | None = None):
    mark_bot_touched(msg.business_connection_id, msg.message_id)
    try:
        if parse_mode:
            await msg.edit_text(text, parse_mode=parse_mode)
        else:
            await msg.edit_text(text)
    except Exception as e:
        logging.debug(f"Пропуск edit_text: {e}")


def escape_html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


async def send_business_reply(message: Message, text: str, parse_mode: str | None = None) -> Message:
    if parse_mode:
        sent = await message.answer(text, parse_mode=parse_mode)
    else:
        sent = await message.answer(text)
    mark_bot_touched(sent.business_connection_id, sent.message_id)
    return sent


_FONT_ALPHABETS = [
    # Bold
    ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
     "𝐀𝐁𝐂𝐃𝐄𝐅𝐆𝐇𝐈𝐉𝐊𝐋𝐌𝐍𝐎𝐏𝐐𝐑𝐒𝐓𝐔𝐕𝐖𝐗𝐘𝐙𝐚𝐛𝐜𝐝𝐞𝐟𝐠𝐡𝐢𝐣𝐤𝐥𝐦𝐧𝐨𝐩𝐪𝐫𝐬𝐭𝐮𝐯𝐰𝐱𝐲𝐳𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗"),
    # Italic
    ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
     "𝐴𝐵𝐶𝐷𝐸𝐹𝐺𝐻𝐼𝐽𝐾𝐿𝑀𝑁𝑂𝑃𝑄𝑅𝑆𝑇𝑈𝑉𝑊𝑋𝑌𝑍𝑎𝑏𝑐𝑑𝑒𝑓𝑔ℎ𝑖𝑗𝑘𝑙𝑚𝑛𝑜𝑝𝑞𝑟𝑠𝑡𝑢𝑣𝑤𝑥𝑦𝑧"),
    # Bold Italic
    ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
     "𝑨𝑩𝑪𝑫𝑬𝑭𝑮𝑯𝑰𝑱𝑲𝑳𝑴𝑵𝑶𝑷𝑸𝑹𝑺𝑻𝑼𝑽𝑾𝑿𝒀𝒁𝒂𝒃𝒄𝒅𝒆𝒇𝒈𝒉𝒊𝒋𝒌𝒍𝒎𝒏𝒐𝒑𝒒𝒓𝒔𝒕𝒖𝒗𝒘𝒙𝒚𝒛"),
    # Script / Calligraphic
    ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
     "𝒜ℬ𝒞𝒟ℰℱ𝒢ℋℐ𝒥𝒦ℒℳ𝒩𝒪𝒫𝒬ℛ𝒮𝒯𝒰𝒱𝒲𝒳𝒴𝒵𝒶𝒷𝒸𝒹ℯ𝒻ℊ𝒽𝒾𝒿𝓀𝓁𝓂𝓃ℴ𝓅𝓆𝓇𝓈𝓉𝓊𝓋𝓌𝓍𝓎𝓏"),
    # Bold Script
    ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
     "𝓐𝓑𝓒𝓓𝓔𝓕𝓖𝓗𝓘𝓙𝓚𝓛𝓜𝓝𝓞𝓟𝓠𝓡𝓢𝓣𝓤𝓥𝓦𝓧𝓨𝓩𝓪𝓫𝓬𝓭𝓮𝓯𝓰𝓱𝓲𝓳𝓴𝓵𝓶𝓷𝓸𝓹𝓺𝓻𝓼𝓽𝓾𝓿𝔀𝔁𝔂𝔃"),
    # Fraktur / Gothic
    ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
     "𝔄𝔅ℭ𝔇𝔈𝔉𝔊ℌℑ𝔍𝔎𝔏𝔐𝔑𝔒𝔓𝔔ℜ𝔖𝔗𝔘𝔙𝔚𝔛𝔜ℨ𝔞𝔟𝔠𝔡𝔢𝔣𝔤𝔥𝔦𝔧𝔨𝔩𝔪𝔫𝔬𝔭𝔮𝔯𝔰𝔱𝔲𝔳𝔴𝔵𝔶𝔷"),
    # Double-struck
    ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
     "𝔸𝔹ℂ𝔻𝔼𝔽𝔾ℍ𝕀𝕁𝕂𝕃𝕄ℕ𝕆ℙℚℝ𝕊𝕋𝕌𝕍𝕎𝕏𝕐ℤ𝕒𝕓𝕔𝕕𝕖𝕗𝕘𝕙𝕚𝕛𝕜𝕝𝕞𝕟𝕠𝕡𝕢𝕣𝕤𝕥𝕦𝕧𝕨𝕩𝕪𝕫𝟘𝟙𝟚𝟛𝟜𝟝𝟞𝟟𝟠𝟡"),
    # Monospace
    ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
     "𝙰𝙱𝙲𝙳𝙴𝙵𝙶𝙷𝙸𝙹𝙺𝙻𝙼𝙽𝙾𝙿𝚀𝚁𝚂𝚃𝚄𝚅𝚆𝚇𝚈𝚉𝚊𝚋𝚌𝚍𝚎𝚏𝚐𝚑𝚒𝚓𝚔𝚕𝚖𝚗𝚘𝚙𝚚𝚛𝚜𝚝𝚞𝚟𝚠𝚡𝚢𝚣𝟶𝟷𝟸𝟹𝟺𝟻𝟼𝟽𝟾𝟿"),
    # Small Caps / Circled
    ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz",
     "ⒶⒷⒸⒹⒺⒻⒼⒽⒾⒿⓀⓁⓂⓃⓄⓅⓆⓇⓈⓉⓊⓋⓌⓍⓎⓏⓐⓑⓒⓓⓔⓕⓖⓗⓘⓙⓚⓛⓜⓝⓞⓟⓠⓡⓢⓣⓤⓥⓦⓧⓨⓩ"),
]

_FONT_TABLES = [str.maketrans(src, dst) for src, dst in _FONT_ALPHABETS]

_RU_TO_LAT_LOOKALIKE = str.maketrans(
    "АВЕКМНОРСТУХавекмнорстух",
    "ABEKMHOPCTYXabekmnopctyx"
)


def _stylize_font_frame(text: str, frame_idx: int) -> str:
    table = _FONT_TABLES[frame_idx % len(_FONT_TABLES)]
    mapped = text.translate(_RU_TO_LAT_LOOKALIKE).translate(table)
    return mapped



_EBALKA_LINES = [
    "Ты уже выключил утюг в холодильнике или борщ ещё заряжается от вайфая?",
    "Подожди, у меня тапок на беззвучном, перезвони на микроволновку.",
    "Если квадратный арбуз покрасить в четверг, сколько весит килограмм асфальта?",
    "Срочно покорми розетку, она на тебя подозрительно моргает!",
    "Я сейчас занят, перекладываю воздух из левого кармана в позавчера.",
    "А ты знал, что ёжики в тумане работают на дизельном молоке?",
    "Не мешай, я пытаюсь вспомнить пароль от домофона на Марсе.",
    "Вчера чайник сказал мне, что ложка — это вилка без высшего образования.",
    "Ты зачем опять скачал оперативку на флешку без поворотников?",
    "Потише, пожалуйста, у меня кактус спит после ночной смены на заводе.",
    "Если три раза моргнуть в пятницу, откроется портал в бухгалтерию.",
    "Я бы ответил нормально, но мой мозг ушёл выгуливать табуретку.",
    "Срочно проверь, не убежал ли плинтус к соседям за солью!",
    "Короче, берёшь два литра синего цвета и жаришь до хрустящей корочки.",
    "А почему у холодильника внутри свет горит, а дискотеки нет?",
    "Подожди секунду, я доглажу шнурки и сразу перезвоню по тапочку.",
    "Ты сейчас серьёзно или у тебя клавиатура сама пошла гулять?",
    "Внимание! Уровень абсурда в этом чате превысил норму на 404 пельменя.",
    "Я спросил у голубя на балконе — он сказал, что ты должен ему семечки с 2019 года.",
    "Не пиши так громко, у меня обои отклеиваются от твоих аргументов.",
    "Если сложить дважды два в темноте, получится пять с половиной мандаринов.",
    "Мой внутренний хомяк подал в отставку и уехал жить в стиральную машину.",
    "Ты случайно не видел мой здравый смысл? Я его тут рядом с пельменями оставлял.",
    "Всё, я вызываю бригаду по выпрямлению извилин на дом.",
    "Ало, это прачечная? Нет, это министерство внезапных макарон!",
    "Поставь телефон на зарядку от картошки, а то пиксели осыпаются.",
    "Я сейчас на важном совещании с диваном, обсуждаем стратегию лежания.",
    "Если долго смотреть в кастрюлю с гречкой, гречка начнёт смотреть в тебя.",
    "Твои сообщения только что вызвали короткое замыкание в моём чайном пакетике.",
    "Срочно перезагрузи подушку, она зависла на вчерашнем сне!",
]


async def run_ebalka_spam(message: Message, total: int = 100):
    chat_id = message.chat.id
    pool = list(_EBALKA_LINES)
    random.shuffle(pool)
    try:
        for i in range(total):
            if i % len(pool) == 0 and i > 0:
                random.shuffle(pool)
            phrase = pool[i % len(pool)]
            if i >= len(pool):
                tails = [" 🤯", " 🌀", " 🦆", " 🔌", " 🍝", " 🛸", " 🤡", " 💥", " 🐸", " 🧀"]
                phrase = f"{phrase}{random.choice(tails)}"
            try:
                sent = await message.answer(phrase)
                mark_bot_touched(sent.business_connection_id, sent.message_id)
            except Exception:
                pass
            await asyncio.sleep(10.0)
    except asyncio.CancelledError:
        return
    finally:
        ebalka_tasks.pop(chat_id, None)


async def run_ping_ghost_spam(message: Message, conn_id: str, target_tag: str, total: int = 100):
    chat_id = message.chat.id
    try:
        for _ in range(total):
            try:
                sent = await message.answer(target_tag)
                mark_bot_touched(sent.business_connection_id, sent.message_id)
                await asyncio.sleep(0.15)
                await safe_delete_business_msg(bot, conn_id, sent.message_id)
                await asyncio.sleep(0.2)
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(0.8)
    except asyncio.CancelledError:
        return
    finally:
        ping_tasks.pop(chat_id, None)


async def safe_set_poop_reaction(bot_inst: Bot, chat_id: int, msg_id: int):
    try:
        await bot_inst.set_message_reaction(
            chat_id=chat_id,
            message_id=msg_id,
            reaction=[ReactionTypeEmoji(emoji="💩")],
            is_big=False,
        )
    except Exception as e:
        logging.debug(f"Не удалось поставить 💩 на {msg_id}: {e}")


async def poop_idle_watcher(chat_id: int):
    while chat_id in poop_mode:
        await asyncio.sleep(2.0)
        st = poop_mode.get(chat_id)
        if not st:
            break
        if time.time() - st["last_ts"] >= 30.0 or st["left"] <= 0:
            poop_mode.pop(chat_id, None)
            break


async def run_typing_animation(message: Message, mode: str, target_text: str):
    try:
        safe_target = escape_html(target_text)
        msg = await send_business_reply(message, "✨ <i>Инициализация...</i>", parse_mode="HTML")
        await asyncio.sleep(0.35)

        if mode == "f":
            n = len(target_text)
            steps = min(n, 18)
            chunk = max(1, (n + steps - 1) // steps)
            step_idx = 0
            for cut in range(chunk, n, chunk):
                step_idx += 1
                part = escape_html(target_text[:cut])
                cursor = "█" if step_idx % 2 == 1 else "▌"
                await safe_edit_text(msg, f"⌨️ <code>{part}{cursor}</code>", parse_mode="HTML")
                await asyncio.sleep(0.28)
            await safe_edit_text(msg, f"💬 <b>{safe_target}</b>", parse_mode="HTML")

        elif mode == "hack":
            cipher_chars = "01#$%&@*!?/\\\\=+<>~^"
            n = len(target_text)
            frames = 10
            for frame in range(1, frames + 1):
                unlocked = int(n * (frame - 1) / frames)
                bar_filled = int(10 * frame / frames)
                bar = "▰" * bar_filled + "▱" * (10 - bar_filled)
                pct = int(100 * frame / frames)

                built = []
                for idx, ch in enumerate(target_text):
                    if idx < unlocked or ch == " ":
                        built.append(ch)
                    else:
                        built.append(random.choice(cipher_chars))
                scrambled = escape_html("".join(built))
                await safe_edit_text(
                    msg,
                    f"🖥 <b>[DECRYPTING {pct}%]</b> <code>{bar}</code>\n"
                    f"<code>&gt; {scrambled}</code>",
                    parse_mode="HTML"
                )
                await asyncio.sleep(0.42)

            await safe_edit_text(
                msg,
                f"🔓 <b>[ACCESS GRANTED]</b>\n<b>{safe_target}</b>",
                parse_mode="HTML"
            )

        elif mode == "wave":
            n = len(target_text)
            frames = 10
            for frame in range(frames):
                center = int((frame / max(1, frames - 1)) * (n - 1))
                out = []
                for idx, ch in enumerate(target_text):
                    dist = abs(idx - center)
                    if ch.isalpha():
                        out.append(ch.upper() if dist <= 1 else ch.lower())
                    else:
                        out.append(ch)
                waved = escape_html("".join(out))
                left_sp = "·" * (frame % 4)
                right_sp = "·" * (3 - (frame % 4))
                await safe_edit_text(
                    msg,
                    f"🌊 {left_sp} <b>{waved}</b> {right_sp} 🌊",
                    parse_mode="HTML"
                )
                await asyncio.sleep(0.38)
            await safe_edit_text(msg, f"✨ <b>{safe_target}</b> ✨", parse_mode="HTML")

        elif mode == "love":
            hearts = ["❤️", "💖", "💗", "💓", "💘"]
            non_space = [i for i, c in enumerate(target_text) if c != " "]
            random.shuffle(non_space)

            steps = min(len(non_space), 6) if non_space else 1
            for s in range(1, steps + 1):
                limit = round(len(non_space) * s / steps)
                replaced = set(non_space[:limit])
                chars = []
                for idx, ch in enumerate(target_text):
                    if idx in replaced:
                        chars.append(hearts[(idx + s) % len(hearts)])
                    else:
                        chars.append(escape_html(ch))
                await safe_edit_text(msg, f"<b>{''.join(chars)}</b>", parse_mode="HTML")
                await asyncio.sleep(0.40)

            for s in range(steps - 1, 0, -1):
                limit = round(len(non_space) * s / steps)
                replaced = set(non_space[:limit])
                chars = []
                for idx, ch in enumerate(target_text):
                    if idx in replaced:
                        chars.append(hearts[(idx + s) % len(hearts)])
                    else:
                        chars.append(escape_html(ch))
                await safe_edit_text(msg, f"<b>{''.join(chars)}</b>", parse_mode="HTML")
                await asyncio.sleep(0.38)

            await safe_edit_text(msg, f"❤️ <b>{safe_target}</b> ❤️", parse_mode="HTML")

        elif mode == "glitch":
            glitch_pool = "▓▒░█▄▀■□⚡✖"
            for frame in range(7):
                corrupted = []
                for ch in target_text:
                    if ch == " ":
                        corrupted.append("   " if frame % 2 == 0 else " ")
                    elif random.random() < 0.35:
                        corrupted.append(random.choice(glitch_pool))
                    else:
                        corrupted.append(ch.upper() if random.random() < 0.5 else ch.lower())
                line = escape_html("".join(corrupted))
                prefix = "⚡ [ERR_0x9F]" if frame % 2 == 0 else "⚠️ [SIGNAL_LOST]"
                await safe_edit_text(
                    msg,
                    f"<code>{prefix}</code>\n<code>{line}</code>",
                    parse_mode="HTML"
                )
                await asyncio.sleep(0.40)
            await safe_edit_text(msg, f"⚡ <b>{safe_target}</b>", parse_mode="HTML")

        elif mode == "matrix":
            glyphs = "アァカサタナハマヤラワ0123456789Z<>|/"
            n = len(target_text)
            for frame in range(9):
                revealed = int(n * frame / 8)
                out = []
                for idx, ch in enumerate(target_text):
                    if ch == " ":
                        out.append(" ")
                    elif idx < revealed:
                        out.append(ch)
                    else:
                        out.append(random.choice(glyphs))
                rain_top = "".join(random.choice(glyphs) for _ in range(min(18, max(8, n))))
                await safe_edit_text(
                    msg,
                    f"🟩 <code>{escape_html(rain_top)}</code>\n<b>{escape_html(''.join(out))}</b>",
                    parse_mode="HTML"
                )
                await asyncio.sleep(0.34)
            await safe_edit_text(msg, f"🟩 <b>{safe_target}</b>", parse_mode="HTML")

        elif mode == "snake":
            n = len(target_text)
            steps = min(n, 20)
            chunk = max(1, (n + steps - 1) // steps)
            track_len = 12
            step_idx = 0
            for cut in range(chunk, n + chunk, chunk):
                step_idx += 1
                shown = min(n, cut)
                part = escape_html(target_text[:shown])
                pos = min(track_len - 1, int((shown / max(1, n)) * (track_len - 1)))
                body = "🟩" * pos + "🐍" + "·" * (track_len - 1 - pos)
                apple = "🍎" if shown < n else "😋"
                await safe_edit_text(
                    msg,
                    f"{body}{apple}\n<b>{part}</b>",
                    parse_mode="HTML"
                )
                await asyncio.sleep(0.32)
            await safe_edit_text(msg, f"🐍 <b>{safe_target}</b>", parse_mode="HTML")

        elif mode == "font":
            # Без названий шрифтов: меняем по 1 букве на свой шрифт за короткое число шагов
            mapped_base = target_text.translate(_RU_TO_LAT_LOOKALIKE)
            char_tables = [
                _FONT_TABLES[0],
                _FONT_TABLES[1],
                _FONT_TABLES[3],
                _FONT_TABLES[5],
                _FONT_TABLES[6],
                _FONT_TABLES[7],
            ]
            current_chars = list(mapped_base)
            letter_indices = [i for i, ch in enumerate(mapped_base) if ch.isalnum()]
            total_letters = len(letter_indices)
            step = max(1, (total_letters + 5) // 6) if total_letters else 1
            for start in range(0, total_letters, step):
                for pos in letter_indices[start:start + step]:
                    ch = mapped_base[pos]
                    tbl = char_tables[pos % len(char_tables)]
                    current_chars[pos] = ch.translate(tbl)
                frame_str = escape_html("".join(current_chars))
                await safe_edit_text(msg, f"✨ <b>{frame_str}</b>", parse_mode="HTML")
                await asyncio.sleep(0.38)
            await safe_edit_text(msg, f"✨ <b>{safe_target}</b>", parse_mode="HTML")

        elif mode == "neon":
            # Короткая неоновая рамка (3 кубика), чтобы не переносилась на 2 строку на мобильном
            gems = ["💎", "🔮", "⚡", "🔥", "✨", "🌟"]
            bars = [
                "🟥🟧🟨",
                "🟧🟨🟩",
                "🟨🟩🟦",
                "🟩🟦🟪",
                "🟦🟪🟥",
                "🟪🟥🟧",
            ]
            for f_idx in range(7):
                bar = bars[f_idx % len(bars)]
                g1 = gems[f_idx % len(gems)]
                g2 = gems[(f_idx + 2) % len(gems)]
                wave_chars = []
                for idx, ch in enumerate(target_text):
                    if ch.isalpha():
                        wave_chars.append(ch.upper() if (idx + f_idx) % 2 == 0 else ch.lower())
                    else:
                        wave_chars.append(ch)
                shimmer = escape_html("".join(wave_chars))
                body = f"<b>{shimmer}</b>" if f_idx % 2 == 0 else f"<b><i>{shimmer}</i></b>"
                await safe_edit_text(
                    msg,
                    f"{bar}\n{g1} {body} {g2}",
                    parse_mode="HTML"
                )
                await asyncio.sleep(0.35)
            await safe_edit_text(msg, f"🌈 <b>{safe_target}</b> 🌈", parse_mode="HTML")

    except Exception as e:
        logging.warning(f"Ошибка анимации {mode}: {e}")


_VOWELS_RE = re.compile(r"([аеёиоуыэюяaeiouy])", re.IGNORECASE)
_LETTERS_ONLY_RE = re.compile(r"[^А-Яа-яЁёA-Za-z]")


def transform_troll_once(s: str, style: str) -> str:
    if style == "anime":
        words = s.split(" ")
        out = []
        for w in words:
            if not w:
                out.append(w)
                continue
            cur = w
            roll = random.random()
            if roll < 0.32:
                cur = _VOWELS_RE.sub(lambda m: m.group(1) * random.randint(2, 3), cur, count=1)
            elif roll < 0.55:
                cur = re.sub(
                    r"([бвгджзклмнпрстфхцчшщbcdfghjklmnpqrstvwxyz])",
                    lambda m: m.group(1) + m.group(1),
                    cur,
                    count=1,
                    flags=re.IGNORECASE,
                )
            elif roll < 0.72:
                cur = "".join(c.upper() if random.random() < 0.35 else c.lower() for c in cur)

            if random.random() < 0.25:
                cur = f"{cur}~nya" if random.random() < 0.5 else f"{cur}-chan"
            out.append(cur)

        res = " ".join(out)
        if random.random() < 0.45:
            res = f"{res} {random.choice(['ня~', 'эээ?!', 'угу~', 'ваа~'])}"
        return res[:4000]

    if style == "boomer":
        grumble_starts = [
            "Ну вот опять,",
            "Опять двадцать пять:",
            "Сколько можно повторять —",
            "Вечно одно и то же:",
            "Терпения никакого нет,",
            "Чё за дела вообще,",
        ]
        grumble_ends = [
            " — бесит уже.",
            " — сколько можно-то?!",
            " — как обычно, всё через одно место.",
            " — ну куда это годится.",
            " — достало уже в край.",
            " — вечно не слава богу.",
        ]
        mid_murmurs = ["(ворчит)", "(бурчит)", "блин,", "чёрт,", "ну ёлки,"]

        words = s.split(" ")
        out = []
        for idx, w in enumerate(words):
            if not w:
                out.append(w)
                continue
            item = w
            r = random.random()
            if r < 0.22:
                item = item.upper()
            elif r < 0.42:
                item = item.lower()

            if idx > 0 and random.random() < 0.18:
                item = f"{random.choice(mid_murmurs)} {item}"
            out.append(item)

        body = " ".join(out).strip()
        if random.random() < 0.55:
            body = f"{random.choice(grumble_starts)} {body}"
        if random.random() < 0.65:
            body = body.rstrip(".!?") + random.choice(grumble_ends)
        return body[:4000]

    if style == "caps":
        chars = []
        toggle = random.choice([True, False])
        for ch in s:
            if ch.isalpha():
                if random.random() < 0.18:
                    toggle = not toggle
                chars.append(ch.upper() if toggle else ch.lower())
                toggle = not toggle
            else:
                chars.append(ch)
        res = "".join(chars)
        if random.random() < 0.35:
            res = res.upper()
        return res[:4000]

    if style == "goblin":
        words = s.split(" ")
        out = []
        for w in words:
            if not w:
                out.append(w)
                continue
            cur = w
            if random.random() < 0.3:
                cur = _LETTERS_ONLY_RE.sub("", cur) or cur
            if random.random() < 0.28:
                cur = f"хр-{cur}" if random.random() < 0.5 else f"{cur}-кх"
            out.append(cur)
        res = " ".join(out)
        if random.random() < 0.45:
            res = f"кхм... {res} *стучит когтями*"
        return res[:4000]

    if style == "drama":
        res = s.strip()
        if random.random() < 0.45:
            res = f"О нет... {res}"
        if random.random() < 0.55:
            res = res.rstrip(".") + "?! Как так вообще могло случиться..."
        return res[:4000]

    return s[:4000]


async def apply_troll_once(bot_instance: Bot, conn_id: str, chat_id: int, msg_id: int, original_text: str, style: str):
    transformed = transform_troll_once(original_text, style)
    if transformed and transformed != original_text:
        mark_bot_touched(conn_id, msg_id)
        try:
            await bot_instance.edit_message_text(
                business_connection_id=conn_id,
                chat_id=chat_id,
                message_id=msg_id,
                text=transformed
            )
        except Exception as e:
            logging.warning(f"Ошибка edit_message_text в тролле: {e}")


_CALC_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_calc_ast(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _CALC_OPS:
        return _CALC_OPS[type(node.op)](_eval_calc_ast(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _CALC_OPS:
        left = _eval_calc_ast(node.left)
        right = _eval_calc_ast(node.right)
        if isinstance(node.op, ast.Div) and right == 0:
            raise ZeroDivisionError
        return _CALC_OPS[type(node.op)](left, right)
    raise ValueError("Invalid expression")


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
    expr = expr.strip()
    if not expr:
        return "Ошибка"
    try:
        tree = ast.parse(expr, mode="eval")
        res = _eval_calc_ast(tree.body)
        if isinstance(res, float):
            res = round(res, 8)
            if res.is_integer():
                res = int(res)
        return str(res)
    except Exception:
        return "Ошибка"


@router.business_connection()
async def on_business_connection(connection: BusinessConnection):
    owner_id = connection.user.id
    if not getattr(connection, "is_enabled", True):
        business_owners.pop(connection.id, None)
        await save_runtime_kv("business_owners", business_owners)
        await update_user_setting(owner_id, "is_connected", 0)
        await update_user_setting(owner_id, "last_conn_id", "")
        logging.info(f"🔌 Бот отключён от аккаунта: {connection.user.full_name} (ID: {owner_id})")
        return

    business_owners[connection.id] = owner_id
    await save_runtime_kv("business_owners", business_owners)
    last_owner_seen[owner_id] = time.time()
    cfg = await get_user_settings(owner_id)

    already_notified = cfg["is_connected"] and (cfg["last_conn_id"] == connection.id)
    await update_user_setting(owner_id, "is_connected", 1)
    await update_user_setting(owner_id, "last_conn_id", connection.id)

    if already_notified:
        return

    logging.info(f"✅ Бот подключен: {connection.user.full_name} (ID: {owner_id})")
    try:
        await bot.send_message(
            chat_id=owner_id,
            text="✅ <b>Бот подключён!</b>\n\nВыбери нужный раздел ниже:",
            reply_markup=await build_main_menu_keyboard(owner_id, is_connected=True),
            parse_mode="HTML"
        )
    except Exception as e:
        logging.warning(f"Не удалось отправить меню в ЛС: {e}")


@router.business_message()
async def handle_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return

    conn_id = message.business_connection_id
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return

    cfg = await get_user_settings(owner_id)
    if not cfg["is_connected"]:
        await update_user_setting(owner_id, "is_connected", 1)
        await update_user_setting(owner_id, "last_conn_id", conn_id)
        cfg["is_connected"] = True
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None
    user_name = message.from_user.full_name if message.from_user else "Юзер"
    sender_tag = f"@{message.from_user.username}" if (message.from_user and message.from_user.username) else user_name
    chat_title = message.chat.full_name or message.chat.title or str(chat_id)
    content = message.text or message.caption
    text = (message.text or "").strip()
    text_lower = text.lower()
    now_ts = time.time()

    sub_status = evaluate_subscription_from_cfg(owner_id, cfg, now_ts)
    if not sub_status["active"]:
        if user_id == owner_id and text_lower.startswith("."):
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            if now_ts - expired_notified_owners.get(owner_id, 0) > 60:
                expired_notified_owners[owner_id] = now_ts
                try:
                    await bot.send_message(
                        chat_id=owner_id,
                        text=await build_tariffs_text(owner_id),
                        reply_markup=await build_tariffs_keyboard(owner_id),
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
        return

    if user_id == owner_id and not text_lower.startswith(".afk"):
        last_owner_seen[owner_id] = now_ts
        last_owner_seen[(owner_id, chat_id)] = now_ts
        if (owner_id, chat_id) in chat_afk_chats:
            c_info = chat_afk_chats.pop((owner_id, chat_id))
            await save_chat_afk_chats()
            afk_notified_chats.pop((owner_id, chat_id), None)
            away_sec = max(0, int(now_ts - float(c_info.get("since_ts", now_ts))))
            await send_business_reply(
                message,
                f"👋 С возвращением в этот чат! Локальный AFK здесь выключен ({format_duration(away_sec)}).",
                parse_mode="HTML"
            )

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

    ttl = await get_chat_ttl(chat_id)
    if ttl > 0 and user_id != owner_id:
        await db_execute(
            "INSERT INTO scheduled_deletes (conn_id, chat_id, message_id, delete_at) VALUES (?, ?, ?, ?)",
            (conn_id, chat_id, message.message_id, now_ts + ttl)
        )

    if await handle_game_text(message, owner_id):
        return

    if user_id == owner_id:
        if text_lower == ".help":
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            try:
                await bot.send_message(
                    chat_id=owner_id,
                    text="📋 <b>Категории команд</b>\n\nВыбери нужный раздел:",
                    reply_markup=build_categories_keyboard(),
                    parse_mode="HTML"
                )
            except Exception:
                pass
            return

        elif text_lower.startswith(".ai"):
            question = text[3:].strip()
            if not question:
                await send_business_reply(message, "❌ Напиши вопрос после команды: <code>.ai сколько цифр в числе пи?</code>", parse_mode="HTML")
                return
            if not await consume_ai_quota(owner_id):
                await send_business_reply(message, "⚠️ Запросы к <code>.ai</code> исчерпаны. Оформить ВИП или докупить пакет можно в боте: /tariffs", parse_mode="HTML")
                return

            wait_msg = await send_business_reply(message, "🧠 <i>Думаю над ответом •</i>", parse_mode="HTML")
            ai_task = asyncio.create_task(ask_ai_direct(question))
            think_frames = [
                "🧠 <i>Думаю над ответом •</i>",
                "✨ <i>Формулирую мысль ••</i>",
                "⚡ <i>Почти готово •••</i>",
                "🔍 <i>Проверяю детали ••</i>",
            ]
            f_idx = 0
            while not ai_task.done():
                await asyncio.sleep(0.75)
                if ai_task.done():
                    break
                f_idx += 1
                await safe_edit_text(wait_msg, think_frames[f_idx % len(think_frames)], parse_mode="HTML")

            answer = await ai_task
            if answer:
                await safe_edit_text(
                    wait_msg,
                    f"🤖 {escape_html(answer)}",
                    parse_mode="HTML"
                )
            else:
                await safe_edit_text(
                    wait_msg,
                    "⏳ Произошла ошибка, повторите позже.",
                    parse_mode="HTML"
                )
            return

        elif text_lower.startswith(".gdz") and user_id == PRIMARY_ADMIN_ID:
            raw_gdz = text[4:].strip()
            parsed_gdz = _parse_gdz_query(raw_gdz) if raw_gdz else {"valid": False}
            if not parsed_gdz.get("valid"):
                await send_business_reply(
                    message,
                    "❌ Формат: <code>.gdz предмет, класс, номер</code>\n"
                    "Пример: <code>.gdz алгебра, 7, 279</code>",
                    parse_mode="HTML"
                )
                return

            subj = parsed_gdz["subject"]
            grade = parsed_gdz["grade"]
            task_num = parsed_gdz["task_num"]

            wait_gdz = await send_business_reply(
                message,
                f"📚 <i>Подбираю учебники: {escape_html(subj)}, {escape_html(grade)} класс, №{escape_html(task_num)}...</i>",
                parse_mode="HTML"
            )
            books = await discover_gdz_books(subj, grade)
            sess_id = hashlib.md5(f"{owner_id}:{chat_id}:{now_ts}:{random.random()}".encode()).hexdigest()[:10]
            gdz_sessions[sess_id] = {
                "owner_id": owner_id,
                "conn_id": conn_id,
                "chat_id": chat_id,
                "subject": subj,
                "grade": grade,
                "task_num": task_num,
                "part": "1",
                "year": "2023-2026",
                "books": books,
            }
            if len(gdz_sessions) > 100:
                oldest_key = next(iter(gdz_sessions))
                gdz_sessions.pop(oldest_key, None)
            await save_runtime_kv("gdz_sessions", gdz_sessions)

            kb = _build_gdz_picker_keyboard(sess_id, part="1", year="2023-2026", books=books)
            hint_books = (
                f"Найдено учебников: <b>{len(books)}</b>. Нажми на нужного автора или выбери часть и год:"
                if books else "Выбери часть учебника, год и нажми «Найти»:"
            )
            mark_bot_touched(wait_gdz.business_connection_id, wait_gdz.message_id)
            try:
                await wait_gdz.edit_text(
                    f"📚 <b>ГДЗ — {escape_html(subj.capitalize())}, {escape_html(grade)} класс, №{escape_html(task_num)}</b>\n\n"
                    f"{hint_books}",
                    reply_markup=kb,
                    parse_mode="HTML"
                )
            except Exception as e:
                logging.warning(f"Не удалось показать кнопки ГДЗ: {e}")
            return

        elif text_lower.startswith(".status") and user_id == PRIMARY_ADMIN_ID:
            parts = text_lower.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else ""
            if arg in ("afk", "афк", "away", "off"):
                await update_user_setting(owner_id, "ai_status", "afk")
                await update_user_setting(owner_id, "ai_autoreply", 1)
                await send_business_reply(message, "💤 Статус автоответчика: <b>AFK</b> (автоответчик включён, бот отвечает собеседникам).", parse_mode="HTML")
            elif arg in ("online", "онлайн", "on"):
                await update_user_setting(owner_id, "ai_status", "online")
                await send_business_reply(message, "🟢 Статус автоответчика: <b>Онлайн</b> (бот не отвечает собеседникам).", parse_mode="HTML")
            else:
                cur_lbl = "💤 AFK (бот отвечает)" if cfg["ai_status"] == "afk" else "🟢 Онлайн (бот молчит)"
                await send_business_reply(
                    message,
                    f"📡 Текущий статус автоответчика: <b>{cur_lbl}</b>\n"
                    f"Переключить: <code>.status afk</code> или <code>.status online</code>",
                    parse_mode="HTML"
                )
            return

        elif text_lower.startswith(".autoreply"):
            parts = text_lower.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else ""
            if arg in ("on", "вкл", "1"):
                if not (GROQ_API_KEY or AI_API_KEY or llmf is not None):
                    await send_business_reply(message, "⚠️ Не задан API-ключ для автоответчика.", parse_mode="HTML")
                    return
                await update_user_setting(owner_id, "ai_autoreply", 1)
                await send_business_reply(message, "🤖 Автоответчик в ЛС <b>включён</b>.", parse_mode="HTML")
            elif arg in ("off", "выкл", "0"):
                await update_user_setting(owner_id, "ai_autoreply", 0)
                await send_business_reply(message, "🔴 Автоответчик в ЛС <b>выключен</b>.", parse_mode="HTML")
            else:
                st = "включён 🟢" if cfg["ai_autoreply"] else "выключен 🔴"
                await send_business_reply(
                    message,
                    f"🤖 Статус автоответчика: <b>{st}</b>\n"
                    f"Управление: <code>.autoreply on</code> или <code>.autoreply off</code>",
                    parse_mode="HTML"
                )
            return

        elif text_lower.startswith(".prompt"):
            parts = text.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else ""
            if not arg:
                cur_p = cfg["custom_prompt"] or PERSONAS[cfg["ai_persona"]]["prompt"]
                await send_business_reply(
                    message,
                    f"📝 <b>Текущий промпт автоответчика:</b>\n<code>{escape_html(cur_p)}</code>\n\n"
                    f"Изменить: <code>.prompt Отвечай коротко...</code>\n"
                    f"Сбросить: <code>.prompt reset</code>",
                    parse_mode="HTML"
                )
            elif arg.lower() in ("reset", "сброс", "default"):
                await update_user_setting(owner_id, "custom_prompt", "")
                await send_business_reply(message, "♻️ Промпт автоответчика сброшен на стандартный.", parse_mode="HTML")
            else:
                await update_user_setting(owner_id, "custom_prompt", arg)
                await send_business_reply(
                    message,
                    f"✅ Новый промпт автоответчика сохранён:\n<code>{escape_html(arg)}</code>",
                    parse_mode="HTML"
                )
            return

        elif text_lower.startswith(".afk"):
            parts = text.split(maxsplit=1)
            reason = parts[1].strip() if len(parts) > 1 else ""
            chat_afk_chats[(owner_id, chat_id)] = {"reason": reason, "since_ts": now_ts}
            await save_chat_afk_chats()
            afk_notified_chats.pop((owner_id, chat_id), None)
            reason_line = f"\nПричина: <i>{escape_html(reason)}</i>" if reason else ""
            await send_business_reply(
                message,
                f"💤 Режим <b>AFK включён для этого чата</b> (в других чатах ты остаёшься онлайн).{reason_line}",
                parse_mode="HTML"
            )
            return

        elif text_lower == ".unafk":
            removed_local = chat_afk_chats.pop((owner_id, chat_id), None)
            if removed_local is not None:
                await save_chat_afk_chats()
            await set_afk_status(owner_id, False, "", 0.0)
            afk_notified_chats.pop((owner_id, chat_id), None)
            await send_business_reply(message, "✅ Режим <b>AFK выключен</b>.", parse_mode="HTML")
            return

        elif text_lower.startswith(".note "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                await send_business_reply(message, "❌ Формат: <code>.note имя текст заметки</code>", parse_mode="HTML")
                return
            n_name, n_body = parts[1].strip().lower(), parts[2].strip()
            await upsert_note(chat_id, n_name, n_body)
            await send_business_reply(message, f"📌 Заметка <code>{escape_html(n_name)}</code> сохранена.", parse_mode="HTML")
            return

        elif text_lower.startswith(".get "):
            parts = text.split(maxsplit=1)
            if len(parts) < 2:
                await send_business_reply(message, "❌ Формат: <code>.get имя</code>", parse_mode="HTML")
                return
            n_name = parts[1].strip().lower()
            content_note = await get_note(chat_id, n_name)
            if content_note is None:
                await send_business_reply(message, f"⚠️ Заметка <code>{escape_html(n_name)}</code> не найдена.", parse_mode="HTML")
            else:
                await send_business_reply(message, f"📌 <b>{escape_html(n_name)}</b>:\n{escape_html(content_note)}", parse_mode="HTML")
            return

        elif text_lower == ".notes":
            names = await list_notes(chat_id)
            if not names:
                await send_business_reply(message, "📭 В этом чате пока нет заметок.")
            else:
                listed = "\n".join(f"• <code>{escape_html(n)}</code>" for n in names)
                await send_business_reply(message, f"🗂 <b>Заметки чата:</b>\n{listed}", parse_mode="HTML")
            return

        elif text_lower.startswith(".delnote "):
            parts = text.split(maxsplit=1)
            if len(parts) < 2:
                await send_business_reply(message, "❌ Формат: <code>.delnote имя</code>", parse_mode="HTML")
                return
            n_name = parts[1].strip().lower()
            ok = await delete_note(chat_id, n_name)
            if ok:
                await send_business_reply(message, f"🗑 Заметка <code>{escape_html(n_name)}</code> удалена.", parse_mode="HTML")
            else:
                await send_business_reply(message, f"⚠️ Заметка <code>{escape_html(n_name)}</code> не найдена.", parse_mode="HTML")
            return

        elif text_lower.startswith(".find "):
            parts = text.split(maxsplit=1)
            query = parts[1].strip() if len(parts) > 1 else ""
            if not query:
                await send_business_reply(message, "❌ Формат: <code>.find слово</code>", parse_mode="HTML")
                return
            rows = await db_fetchall(
                "SELECT user_name, text FROM cached_messages WHERE conn_id = ? AND chat_id = ? AND text LIKE ? ORDER BY timestamp DESC LIMIT 10",
                (conn_id, chat_id, f"%{query}%")
            )
            if not rows:
                await send_business_reply(message, f"🔎 По запросу «<code>{escape_html(query)}</code>» в кэше ничего не найдено.", parse_mode="HTML")
            else:
                lines = [f"🔎 <b>Найдено ({len(rows)}):</b>"]
                for r_user, r_txt in rows:
                    snippet = escape_html((r_txt or "").replace("\n", " ")[:90])
                    lines.append(f"• <b>{escape_html(r_user or 'Юзер')}</b>: <code>{snippet}</code>")
                await send_business_reply(message, "\n".join(lines), parse_mode="HTML")
            return

        elif text_lower == ".stats":
            cached_cnt_row = await db_fetchone(
                "SELECT COUNT(*) FROM cached_messages WHERE conn_id = ? AND chat_id = ?",
                (conn_id, chat_id)
            )
            sched_cnt_row = await db_fetchone(
                "SELECT COUNT(*) FROM scheduled_deletes WHERE conn_id = ? AND chat_id = ?",
                (conn_id, chat_id)
            )
            notes_cnt = len(await list_notes(chat_id))
            cur_ttl = await get_chat_ttl(chat_id)
            afk_st = await get_afk_status(owner_id)
            muted_st = "да" if muted_chats.get(chat_id, False) else "нет"
            ai_st = "вкл" if cfg["ai_autoreply"] else "выкл"
            await send_business_reply(
                message,
                f"📊 <b>Статистика чата</b>\n"
                f"├ Сообщений в кэше: <b>{cached_cnt_row[0] if cached_cnt_row else 0}</b>\n"
                f"├ В очереди на автоудаление: <b>{sched_cnt_row[0] if sched_cnt_row else 0}</b>\n"
                f"├ Таймер автоудаления: <b>{format_duration(cur_ttl)}</b>\n"
                f"├ Заметок в чате: <b>{notes_cnt}</b>\n"
                f"├ Мут чата: <b>{muted_st}</b>\n"
                f"├ Автоответчик: <b>{ai_st}</b>\n"
                f"└ AFK: <b>{'вкл' if afk_st['is_afk'] else 'выкл'}</b>",
                parse_mode="HTML"
            )
            return

        elif text_lower.startswith(".roll"):
            parts = text.split(maxsplit=1)
            max_num = 100
            if len(parts) > 1 and parts[1].strip().isdigit():
                max_num = max(2, min(int(parts[1].strip()), 1_000_000))
            await send_business_reply(message, f"🎲 Выпало число: <b>{random.randint(1, max_num)}</b> (1–{max_num})", parse_mode="HTML")
            return

        elif text_lower.startswith(".choose "):
            raw_opts = text[8:].strip()
            options = [o.strip() for o in raw_opts.split(",") if o.strip()]
            if len(options) < 2:
                await send_business_reply(message, "❌ Укажи минимум 2 варианта через запятую: <code>.choose пицца, бургер, суши</code>", parse_mode="HTML")
                return
            await send_business_reply(message, f"🎯 Выбираю: <b>{escape_html(random.choice(options))}</b>", parse_mode="HTML")
            return

        elif text_lower.startswith(".autodel"):
            parts = text.split(maxsplit=1)
            if len(parts) < 2:
                cur_ttl = await get_chat_ttl(chat_id)
                await send_business_reply(
                    message,
                    f"⏳ Текущий таймер автоудаления входящих: <b>{format_duration(cur_ttl)}</b>\n"
                    f"Пример: <code>.autodel 1h</code>, <code>.autodel 1d</code>, <code>.autodel off</code>",
                    parse_mode="HTML"
                )
                return
            seconds = parse_duration(parts[1])
            if seconds is None:
                await send_business_reply(message, "❌ Неверный формат. Используй <code>10s</code>, <code>30m</code>, <code>1h</code>, <code>1d</code> или <code>off</code>.", parse_mode="HTML")
                return
            await set_chat_ttl(chat_id, seconds)
            if seconds == 0:
                await send_business_reply(message, "🗑 Автоудаление входящих сообщений в этом чате <b>выключено</b>.", parse_mode="HTML")
            else:
                await send_business_reply(message, f"⏳ Автоудаление входящих сообщений включено: через <b>{format_duration(seconds)}</b>.", parse_mode="HTML")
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
                for mid in chunk:
                    bot_deleted_messages[(conn_id, int(mid))] = now_ts
                try:
                    await bot.delete_business_messages(
                        business_connection_id=conn_id,
                        message_ids=chunk
                    )
                    deleted_ok += len(chunk)
                except Exception as e:
                    logging.warning(f"Частичная ошибка при .clear_all в чате {chat_id}: {e}")

            await db_execute("DELETE FROM cached_messages WHERE conn_id = ? AND chat_id = ?", (conn_id, chat_id))
            await db_execute("DELETE FROM scheduled_deletes WHERE conn_id = ? AND chat_id = ?", (conn_id, chat_id))
            await send_business_reply(
                message,
                f"🧹 История чата в кэше очищена, отправлен запрос на удаление {deleted_ok} сообщений.",
                parse_mode="HTML"
            )
            return

        elif text_lower == ".calc":
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            calc_state[chat_id] = {"expr": "", "owner_id": owner_id}
            calc_msg = await message.answer("🧮 <b>Калькулятор</b>\n<code>0</code>", reply_markup=build_calc_keyboard(), parse_mode="HTML")
            mark_bot_touched(calc_msg.business_connection_id, calc_msg.message_id)
            return

        elif text_lower == ".q":
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            replied = message.reply_to_message
            if not replied:
                await send_business_reply(message, "❌ Ответь командой <code>.q</code> на сообщение, чтобы сделать стикер.", parse_mode="HTML")
                return
            q_author = replied.from_user.full_name if replied.from_user else "Цитата"
            q_text = replied.text or replied.caption or "[Медиа]"

            avatar_b64 = None
            if replied.from_user:
                try:
                    photos = await bot.get_user_profile_photos(replied.from_user.id, limit=1)
                    if photos.total_count > 0:
                        file_id = photos.photos[0][0].file_id
                        tg_file = await bot.get_file(file_id)
                        bio = io.BytesIO()
                        await bot.download_file(tg_file.file_path, destination=bio)
                        avatar_b64 = base64.b64encode(bio.getvalue()).decode("ascii")
                except Exception:
                    avatar_b64 = None

            cache_key = hashlib.sha256(f"{q_author}|{q_text}|{bool(avatar_b64)}".encode("utf-8")).hexdigest()
            cache_file = QUOTE_CACHE_DIR / f"{cache_key}.webp"
            if cache_file.exists():
                webp_bytes = cache_file.read_bytes()
            else:
                anim_msg = await send_business_reply(message, "🎨 Собираю карточку цитаты...")
                render_task = asyncio.create_task(render_quote_sticker(q_author, q_text, avatar_b64=avatar_b64))
                frames = [
                    "🎨 Собираю карточку цитаты •",
                    "✨ Раскладываю строки по шаблону ••",
                    "🖼 Собираю итоговый стикер •••",
                ]
                idx = 0
                while not render_task.done():
                    try:
                        await safe_edit_text(anim_msg, frames[idx % len(frames)])
                    except Exception:
                        pass
                    idx += 1
                    await asyncio.sleep(0.35)
                webp_bytes = await render_task
                try:
                    cache_file.write_bytes(webp_bytes)
                except Exception:
                    pass
                await safe_delete_own_msg(anim_msg)

            stk_msg = await message.answer_sticker(BufferedInputFile(webp_bytes, filename="quote.webp"))
            mark_bot_touched(stk_msg.business_connection_id, stk_msg.message_id)
            return

        elif text_lower == ".mute":
            muted_chats[chat_id] = True
            await save_runtime_kv("muted_chats", {str(k): v for k, v in muted_chats.items()})
            await send_business_reply(message, "🔇 Мут включён.")
            return

        elif text_lower == ".unmute":
            muted_chats[chat_id] = False
            await save_runtime_kv("muted_chats", {str(k): v for k, v in muted_chats.items()})
            await send_business_reply(message, "🔊 Мут выключен.")
            return

        elif text_lower.startswith(".troll"):
            tokens = text_lower.split()[1:]
            if tokens and tokens[0] in ("off", "stop", "выкл"):
                troll_mode.pop(chat_id, None)
                await save_runtime_kv("troll_mode", {str(k): v for k, v in troll_mode.items()})
                await send_business_reply(message, "🛑 Режим тролля выключен.", parse_mode="HTML")
                return
            style = "boomer" if "boomer" in tokens else "anime"
            duration_sec = 30
            for tok in tokens:
                if tok in TROLL_STYLES:
                    style = tok
                elif tok.isdigit() and int(tok) >= 5:
                    duration_sec = min(int(tok), 86400)
            troll_mode[chat_id] = {"expires": now_ts + duration_sec, "style": style}
            await save_runtime_kv("troll_mode", {str(k): v for k, v in troll_mode.items()})
            await send_business_reply(
                message,
                f"😈 Режим <b>{escape_html(style)}</b> включён на <b>{duration_sec} сек</b>.",
                parse_mode="HTML"
            )
            return

        elif text_lower.startswith(".ebalka") and user_id == PRIMARY_ADMIN_ID:
            parts = text_lower.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else ""
            if arg in ("off", "stop", "выкл"):
                t = ebalka_tasks.pop(chat_id, None)
                if t and not t.done():
                    t.cancel()
                await send_business_reply(message, "🛑 Спам <code>.ebalka</code> остановлен.", parse_mode="HTML")
                return
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            old_t = ebalka_tasks.pop(chat_id, None)
            if old_t and not old_t.done():
                old_t.cancel()
            ebalka_tasks[chat_id] = asyncio.create_task(run_ebalka_spam(message, total=100))
            return

        elif text_lower.startswith(".poop") and user_id == PRIMARY_ADMIN_ID:
            parts = text_lower.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else ""
            if arg in ("off", "stop", "выкл"):
                poop_mode.pop(chat_id, None)
                await send_business_reply(message, "🛑 Режим реакций 💩 выключен.", parse_mode="HTML")
                return
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            rows = await db_fetchall(
                "SELECT message_id FROM cached_messages WHERE conn_id = ? AND chat_id = ? AND user_id != ? ORDER BY message_id DESC LIMIT 50",
                (conn_id, chat_id, owner_id)
            )
            for (mid,) in rows:
                asyncio.create_task(safe_set_poop_reaction(bot, chat_id, int(mid)))
                await asyncio.sleep(0.05)
            poop_mode[chat_id] = {"left": 30, "last_ts": time.time(), "owner_id": owner_id}
            asyncio.create_task(poop_idle_watcher(chat_id))
            return

        elif text_lower.startswith(".ping") and user_id == PRIMARY_ADMIN_ID:
            parts = text_lower.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else ""
            if arg in ("off", "stop", "выкл"):
                t = ping_tasks.pop(chat_id, None)
                if t and not t.done():
                    t.cancel()
                await send_business_reply(message, "🛑 Пинг-спам остановлен.", parse_mode="HTML")
                return
            target_tag = None
            if message.reply_to_message and message.reply_to_message.from_user:
                u = message.reply_to_message.from_user
                target_tag = f"@{u.username}" if u.username else u.full_name
            elif message.chat.username:
                target_tag = f"@{message.chat.username}"
            else:
                target_tag = message.chat.full_name or "эй"
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            old_t = ping_tasks.pop(chat_id, None)
            if old_t and not old_t.done():
                old_t.cancel()
            ping_tasks[chat_id] = asyncio.create_task(run_ping_ghost_spam(message, conn_id, target_tag, total=100))
            return

        elif text_lower.startswith(".spam "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                await send_business_reply(message, "❌ Формат: .spam 5 Привет")
                return
            try:
                count = min(max(int(parts[1]), 1), 50)
                spam_text = parts[2]
            except ValueError:
                return

            await safe_delete_business_msg(bot, conn_id, message.message_id)
            status_msg = await send_business_reply(message, f"📤 Отправка: [░░░░░░░░░░] 0% (0/{count})")
            update_step = max(1, count // 4)

            for i in range(1, count + 1):
                try:
                    sp_msg = await message.answer(spam_text)
                    mark_bot_touched(sp_msg.business_connection_id, sp_msg.message_id)
                    await asyncio.sleep(0.03)
                except Exception:
                    await asyncio.sleep(1.0)

                if i % update_step == 0 or i == count:
                    percent = int((i / count) * 100)
                    filled = int(10 * i / count)
                    bar = "█" * filled + "░" * (10 - filled)
                    await safe_edit_text(status_msg, f"📤 Отправка: [{bar}] {percent}% ({i}/{count})")

            await asyncio.sleep(0.4)
            await safe_delete_own_msg(status_msg)
            return

        elif text_lower == ".tr" or text_lower.startswith(".tr "):
            raw_arg = text[3:].strip()
            parts = raw_arg.split(maxsplit=1) if raw_arg else []
            known_langs = {"ru", "en", "kk", "kz", "uk", "de", "fr", "es", "it", "pt", "pl", "tr", "zh", "ja", "ko", "ar"}
            target_lang = "ru"
            src_text = ""

            if parts and parts[0].lower() in known_langs:
                target_lang = "kk" if parts[0].lower() == "kz" else parts[0].lower()
                src_text = parts[1].strip() if len(parts) > 1 else ""
            else:
                src_text = raw_arg

            if not src_text and message.reply_to_message:
                src_text = (message.reply_to_message.text or message.reply_to_message.caption or "").strip()

            if not src_text:
                await send_business_reply(
                    message,
                    "❌ Укажи текст или ответь на сообщение: <code>.tr en Привет</code>",
                    parse_mode="HTML"
                )
                return

            wait_tr = await send_business_reply(message, "🌐 <i>Перевожу...</i>", parse_mode="HTML")
            translated = await translate_text_gtrans(src_text, target_lang=target_lang)
            if translated:
                await safe_edit_text(
                    wait_tr,
                    f"🌐 <b>Перевод ({escape_html(target_lang)}):</b>\n{escape_html(translated)}",
                    parse_mode="HTML"
                )
            else:
                await safe_edit_text(wait_tr, "⚠️ Не удалось перевести текст. Попробуй позже.")
            return

        elif text_lower.startswith(".l "):
            raw_arg = text[3:].strip()
            if raw_arg:
                parts = raw_arg.split(maxsplit=1)
                if len(parts) == 2 and parts[0] in HEART_VARIANTS:
                    variant, heart_text = parts[0], parts[1].strip()
                else:
                    variant, heart_text = "1", raw_arg
                if heart_text:
                    await safe_delete_business_msg(bot, conn_id, message.message_id)
                    await send_business_reply(message, make_heart_text(heart_text, variant=variant), parse_mode="HTML")
            return

        anim_prefixes = [
            (".f ", "f"),
            (".hack ", "hack"),
            (".wave ", "wave"),
            (".love ", "love"),
            (".glitch ", "glitch"),
            (".matrix ", "matrix"),
            (".snake ", "snake"),
            (".font ", "font"),
            (".neon ", "neon"),
        ]
        for cmd_prefix, mode in anim_prefixes:
            if text_lower.startswith(cmd_prefix):
                anim_text = text[len(cmd_prefix):].strip()
                if anim_text:
                    await safe_delete_business_msg(bot, conn_id, message.message_id)
                    asyncio.create_task(run_typing_animation(message, mode, anim_text))
                return

        if chat_id in troll_mode:
            if now_ts > troll_mode[chat_id]["expires"]:
                del troll_mode[chat_id]
            elif text and not text.startswith("."):
                style = troll_mode[chat_id]["style"]
                asyncio.create_task(apply_troll_once(bot, conn_id, chat_id, message.message_id, text, style))
                return

    if user_id != owner_id and chat_id in poop_mode:
        p_st = poop_mode[chat_id]
        if p_st["left"] > 0:
            p_st["left"] -= 1
            p_st["last_ts"] = now_ts
            asyncio.create_task(safe_set_poop_reaction(bot, chat_id, message.message_id))
            if p_st["left"] <= 0:
                poop_mode.pop(chat_id, None)

    if muted_chats.get(chat_id, False) and user_id != owner_id:
        await safe_delete_business_msg(bot, conn_id, message.message_id)
        return

    local_afk = chat_afk_chats.get((owner_id, chat_id))
    if user_id != owner_id and local_afk and (owner_id, chat_id) not in afk_notified_chats:
        afk_notified_chats[(owner_id, chat_id)] = True
        away_sec = max(0, int(now_ts - float(local_afk.get("since_ts", now_ts))))
        r_txt = (local_afk.get("reason") or "").strip()
        reason_part = f"\nПричина: <i>{escape_html(r_txt)}</i>" if r_txt else ""
        await send_business_reply(
            message,
            f"💤 Владелец сейчас в AFK в этом чате (уже {format_duration(away_sec)}).{reason_part}",
            parse_mode="HTML"
        )

    ai_status_allows = True if owner_id != PRIMARY_ADMIN_ID else (cfg["ai_status"] == "afk")
    if user_id != owner_id and text and cfg["ai_autoreply"] and ai_status_allows:
        global_last_seen = float(last_owner_seen.get(owner_id, 0.0))
        global_idle = (now_ts - global_last_seen) if global_last_seen > 0 else 999999.0
        since_last_ai = now_ts - last_ai_reply_ts.get((owner_id, chat_id), 0.0)

        # Если в этом чате прописан .afk -> отвечаем сразу только в этом чате.
        # Иначе если нигде не писал >= 45 сек -> отвечаем везде.
        can_reply = bool(local_afk) or (global_idle >= 45.0 and since_last_ai >= 3.0)
        if can_reply:
            last_ai_reply_ts[(owner_id, chat_id)] = now_ts
            ai_reply = await ask_ai_reply(owner_id, chat_id, sender_tag, text)
            if ai_reply:
                p_icon = PERSONAS[cfg["ai_persona"]]["title"].split()[0]
                await send_business_reply(message, f"{p_icon} {ai_reply}")


@router.callback_query(F.data.startswith("gdz_"))
async def handle_gdz_callbacks(callback: CallbackQuery):
    try:
        parts = callback.data.split("_")
        if len(parts) < 3:
            await callback.answer()
            return
        action = parts[1]
        sess_id = parts[2]
        sess = gdz_sessions.get(sess_id)
        if not sess:
            await callback.answer("⏳ Сессия поиска устарела, введи .gdz заново.", show_alert=True)
            return

        if callback.from_user.id != PRIMARY_ADMIN_ID or callback.from_user.id != sess["owner_id"]:
            await callback.answer("Команда .gdz доступна только администратору.", show_alert=True)
            return

        mark_bot_touched(callback.message.business_connection_id, callback.message.message_id)

        if action == "x":
            gdz_sessions.pop(sess_id, None)
            try:
                await callback.message.delete()
            except Exception:
                await callback.message.edit_text("❌ Поиск ГДЗ закрыт.")
            await callback.answer()
            return

        if action == "p" and len(parts) >= 4:
            sess["part"] = parts[3]
            kb = _build_gdz_picker_keyboard(sess_id, part=sess["part"], year=sess["year"], books=sess["books"])
            await callback.message.edit_reply_markup(reply_markup=kb)
            await callback.answer(f"Выбрана часть {sess['part']}")
            return

        if action == "y" and len(parts) >= 4:
            sess["year"] = parts[3]
            kb = _build_gdz_picker_keyboard(sess_id, part=sess["part"], year=sess["year"], books=sess["books"])
            await callback.message.edit_reply_markup(reply_markup=kb)
            await callback.answer(f"Выбран год {sess['year']}")
            return

        selected_book = None
        if action == "b" and len(parts) >= 4 and parts[3].isdigit():
            idx = int(parts[3])
            if 0 <= idx < len(sess["books"]):
                selected_book = sess["books"][idx]

        if action in ("b", "go"):
            subj = sess["subject"]
            grade = sess["grade"]
            task_num = sess["task_num"]
            part = sess["part"]
            year = sess["year"]
            book_label = selected_book["label"] if selected_book else f"ч.{part}, {year}"

            await callback.answer("🔍 Ищу решение...")
            await callback.message.edit_text(
                f"📚 <i>Ищу решение: {escape_html(subj)}, {escape_html(grade)} класс, №{escape_html(task_num)} ({escape_html(book_label)})...</i>",
                parse_mode="HTML"
            )

            solution = await fetch_gdz_solution(
                subj,
                grade,
                task_num,
                part=part,
                year=year,
                book_url=selected_book["url"] if selected_book else None,
                books_pool=sess["books"],
            )
            kb_retry = _build_gdz_picker_keyboard(sess_id, part=part, year=year, books=sess["books"])
            if not solution:
                await callback.message.edit_text(
                    f"❌ По параметрам <b>{escape_html(book_label)}</b> номер <b>№{escape_html(task_num)}</b> не найден.\n"
                    f"Попробуй выбрать другую часть, год или автора:",
                    reply_markup=kb_retry,
                    parse_mode="HTML"
                )
                return

            ans_text = (solution.get("text") or "").strip()
            ans_imgs = solution.get("images") or []
            src_url = (solution.get("source_url") or "").strip()
            src_line = f"\n🔗 <i>Источник: {escape_html(src_url)}</i>" if src_url else ""
            header = (
                f"📚 <b>ГДЗ — {escape_html(subj.capitalize())}, {escape_html(grade)} класс, "
                f"№{escape_html(task_num)} ({escape_html(book_label)})</b>{src_line}"
            )

            sent_any_photo = False
            for img_url in ans_imgs:
                try:
                    ph_msg = await callback.message.answer_photo(img_url)
                    mark_bot_touched(ph_msg.business_connection_id, ph_msg.message_id)
                    sent_any_photo = True
                except Exception as e:
                    logging.warning(f"Не удалось отправить фото ГДЗ ({img_url}): {e}")

            if not sent_any_photo and src_url and async_playwright is not None:
                shot_bytes = await render_gdz_screenshot(src_url)
                if shot_bytes:
                    try:
                        ph_msg = await callback.message.answer_photo(
                            BufferedInputFile(shot_bytes, filename="gdz_solution.png")
                        )
                        mark_bot_touched(ph_msg.business_connection_id, ph_msg.message_id)
                        sent_any_photo = True
                    except Exception as e:
                        logging.warning(f"Не удалось отправить скриншот ГДЗ: {e}")

            if sent_any_photo and not ans_text:
                await callback.message.edit_text(
                    f"{header}\n🖼 <i>Ответ отправлен картинкой выше.</i>",
                    reply_markup=kb_retry,
                    parse_mode="HTML"
                )
            elif ans_text:
                await callback.message.edit_text(
                    f"{header}\n\n{escape_html(ans_text)}",
                    reply_markup=kb_retry,
                    parse_mode="HTML"
                )
            elif sent_any_photo:
                await callback.message.edit_text(
                    f"{header}\n🖼 <i>Решение прикреплено выше.</i>",
                    reply_markup=kb_retry,
                    parse_mode="HTML"
                )
            else:
                await callback.message.edit_text(
                    "❌ Решение пустое. Выбери другой учебник или часть:",
                    reply_markup=kb_retry,
                    parse_mode="HTML"
                )
    except Exception as e:
        logging.error(f"Ошибка в callback ГДЗ: {e}")
        await callback.answer("⚠️ Ошибка при поиске ГДЗ", show_alert=True)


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

        mark_bot_touched(callback.message.business_connection_id, callback.message.message_id)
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


@router.edited_business_message()
async def handle_edited_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return
    conn_id = message.business_connection_id
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return

    cfg = await get_user_settings(owner_id)
    if not cfg["is_connected"]:
        await update_user_setting(owner_id, "is_connected", 1)
        await update_user_setting(owner_id, "last_conn_id", conn_id)
        cfg["is_connected"] = True
    sub_status = evaluate_subscription_from_cfg(owner_id, cfg)
    if not sub_status["active"]:
        return

    was_bot_edit = is_bot_touched(conn_id, message.message_id)

    row = await db_fetchone(
        "SELECT text, user_name, chat_title FROM cached_messages WHERE conn_id = ? AND message_id = ?",
        (conn_id, message.message_id)
    )
    old_text = row[0] if row else "(не было в кэше)"
    new_text = message.text or message.caption or "(медиа/без текста)"
    who = row[1] if row else (message.from_user.full_name if message.from_user else "Неизвестно")
    chat_title = row[2] if row else (message.chat.full_name or message.chat.title or str(message.chat.id))

    if not was_bot_edit and cfg["notify_edited"] and old_text != new_text:
        try:
            await bot.send_message(
                chat_id=owner_id,
                text=(
                    f"✏️ <b>Сообщение изменено</b>\n"
                    f"💬 Чат: {escape_html(chat_title)}\n"
                    f"👤 Кто: {escape_html(who)}\n"
                    f"📝 Было: <code>{escape_html(old_text[:400])}</code>\n"
                    f"🆕 Стало: <code>{escape_html(new_text[:400])}</code>"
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


@router.deleted_business_messages()
async def handle_deleted_business_messages(event: BusinessMessagesDeleted, bot: Bot):
    if not event.business_connection_id:
        return
    conn_id = event.business_connection_id
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return

    cfg = await get_user_settings(owner_id)
    sub_status = evaluate_subscription_from_cfg(owner_id, cfg)
    if not sub_status["active"]:
        return

    chat_obj = getattr(event, "chat", None)
    chat_title = (chat_obj.full_name or chat_obj.title or str(chat_obj.id)) if chat_obj else "Чат"

    for msg_id in event.message_ids:
        was_bot_del = is_bot_deleted(conn_id, msg_id)

        row = await db_fetchone(
            "SELECT text, user_name, chat_title FROM cached_messages WHERE conn_id = ? AND message_id = ?",
            (conn_id, msg_id)
        )
        await db_execute("DELETE FROM cached_messages WHERE conn_id = ? AND message_id = ?", (conn_id, msg_id))
        await db_execute("DELETE FROM scheduled_deletes WHERE conn_id = ? AND message_id = ?", (conn_id, msg_id))

        if was_bot_del or not cfg["notify_deleted"]:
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
            await bot.send_message(
                chat_id=owner_id,
                text=(
                    f"🗑 <b>Сообщение удалено</b>\n"
                    f"💬 Чат: {escape_html(c_title)}\n"
                    f"👤 Кто: {escape_html(who)}\n"
                    f"📝 Текст: <code>{escape_html(text_info)}</code>"
                ),
                parse_mode="HTML"
            )
        except Exception as e:
            logging.error(f"Ошибка отправки лога удаления: {e}")


async def main():
    await restore_persisted_state()
    logging.info(f"Бот запущен... DATA_DIR={DATA_DIR}, DB_PATH={DB_PATH}")
    asyncio.create_task(autodelete_worker(bot))
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
