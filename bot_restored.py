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
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    BusinessConnection, BusinessMessagesDeleted, BufferedInputFile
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

AI_API_KEY = os.getenv("AI_API_KEY") or os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
AI_BASE_URL = os.getenv("AI_BASE_URL", "https://openrouter.ai/api/v1")
# Только быстрые модели без длинного reasoning-размышления
FAST_AI_MODELS = [
    os.getenv("AI_MODEL", "google/gemini-2.0-flash-lite-preview-02-05:free"),
    "google/gemma-3-27b-it:free",
    "meta-llama/llama-3.3-70b-instruct:free",
    "openrouter/free",
]
DB_PATH = os.getenv("DB_PATH", "secretary_bot.db")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
dp.include_router(games_router)
dp.include_router(router)


# --- SQLite база данных ---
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
            custom_prompt TEXT DEFAULT ''
        )
    """)
    try:
        cur.execute("ALTER TABLE user_settings ADD COLUMN custom_prompt TEXT DEFAULT ''")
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


PERSONAS = {
    "default": {
        "title": "🤖 Помощник создателя",
        "prompt": (
            "Ты ИИ-секретарь в личной переписке Telegram. Ты общаешься НЕ от лица владельца, а как его "
            "отдельный цифровой помощник, пока владелец отошёл или не в сети. Отвечай собеседнику коротко (1–2 предложения), "
            "спокойно, вежливо и по делу на русском языке. Не подыгрывай абсурдным, провокационным, незаконным или "
            "жёстким темам (насилие, рабство, угрозы, криминал) — на такое отвечай нейтрально и сдержанно, что передашь "
            "сообщение владельцу. Никогда не используй звёздочки ** или * для выделения текста, пиши чистым текстом."
        )
    },
    "anime": {
        "title": "🌸 Аниме",
        "prompt": (
            "Ты милый цифровой аниме-помощник владельца Telegram-аккаунта (не сам владелец). Отвечай собеседнику "
            "на русском языке коротко, с лёгкими эмодзи 🌸✨, вежливо и без подыгрывания токсичным, криминальным или "
            "неадекватным темам. Никогда не используй звёздочки ** или * в тексте."
        )
    },
    "strict": {
        "title": "⚖️ Строгий",
        "prompt": (
            "Ты официальный цифровой секретарь владельца аккаунта (не сам владелец). Отвечай собеседнику предельно "
            "кратко, сухо и формально на русском языке: владелец сейчас недоступен, сообщение зафиксировано. "
            "Никаких шуток, подыгрывания провокациям и никаких звёздочек ** или * в тексте."
        )
    },
    "musk": {
        "title": "🚀 Илон Маск",
        "prompt": (
            "Ты ИИ-ассистент владельца аккаунта в лёгком техно-стиле (не сам владелец). Отвечай собеседнику "
            "коротко, сдержанно и по делу на русском языке, без подыгрывания сомнительным темам и без звёздочек ** или *."
        )
    }
}

PERSONA_ORDER = ["default", "anime", "strict", "musk"]


# --- Состояния в памяти ---
muted_chats = {}
business_owners = {}
troll_mode = {}
calc_state = {}
ai_history = {}
last_owner_seen = {}
afk_notified_chats = {}
cached_fast_model: str | None = None


def clean_ai_text(raw: str) -> str:
    # Убираем markdown-звёздочки и решётки заголовков, чтобы в Telegram не торчали **слово**
    cleaned = re.sub(r"\*{1,3}([^*\n]+?)\*{1,3}", r"\1", raw)
    cleaned = cleaned.replace("**", "").replace("__", "")
    cleaned = re.sub(r"(?m)^#{1,4}\s+", "", cleaned)
    return cleaned.strip()


async def get_user_settings(owner_id: int) -> dict:
    row = await db_fetchone(
        "SELECT notify_deleted, notify_edited, ai_autoreply, ai_idle_sec, ai_persona, custom_prompt "
        "FROM user_settings WHERE owner_id = ?",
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
            "ai_persona": "default",
            "custom_prompt": ""
        }
    persona = row[4] if row[4] in PERSONAS else "default"
    return {
        "notify_deleted": bool(row[0]),
        "notify_edited": bool(row[1]),
        "ai_autoreply": bool(row[2]),
        "ai_idle_sec": int(row[3]),
        "ai_persona": persona,
        "custom_prompt": row[5] or ""
    }


async def update_user_setting(owner_id: int, field: str, value):
    await get_user_settings(owner_id)
    allowed = {"notify_deleted", "notify_edited", "ai_autoreply", "ai_idle_sec", "ai_persona", "custom_prompt"}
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


# --- Фоновая задача автоудаления ---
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


# --- Стикер-цитата (.q): Playwright основной, Pillow только если Chromium не найден ---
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
        logging.error("Пакет playwright не импортирован! Использую fallback.")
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


# --- Быстрый вызов нейросети (закреплённая быстрая модель + llmf без скачков) ---
def _call_llmf_sync(messages: list[dict]) -> str | None:
    if llmf is None:
        return None
    try:
        if hasattr(llmf, "chat"):
            res = llmf.chat(messages)
            if isinstance(res, str) and res.strip():
                return res.strip()
            if isinstance(res, dict):
                txt = res.get("content") or res.get("text") or res.get("response")
                if txt and str(txt).strip():
                    return str(txt).strip()
        if hasattr(llmf, "Client"):
            client = llmf.Client()
            if hasattr(client, "chat"):
                res = client.chat(messages)
                if isinstance(res, str) and res.strip():
                    return res.strip()
                if isinstance(res, dict):
                    txt = res.get("content") or res.get("text") or res.get("response")
                    if txt and str(txt).strip():
                        return str(txt).strip()
        if hasattr(llmf, "generate"):
            joined = "\n".join(f"{m['role']}: {m['content']}" for m in messages)
            res = llmf.generate(joined)
            if res and str(res).strip():
                return str(res).strip()
    except Exception as e:
        logging.warning(f"llmf не ответил: {e}")
    return None


async def generate_llm_response(messages: list[dict], max_tokens: int = 240) -> str | None:
    global cached_fast_model

    # 1. Сначала пробуем быструю закреплённую модель OpenRouter (если есть ключ)
    if AI_API_KEY:
        url = f"{AI_BASE_URL.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {AI_API_KEY}", "Content-Type": "application/json"}

        ordered_models = []
        if cached_fast_model:
            ordered_models.append(cached_fast_model)
        for m in FAST_AI_MODELS:
            if m and m not in ordered_models:
                ordered_models.append(m)

        timeout = aiohttp.ClientTimeout(total=9)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for model_name in ordered_models:
                payload = {
                    "model": model_name,
                    "messages": messages,
                    "max_tokens": max_tokens,
                    "temperature": 0.65,
                }
                try:
                    async with session.post(url, json=payload, headers=headers) as resp:
                        if resp.status != 200:
                            if cached_fast_model == model_name:
                                cached_fast_model = None
                            continue
                        data = await resp.json()
                        choices = data.get("choices") or []
                        if not choices:
                            continue
                        reply = (choices[0].get("message", {}).get("content") or "").strip()
                        if reply:
                            cached_fast_model = model_name
                            return clean_ai_text(reply)
                except Exception as e:
                    logging.warning(f"Таймаут/сбой быстрой модели {model_name}: {e}")
                    if cached_fast_model == model_name:
                        cached_fast_model = None
                    continue

    # 2. Если OpenRouter не настроен или недоступен — llmf
    if llmf is not None:
        llmf_ans = await asyncio.to_thread(_call_llmf_sync, messages)
        if llmf_ans:
            return clean_ai_text(llmf_ans)

    return None


async def ask_ai_reply(owner_id: int, chat_id: int, sender_tag: str, user_text: str) -> str | None:
    cfg = await get_user_settings(owner_id)
    persona_cfg = PERSONAS.get(cfg["ai_persona"], PERSONAS["default"])
    base_prompt = cfg["custom_prompt"].strip() if cfg["custom_prompt"].strip() else persona_cfg["prompt"]

    safety_guard = (
        "\n\nВАЖНЫЕ ПРАВИЛА:\n"
        "1. Ты отвечаешь СОБЕСЕДНИКУ в личном чате от имени ИИ-помощника владельца аккаунта (не пиши от лица самого владельца).\n"
        "2. Пиши без markdown-звёздочек (** или *).\n"
        "3. Соблюдай строгую адекватность и цензуру: не шути и не подыгрывай темам про рабство, насилие, "
        "оскорбления, незаконные действия — на такие сообщения отвечай нейтрально: «Владелец сейчас не в сети, я передам ему ваше сообщение»."
    )
    system_prompt = base_prompt + safety_guard

    hist = ai_history.setdefault(chat_id, [])
    user_entry = {"role": "user", "content": f"Собеседник ({sender_tag}) написал: {user_text}"}
    hist.append(user_entry)
    if len(hist) > 8:
        hist[:] = hist[-8:]

    messages = [{"role": "system", "content": system_prompt}] + hist
    reply = await generate_llm_response(messages, max_tokens=180)
    if reply:
        hist.append({"role": "assistant", "content": reply})
        return reply

    if hist and hist[-1] is user_entry:
        hist.pop()
    return None


async def ask_ai_direct(question: str) -> str | None:
    messages = [
        {
            "role": "system",
            "content": (
                "Ты умный и быстрый ИИ-помощник в Telegram. Отвечай чётко, понятно и по делу на русском языке. "
                "Никогда не используй звёздочки ** или * для оформления текста, пиши чистым текстом."
            )
        },
        {"role": "user", "content": question}
    ]
    return await generate_llm_response(messages, max_tokens=400)


# --- Меню и настройки ---
async def build_main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⚙️ Настройки", callback_data="open_settings")],
        [InlineKeyboardButton(text="📋 Все команды", callback_data="show_commands")]
    ])


async def build_settings_keyboard(owner_id: int) -> InlineKeyboardMarkup:
    cfg = await get_user_settings(owner_id)
    del_status = "🟢 ВКЛ" if cfg["notify_deleted"] else "🔴 ВЫКЛ"
    edit_status = "🟢 ВКЛ" if cfg["notify_edited"] else "🔴 ВЫКЛ"
    ai_status = "🟢 ВКЛ" if cfg["ai_autoreply"] else "🔴 ВЫКЛ"
    ai_ready = "" if (AI_API_KEY or llmf is not None) else " (нужен AI_API_KEY или llmf)"
    persona_title = PERSONAS[cfg["ai_persona"]]["title"]

    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🗑 Уведомления об удалении: {del_status}", callback_data="cfg_toggle_deleted")],
        [InlineKeyboardButton(text=f"✏️ Уведомления об изменении: {edit_status}", callback_data="cfg_toggle_edited")],
        [InlineKeyboardButton(text=f"🤖 ИИ-автоответчик: {ai_status}{ai_ready}", callback_data="cfg_toggle_ai")],
        [InlineKeyboardButton(text=f"🎭 Характер автоответчика: {persona_title}", callback_data="cfg_cycle_persona")],
        [InlineKeyboardButton(text=f"⏱ Задержка ИИ: {cfg['ai_idle_sec']} сек", callback_data="cfg_cycle_idle")],
        [InlineKeyboardButton(text="⬅️ Главное меню", callback_data="open_main_menu")]
    ])


def get_commands_text() -> str:
    return (
        "📋 <b>Список команд</b>\n\n"
        "<b>🤖 Нейросеть и автоответчик</b>\n"
        "├ <code>.ai [вопрос]</code> — спросить нейросеть прямо в чате\n"
        "├ <code>.autoreply on</code> / <code>off</code> — вкл/выкл ИИ-автоответчик в ЛС\n"
        "├ <code>.prompt [текст]</code> — свой промпт для автоответчика\n"
        "└ <code>.prompt reset</code> — сбросить промпт на стандартный\n\n"
        "<b>🗑 Автоудаление и очистка</b>\n"
        "├ <code>.autodel 1h</code> / <code>1d</code> / <code>30m</code> / <code>off</code>\n"
        "│  └ автоудаление входящих собеседника\n"
        "└ <code>.clear_all</code>\n"
        "   └ очистить кэш чата и удалить доступные сообщения\n\n"
        "<b>📌 Статус, заметки и поиск</b>\n"
        "├ <code>.afk [причина]</code> / <code>.unafk</code> — статус «Отошёл»\n"
        "├ <code>.note [имя] [текст]</code> — сохранить заметку\n"
        "├ <code>.get [имя]</code> / <code>.notes</code> / <code>.delnote [имя]</code>\n"
        "├ <code>.find [слово]</code> — поиск по кэшу чата\n"
        "├ <code>.stats</code> — статистика кэша и настроек чата\n"
        "└ <code>.roll [макс]</code> / <code>.choose a, b, c</code>\n\n"
        "<b>🛠 Утилиты и эффекты</b>\n"
        "├ <code>.calc</code> — инлайн-калькулятор\n"
        "├ <code>.q</code> — стикер-цитата через Playwright (в ответ на сообщение)\n"
        "├ <code>.l [текст]</code> — сердечко в квадрате\n"
        "├ <code>.spam [кол-во] [текст]</code> — отправка с прогресс-баром\n"
        "└ <code>.mute</code> / <code>.unmute</code> — мут чата\n\n"
        "<b>✨ Анимации текста</b>\n"
        "├ <code>.f [текст]</code> — плавный матричный набор\n"
        "├ <code>.hack [текст]</code> — расшифровка взлома со шкалой\n"
        "├ <code>.wave [текст]</code> — бегущая неоновая волна\n"
        "├ <code>.love [текст]</code> — превращение букв в сердца\n"
        "└ <code>.glitch [текст]</code> — кибер-сбой и стабилизация\n\n"
        "<b>🤡 Режим тролля (30 сек)</b>\n"
        "└ <code>.troll</code> [<code>anime</code> / <code>boomer</code> / <code>caps</code>]\n\n"
        "<b>🎮 Мини-игры (Minigams.py)</b>\n"
        "├ <code>.x</code> — крестики-нолики\n"
        "├ <code>.or</code> — орёл или решка\n"
        "├ <code>.s</code> — морской бой с расстановкой кораблей (5×5)\n"
        "├ <code>.w</code> / <code>.w stop</code> — полноценные слова\n"
        "├ <code>.b</code> — кости (до 3 побед)\n"
        "├ <code>.rps</code> — камень, ножницы, бумага\n"
        "└ <code>.duel</code> — ковбойская дуэль"
    )


@router.message(Command("start", "settings"))
async def cmd_start(message: Message):
    owner_id = message.from_user.id
    await get_user_settings(owner_id)
    if message.text and "settings" in message.text:
        await message.answer(
            "⚙️ <b>Настройки профиля и Секретаря</b>\n\nВыбери параметр:",
            reply_markup=await build_settings_keyboard(owner_id),
            parse_mode="HTML"
        )
    else:
        await message.answer(
            "👋 <b>Главное меню</b>\n\nУправляй настройками Секретаря и смотри список команд:",
            reply_markup=await build_main_menu_keyboard(),
            parse_mode="HTML"
        )


@router.callback_query(
    F.data.in_({"open_main_menu", "open_settings", "show_commands"})
    | F.data.startswith("cfg_")
)
async def handle_menu_and_settings(callback: CallbackQuery):
    owner_id = callback.from_user.id
    data = callback.data

    if data == "open_main_menu":
        await callback.message.edit_text(
            "👋 <b>Главное меню</b>\n\nВыбери нужный раздел:",
            reply_markup=await build_main_menu_keyboard(),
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
        if not AI_API_KEY and llmf is None and not cfg["ai_autoreply"]:
            await callback.answer("⚠️ Задай AI_API_KEY или установи llmf!", show_alert=True)
            return
        await update_user_setting(owner_id, "ai_autoreply", 0 if cfg["ai_autoreply"] else 1)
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


# --- Анимации текста ---
async def safe_edit_text(msg: Message, text: str, parse_mode: str | None = None):
    try:
        if parse_mode:
            await msg.edit_text(text, parse_mode=parse_mode)
        else:
            await msg.edit_text(text)
    except Exception as e:
        logging.debug(f"Пропуск edit_text: {e}")


def escape_html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


async def run_typing_animation(message: Message, mode: str, target_text: str):
    try:
        safe_target = escape_html(target_text)
        msg = await message.answer("✨ <i>Инициализация...</i>", parse_mode="HTML")
        await asyncio.sleep(0.35)

        if mode == "f":
            n = len(target_text)
            steps = min(n, 14)
            for s in range(1, steps + 1):
                cut = max(1, round(n * s / steps))
                part = escape_html(target_text[:cut])
                cursor = "█" if s % 2 == 1 else "▌"
                if cut < n:
                    await safe_edit_text(msg, f"⌨️ <code>{part}{cursor}</code>", parse_mode="HTML")
                    await asyncio.sleep(0.38)
            await safe_edit_text(msg, f"💬 <b>{safe_target}</b>", parse_mode="HTML")

        elif mode == "hack":
            cipher_chars = "01#$%&@*!?/\\=+<>~^"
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

    for step in range(1, 5):
        await asyncio.sleep(0.7)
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


# --- Безопасный инлайн-калькулятор ---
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
            reply_markup=await build_main_menu_keyboard()
        )
    except Exception as e:
        logging.warning(f"Не удалось отправить меню в ЛС: {e}")


# --- Главный обработчик бизнес-сообщений ---
@router.business_message()
async def handle_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return

    conn_id = message.business_connection_id
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return

    cfg = await get_user_settings(owner_id)
    chat_id = message.chat.id
    user_id = message.from_user.id if message.from_user else None
    user_name = message.from_user.full_name if message.from_user else "Юзер"
    sender_tag = f"@{message.from_user.username}" if (message.from_user and message.from_user.username) else user_name
    chat_title = message.chat.full_name or message.chat.title or str(chat_id)
    content = message.text or message.caption
    text = (message.text or "").strip()
    text_lower = text.lower()
    now_ts = time.time()

    # Отмечаем активность владельца ТОЛЬКО если это не служебная команда .afk
    if user_id == owner_id and not text_lower.startswith(".afk"):
        last_owner_seen[owner_id] = now_ts
        afk_cur = await get_afk_status(owner_id)
        if afk_cur["is_afk"]:
            away_sec = max(0, int(now_ts - afk_cur["since_ts"])) if afk_cur["since_ts"] else 0
            await set_afk_status(owner_id, False, "", 0.0)
            afk_notified_chats.clear()
            await message.answer(
                f"👋 С возвращением! Режим AFK выключен (был в отходе {format_duration(away_sec)}).",
                parse_mode="HTML"
            )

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

    # 2. Таймер автоудаления входящих сообщений собеседника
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
            asyncio.create_task(troll_edit_loop(bot, conn_id, chat_id, message.message_id, text, style))
            return

    # 4. Делегируем мини-игры в отдельный модуль Minigams.py
    if await handle_game_text(message, owner_id):
        return

    # 5. Команды владельца
    if user_id == owner_id:
        if text_lower == ".help":
            await message.answer(get_commands_text(), parse_mode="HTML")
            return

        elif text_lower.startswith(".ai "):
            question = text[4:].strip()
            if not question:
                await message.answer("❌ Напиши вопрос после команды: <code>.ai как работает квантовый компьютер?</code>", parse_mode="HTML")
                return
            wait_msg = await message.answer("🧠 <i>Думаю...</i>", parse_mode="HTML")
            answer = await ask_ai_direct(question)
            if answer:
                await safe_edit_text(
                    wait_msg,
                    f"🤖 <b>Ответ ИИ:</b>\n\n{escape_html(answer)}",
                    parse_mode="HTML"
                )
            else:
                await safe_edit_text(
                    wait_msg,
                    "⚠️ Нейросеть не ответила. Проверь <code>AI_API_KEY</code> или <code>llmf</code>.",
                    parse_mode="HTML"
                )
            return

        elif text_lower.startswith(".autoreply"):
            parts = text_lower.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else ""
            if arg in ("on", "вкл", "1"):
                await update_user_setting(owner_id, "ai_autoreply", 1)
                await message.answer("🤖 ИИ-автоответчик в ЛС <b>включён</b>.", parse_mode="HTML")
            elif arg in ("off", "выкл", "0"):
                await update_user_setting(owner_id, "ai_autoreply", 0)
                await message.answer("🔴 ИИ-автоответчик в ЛС <b>выключен</b>.", parse_mode="HTML")
            else:
                st = "включён 🟢" if cfg["ai_autoreply"] else "выключен 🔴"
                await message.answer(
                    f"🤖 Статус ИИ-автоответчика: <b>{st}</b>\n"
                    f"Управление: <code>.autoreply on</code> или <code>.autoreply off</code>",
                    parse_mode="HTML"
                )
            return

        elif text_lower.startswith(".prompt"):
            parts = text.split(maxsplit=1)
            arg = parts[1].strip() if len(parts) > 1 else ""
            if not arg:
                cur_p = cfg["custom_prompt"] or PERSONAS[cfg["ai_persona"]]["prompt"]
                await message.answer(
                    f"📝 <b>Текущий промпт автоответчика:</b>\n<code>{escape_html(cur_p)}</code>\n\n"
                    f"Изменить: <code>.prompt Ты помощник создателя...</code>\n"
                    f"Сбросить: <code>.prompt reset</code>",
                    parse_mode="HTML"
                )
            elif arg.lower() in ("reset", "сброс", "default"):
                await update_user_setting(owner_id, "custom_prompt", "")
                await message.answer("♻️ Промпт автоответчика сброшен на стандартный.", parse_mode="HTML")
            else:
                await update_user_setting(owner_id, "custom_prompt", arg)
                await message.answer(
                    f"✅ Новый промпт автоответчика сохранён:\n<code>{escape_html(arg)}</code>",
                    parse_mode="HTML"
                )
            return

        elif text_lower.startswith(".afk"):
            parts = text.split(maxsplit=1)
            reason = parts[1].strip() if len(parts) > 1 else ""
            await set_afk_status(owner_id, True, reason, now_ts)
            afk_notified_chats.clear()
            reason_line = f"\nПричина: <i>{escape_html(reason)}</i>" if reason else ""
            await message.answer(f"💤 Режим <b>AFK включён</b>.{reason_line}", parse_mode="HTML")
            return

        elif text_lower == ".unafk":
            await set_afk_status(owner_id, False, "", 0.0)
            afk_notified_chats.clear()
            await message.answer("✅ Режим <b>AFK выключен</b>.", parse_mode="HTML")
            return

        elif text_lower.startswith(".note "):
            parts = text.split(maxsplit=2)
            if len(parts) < 3:
                await message.answer("❌ Формат: <code>.note имя текст заметки</code>", parse_mode="HTML")
                return
            n_name, n_body = parts[1].strip().lower(), parts[2].strip()
            await upsert_note(chat_id, n_name, n_body)
            await message.answer(f"📌 Заметка <code>{escape_html(n_name)}</code> сохранена.", parse_mode="HTML")
            return

        elif text_lower.startswith(".get "):
            parts = text.split(maxsplit=1)
            if len(parts) < 2:
                await message.answer("❌ Формат: <code>.get имя</code>", parse_mode="HTML")
                return
            n_name = parts[1].strip().lower()
            content_note = await get_note(chat_id, n_name)
            if content_note is None:
                await message.answer(f"⚠️ Заметка <code>{escape_html(n_name)}</code> не найдена.", parse_mode="HTML")
            else:
                await message.answer(f"📌 <b>{escape_html(n_name)}</b>:\n{escape_html(content_note)}", parse_mode="HTML")
            return

        elif text_lower == ".notes":
            names = await list_notes(chat_id)
            if not names:
                await message.answer("📭 В этом чате пока нет заметок.")
            else:
                listed = "\n".join(f"• <code>{escape_html(n)}</code>" for n in names)
                await message.answer(f"🗂 <b>Заметки чата:</b>\n{listed}", parse_mode="HTML")
            return

        elif text_lower.startswith(".delnote "):
            parts = text.split(maxsplit=1)
            if len(parts) < 2:
                await message.answer("❌ Формат: <code>.delnote имя</code>", parse_mode="HTML")
                return
            n_name = parts[1].strip().lower()
            ok = await delete_note(chat_id, n_name)
            if ok:
                await message.answer(f"🗑 Заметка <code>{escape_html(n_name)}</code> удалена.", parse_mode="HTML")
            else:
                await message.answer(f"⚠️ Заметка <code>{escape_html(n_name)}</code> не найдена.", parse_mode="HTML")
            return

        elif text_lower.startswith(".find "):
            parts = text.split(maxsplit=1)
            query = parts[1].strip() if len(parts) > 1 else ""
            if not query:
                await message.answer("❌ Формат: <code>.find слово</code>", parse_mode="HTML")
                return
            rows = await db_fetchall(
                "SELECT user_name, text FROM cached_messages WHERE conn_id = ? AND chat_id = ? AND text LIKE ? ORDER BY timestamp DESC LIMIT 10",
                (conn_id, chat_id, f"%{query}%")
            )
            if not rows:
                await message.answer(f"🔎 По запросу «<code>{escape_html(query)}</code>» в кэше ничего не найдено.", parse_mode="HTML")
            else:
                lines = [f"🔎 <b>Найдено ({len(rows)}):</b>"]
                for r_user, r_txt in rows:
                    snippet = escape_html((r_txt or "").replace("\n", " ")[:90])
                    lines.append(f"• <b>{escape_html(r_user or 'Юзер')}</b>: <code>{snippet}</code>")
                await message.answer("\n".join(lines), parse_mode="HTML")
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
            pw_st = "готов" if async_playwright is not None else "не установлен"
            await message.answer(
                f"📊 <b>Статистика чата</b>\n"
                f"├ Сообщений в кэше: <b>{cached_cnt_row[0] if cached_cnt_row else 0}</b>\n"
                f"├ В очереди на автоудаление: <b>{sched_cnt_row[0] if sched_cnt_row else 0}</b>\n"
                f"├ Таймер автоудаления: <b>{format_duration(cur_ttl)}</b>\n"
                f"├ Заметок в чате: <b>{notes_cnt}</b>\n"
                f"├ Мут чата: <b>{muted_st}</b>\n"
                f"├ Playwright: <b>{pw_st}</b>\n"
                f"├ ИИ-автоответчик: <b>{ai_st}</b>\n"
                f"└ AFK: <b>{'вкл' if afk_st['is_afk'] else 'выкл'}</b>",
                parse_mode="HTML"
            )
            return

        elif text_lower.startswith(".roll"):
            parts = text.split(maxsplit=1)
            max_num = 100
            if len(parts) > 1 and parts[1].strip().isdigit():
                max_num = max(2, min(int(parts[1].strip()), 1_000_000))
            await message.answer(f"🎲 Выпало число: <b>{random.randint(1, max_num)}</b> (1–{max_num})", parse_mode="HTML")
            return

        elif text_lower.startswith(".choose "):
            raw_opts = text[8:].strip()
            options = [o.strip() for o in raw_opts.split(",") if o.strip()]
            if len(options) < 2:
                await message.answer("❌ Укажи минимум 2 варианта через запятую: <code>.choose пицца, бургер, суши</code>", parse_mode="HTML")
                return
            await message.answer(f"🎯 Выбираю: <b>{escape_html(random.choice(options))}</b>", parse_mode="HTML")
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
                    await bot.delete_business_messages(
                        business_connection_id=conn_id,
                        message_ids=chunk
                    )
                    deleted_ok += len(chunk)
                except Exception as e:
                    logging.warning(f"Частичная ошибка при .clear_all в чате {chat_id}: {e}")

            await db_execute("DELETE FROM cached_messages WHERE conn_id = ? AND chat_id = ?", (conn_id, chat_id))
            await db_execute("DELETE FROM scheduled_deletes WHERE conn_id = ? AND chat_id = ?", (conn_id, chat_id))
            await message.answer(
                f"🧹 История чата в кэше очищена, отправлен запрос на удаление {deleted_ok} сообщений.",
                parse_mode="HTML"
            )
            return

        elif text_lower == ".calc":
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            calc_state[chat_id] = {"expr": "", "owner_id": owner_id}
            await message.answer("🧮 <b>Калькулятор</b>\n<code>0</code>", reply_markup=build_calc_keyboard(), parse_mode="HTML")
            return

        elif text_lower == ".q":
            await safe_delete_business_msg(bot, conn_id, message.message_id)
            replied = message.reply_to_message
            if not replied:
                await message.answer("❌ Ответь командой <code>.q</code> на сообщение, чтобы сделать стикер.", parse_mode="HTML")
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

            webp_bytes = await render_quote_sticker(q_author, q_text, avatar_b64=avatar_b64)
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

            await safe_delete_business_msg(bot, conn_id, message.message_id)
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
            await safe_delete_business_msg(bot, conn_id, status_msg.message_id)
            return

        elif text_lower.startswith(".l "):
            heart_text = text[3:].strip()
            if heart_text:
                await safe_delete_business_msg(bot, conn_id, message.message_id)
                await message.answer(make_heart_text(heart_text))
            return

        for cmd_prefix, mode in [(".f ", "f"), (".hack ", "hack"), (".wave ", "wave"), (".love ", "love"), (".glitch ", "glitch")]:
            if text_lower.startswith(cmd_prefix):
                anim_text = text[len(cmd_prefix):].strip()
                if anim_text:
                    await safe_delete_business_msg(bot, conn_id, message.message_id)
                    asyncio.create_task(run_typing_animation(message, mode, anim_text))
                return

    # 6. Мут чужих сообщений
    if muted_chats.get(chat_id, False) and user_id != owner_id:
        await safe_delete_business_msg(bot, conn_id, message.message_id)
        return

    # 7. Уведомление об AFK (раз на чат до возвращения владельца)
    afk_st = await get_afk_status(owner_id)
    if user_id != owner_id and afk_st["is_afk"] and chat_id not in afk_notified_chats:
        afk_notified_chats[chat_id] = True
        away_sec = max(0, int(now_ts - afk_st["since_ts"])) if afk_st["since_ts"] else 0
        reason_part = f"\nПричина: <i>{escape_html(afk_st['reason'])}</i>" if afk_st["reason"] else ""
        await message.answer(
            f"💤 Владелец сейчас в AFK (уже {format_duration(away_sec)}).{reason_part}",
            parse_mode="HTML"
        )

    # 8. Автоответчик ИИ (работает И когда включён .afk, И когда владелец не писал дольше ai_idle_sec)
    if user_id != owner_id and text and cfg["ai_autoreply"]:
        idle = now_ts - last_owner_seen.get(owner_id, 0)
        if afk_st["is_afk"] or idle >= cfg["ai_idle_sec"]:
            ai_reply = await ask_ai_reply(owner_id, chat_id, sender_tag, text)
            if ai_reply:
                p_icon = PERSONAS[cfg["ai_persona"]]["title"].split()[0]
                await message.answer(f"{p_icon} {ai_reply}")


# --- Кнопки калькулятора ---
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


# --- Слежка за изменёнными сообщениями ---
@router.edited_business_message()
async def handle_edited_business_message(message: Message, bot: Bot):
    if not message.business_connection_id:
        return
    conn_id = message.business_connection_id
    owner_id = await get_owner_id(bot, conn_id)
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


# --- Слежка за удалёнными сообщениями ---
@router.deleted_business_messages()
async def handle_deleted_business_messages(event: BusinessMessagesDeleted, bot: Bot):
    if not event.business_connection_id:
        return
    conn_id = event.business_connection_id
    owner_id = await get_owner_id(bot, conn_id)
    if not owner_id:
        return

    cfg = await get_user_settings(owner_id)
    chat_obj = getattr(event, "chat", None)
    chat_title = (chat_obj.full_name or chat_obj.title or str(chat_obj.id)) if chat_obj else "Чат"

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


# --- Запуск ---
async def main():
    logging.info("Бот запущен...")
    asyncio.create_task(autodelete_worker(bot))
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
