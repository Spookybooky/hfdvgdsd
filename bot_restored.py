import asyncio
import hashlib
import json
import logging
import os
import random
import re
import time
from pathlib import Path
from typing import Any

import requests
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from dotenv import load_dotenv

from Minigams import games_router, handle_bs_dm_start, handle_game_text

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("spooky_bot")

# =====================================================================
# ПЕРЕМЕННЫЕ ОКРУЖЕНИЯ И ХРАНИЛИЩЕ (/app/data)
# =====================================================================
BOT_TOKEN = (os.getenv("BOT_TOKEN") or os.getenv("BOT_KEY") or "").strip()
AI_API_KEY = (os.getenv("AI_API_KEY") or os.getenv("GROQ_API_KEY") or "").strip()
OWNER_ID = int((os.getenv("OWNER_ID") or "0").strip() or "0")

DATA_DIR = Path("/app/data") if Path("/app/data").exists() or os.getenv("RAILWAY_VOLUME_MOUNT_PATH") else Path("data")
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    DATA_DIR = Path(".")

STATE_FILE = DATA_DIR / "bot_state.json"
QUOTE_CACHE_DIR = DATA_DIR / "quote_cache"
QUOTE_CACHE_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_STATE: dict[str, Any] = {
    "auto_reply_enabled": True,
    "auto_reply_text": "Сейчас отошёл от чата, отвечу чуть позже.",
    "troll_default_seconds": 30,
    "typing_anim_style": "smooth",  # smooth | wave | typewriter
    "user_access": {},       # str(user_id): {"days": int, "expires_at": float, "granted_by": int}
    "active_trolls": {},     # str(user_id): {"mode": str, "expires_at": float, "chat_id": int | None}
    "stats": {
        "quotes_generated": 0,
        "ai_requests": 0,
        "auto_replies_sent": 0,
    },
}


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return json.loads(json.dumps(DEFAULT_STATE))
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        merged = json.loads(json.dumps(DEFAULT_STATE))
        for k, v in raw.items():
            if isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k].update(v)
            else:
                merged[k] = v
        return merged
    except Exception as exc:
        logger.warning("Не удалось прочитать состояние: %s", exc)
        return json.loads(json.dumps(DEFAULT_STATE))


def save_state(state: dict[str, Any]) -> None:
    try:
        STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("Не удалось сохранить состояние: %s", exc)


STATE = load_state()

# Присутствие владельца в чатах: chat_id -> timestamp последней активности
owner_last_seen_chat: dict[int, float] = {}
owner_last_seen_global: float = 0.0
# Антиспам автоответчика: (chat_id, user_id) -> timestamp последнего автоответа
auto_reply_cooldown: dict[tuple[int, int], float] = {}

router = Router()


def is_owner(user_id: int | None) -> bool:
    if not user_id:
        return False
    if OWNER_ID:
        return user_id == OWNER_ID
    return True


def has_active_access(user_id: int | None) -> tuple[bool, int]:
    """Возвращает (есть_доступ, осталось_дней_округлённо)."""
    if not user_id:
        return False, 0
    if OWNER_ID and user_id == OWNER_ID:
        return True, 9999
    entry = STATE.get("user_access", {}).get(str(user_id))
    if not entry:
        return False, 0
    expires_at = float(entry.get("expires_at", 0))
    now = time.time()
    if expires_at <= now:
        return False, 0
    days_left = max(1, int((expires_at - now + 86399) // 86400))
    return True, days_left


def get_active_troll_mode(user_id: int | None, chat_id: int | None = None) -> str | None:
    if not user_id:
        return None
    trolls = STATE.get("active_trolls", {})
    entry = trolls.get(str(user_id))
    if not entry:
        return None
    now = time.time()
    if float(entry.get("expires_at", 0)) <= now:
        trolls.pop(str(user_id), None)
        save_state(STATE)
        return None
    target_chat = entry.get("chat_id")
    if target_chat is not None and chat_id is not None and int(target_chat) != int(chat_id):
        return None
    return str(entry.get("mode") or "")


# =====================================================================
# 1. ТРАНСФОРМАЦИЯ ТЕКСТА ДЛЯ .troll (1 РАЗ НА СООБЩЕНИЕ, БЕЗ ДОП. СЛОВ)
# =====================================================================
def transform_troll_text(text: str, mode: str) -> str:
    mode = (mode or "anime").lower().strip()
    words = text.split(" ")

    if mode == "anime":
        out_words = []
        for w in words:
            if not w:
                out_words.append(w)
                continue
            # Лёгкое заикание первого слога + мягкое растяжение гласной
            clean_alpha = re.sub(r"[^А-Яа-яЁёA-Za-z]", "", w)
            if len(clean_alpha) >= 3:
                prefix = clean_alpha[:2]
                stutter = f"{prefix}-{w}"
            else:
                stutter = w
            stutter = re.sub(
                r"([аеёиоуыэюяaeiouy])",
                lambda m: m.group(1) + m.group(1) if random.random() < 0.25 else m.group(1),
                stutter,
                count=1,
                flags=re.IGNORECASE,
            )
            out_words.append(stutter)
        return " ".join(out_words)

    if mode == "boomer":
        out_words = []
        for idx, w in enumerate(words):
            if not w:
                out_words.append(w)
                continue
            if idx > 0 and idx % 3 == 0:
                w = f"...{w}"
            if w.endswith((".", "!", "?")):
                w = w[:-1] + "..."
            out_words.append(w)
        result = " ".join(out_words)
        if not result.endswith("..."):
            result = f"{result}..."
        return result

    if mode == "caps":
        chars = []
        upper_toggle = True
        for ch in text:
            if ch.isalpha():
                chars.append(ch.upper() if upper_toggle else ch.lower())
                upper_toggle = not upper_toggle
            else:
                chars.append(ch)
        return "".join(chars)

    return text


# =====================================================================
# 2. ПЛАВНАЯ АНИМАЦИЯ НАБОРА ТЕКСТА (БЕЗ ПРОГЛАТЫВАНИЯ БУКВ)
# =====================================================================
async def animate_text_reply(message: Message, final_text: str, style: str = "smooth") -> None:
    if not final_text:
        return
    if len(final_text) < 12:
        await message.answer(final_text)
        return

    sent = await message.answer("✍️")
    total_len = len(final_text)
    # Делим ровно на шаги по символам, чтобы ни одна буква не пропадала
    steps = min(14, max(5, total_len // 12))
    chunk_size = max(1, (total_len + steps - 1) // steps)

    prev_rendered = ""
    for pos in range(chunk_size, total_len + 1, chunk_size):
        part = final_text[:pos]
        if style == "wave":
            cursor = "🌊" if (pos // chunk_size) % 2 == 0 else "✨"
            rendered = f"{part}{cursor}"
        elif style == "typewriter":
            rendered = f"{part}▍"
        else:
            rendered = part

        if rendered != prev_rendered:
            try:
                await sent.edit_text(rendered)
                prev_rendered = rendered
            except Exception:
                pass
        await asyncio.sleep(0.14)

    if prev_rendered != final_text:
        try:
            await sent.edit_text(final_text)
        except Exception:
            pass


# =====================================================================
# 3. ГЕНЕРАЦИЯ ЦИТАТЫ/СТИКЕРА (.q) ПО ШАБЛОНУ + АНИМАЦИЯ ОЖИДАНИЯ
# =====================================================================
def _build_quote_svg(author: str, quote_text: str) -> bytes:
    safe_author = (
        author.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    words = quote_text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        candidate = f"{cur} {w}".strip()
        if len(candidate) <= 28:
            cur = candidate
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    lines = lines[:7]

    height = max(240, 120 + len(lines) * 42)
    tspans = []
    start_y = 105
    for i, line in enumerate(lines):
        esc = (
            line.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )
        tspans.append(f'<tspan x="44" dy="{0 if i == 0 else 42}">{esc}</tspan>')

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="512" height="{height}" viewBox="0 0 512 {height}">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#181824"/>
      <stop offset="100%" stop-color="#27243d"/>
    </linearGradient>
  </defs>
  <rect x="8" y="8" width="496" height="{height - 16}" rx="28" fill="url(#bg)" stroke="#7c5cff" stroke-width="3"/>
  <text x="44" y="54" fill="#b8a8ff" font-family="DejaVu Sans, Arial, sans-serif" font-size="22" font-weight="bold">{safe_author}</text>
  <text y="{start_y}" fill="#ffffff" font-family="DejaVu Sans, Arial, sans-serif" font-size="30">
    {"".join(tspans)}
  </text>
</svg>'''
    return svg.encode("utf-8")


async def _render_quote_image_bytes(author: str, quote_text: str) -> tuple[bytes, str]:
    cache_key = hashlib.sha256(f"{author}|{quote_text}".encode("utf-8")).hexdigest()
    cached_png = QUOTE_CACHE_DIR / f"{cache_key}.png"
    if cached_png.exists():
        return cached_png.read_bytes(), "quote.png"

    svg_bytes = _build_quote_svg(author, quote_text)

    # Пробуем быстрый рендер через headless браузер, если установлен; иначе отдаём SVG-карточку
    def _render_sync() -> tuple[bytes, str]:
        try:
            from playwright.sync_api import sync_playwright

            html_doc = (
                "<!doctype html><html><body style='margin:0;background:transparent;'>"
                f"{svg_bytes.decode('utf-8')}</body></html>"
            )
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
                page = browser.new_page(viewport={"width": 520, "height": 420}, device_scale_factor=2)
                page.set_content(html_doc, wait_until="domcontentloaded")
                png = page.locator("svg").screenshot(type="png")
                browser.close()
            return png, "quote.png"
        except Exception:
            return svg_bytes, "quote.svg"

    data, filename = await asyncio.to_thread(_render_sync)
    if filename == "quote.png":
        try:
            cached_png.write_bytes(data)
        except Exception:
            pass
    return data, filename


async def handle_quote_command(message: Message) -> None:
    target_msg = message.reply_to_message
    if target_msg and (target_msg.text or target_msg.caption):
        quote_text = (target_msg.text or target_msg.caption or "").strip()
        author = target_msg.from_user.full_name if target_msg.from_user else "Участник"
    else:
        raw = (message.text or "").strip()
        parts = raw.split(maxsplit=1)
        quote_text = parts[1].strip() if len(parts) > 1 else ""
        author = message.from_user.full_name if message.from_user else "Участник"

    if not quote_text:
        await message.answer("Ответь командой <code>.q</code> на сообщение или напиши <code>.q текст</code>.", parse_mode="HTML")
        return

    status_msg = await message.answer("🎨 Собираю карточку цитаты...")
    render_task = asyncio.create_task(_render_quote_image_bytes(author, quote_text))

    frames = [
        "🎨 Собираю карточку цитаты •",
        "🎨 Подбираю шрифт и рамку ••",
        "✨ Выравниваю строки •••",
    ]
    idx = 0
    while not render_task.done():
        try:
            await status_msg.edit_text(frames[idx % len(frames)])
        except Exception:
            pass
        idx += 1
        await asyncio.sleep(0.45)

    img_bytes, filename = await render_task
    STATE["stats"]["quotes_generated"] = int(STATE["stats"].get("quotes_generated", 0)) + 1
    save_state(STATE)

    try:
        await status_msg.delete()
    except Exception:
        pass

    await message.answer_document(
        BufferedInputFile(img_bytes, filename=filename),
        caption=f"💬 <b>{author}</b>",
        parse_mode="HTML",
    )


# =====================================================================
# 4. ЗАПРОС К GROQ (УВЕЛИЧЕННЫЙ ТАЙМАУТ + РАЗВЁРНУТЫЕ ЖИВЫЕ ОТВЕТЫ)
# =====================================================================
def _call_groq_sync(prompt: str) -> str:
    if not AI_API_KEY:
        return "Ключ AI_API_KEY сейчас не настроен в настройках сервиса."

    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {AI_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "llama-3.3-70b-versatile",
        "messages": [
            {
                "role": "system",
                "content": (
                    "Ты живой, разговорчивый собеседник в Telegram. "
                    "Отвечай по делу, естественно и развёрнуто (обычно 2–4 осмысленных предложения), "
                    "не отвечай одним словом вроде «Да», «Ок» или «Понял», если вопрос требует объяснения или мнения. "
                    "Никогда не упоминай внутренний код, библиотеки или системные настройки."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.75,
        "max_tokens": 500,
    }

    last_err: Exception | None = None
    for attempt in range(2):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=45)
            resp.raise_for_status()
            data = resp.json()
            content = (
                data.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
                .strip()
            )
            if not content:
                return "Пока не смог сформулировать ответ, попробуй переформулировать запрос."
            if len(content.split()) <= 1 and len(content) < 15:
                return f"{content} — уточни, что именно тебя интересует, и разберём подробнее."
            return content
        except Exception as exc:
            last_err = exc
            logger.warning("Попытка запроса к ИИ #%s не удалась: %s", attempt + 1, exc)
            time.sleep(1.0)

    return "Сервис ответов сейчас перегружен и не успел отдать ответ. Попробуй ещё раз через минуту."


async def ask_ai(prompt: str) -> str:
    STATE["stats"]["ai_requests"] = int(STATE["stats"].get("ai_requests", 0)) + 1
    save_state(STATE)
    return await asyncio.to_thread(_call_groq_sync, prompt)


# =====================================================================
# 5. КОМАНДЫ .roll, .choose, .l, .troll, .stats, .access
# =====================================================================
def _heart_frame(text: str) -> str:
    clean = text.strip()
    border = "💖" * min(14, max(4, len(clean) // 2 + 2))
    return f"{border}\n❤️ {clean} ❤️\n{border}"


async def handle_utility_and_admin_commands(message: Message) -> bool:
    text = (message.text or "").strip()
    lower = text.lower()
    uid = message.from_user.id if message.from_user else 0

    # .roll [макс]
    if lower == ".roll" or lower.startswith(".roll "):
        parts = text.split(maxsplit=1)
        max_val = 100
        if len(parts) > 1:
            try:
                parsed = int(parts[1].strip())
                if 1 <= parsed <= 1_000_000_000:
                    max_val = parsed
            except ValueError:
                pass
        rolled = random.randint(1, max_val)
        await message.answer(f"🎲 Выпало число: <b>{rolled}</b> (от 1 до {max_val})", parse_mode="HTML")
        return True

    # .choose вариант1, вариант2, вариант3
    if lower.startswith(".choose "):
        raw_opts = text.split(maxsplit=1)[1]
        options = [opt.strip() for opt in raw_opts.split(",") if opt.strip()]
        if len(options) < 2:
            await message.answer("Укажи минимум два варианта через запятую: <code>.choose пицца, роллы</code>", parse_mode="HTML")
            return True
        picked = random.choice(options)
        await message.answer(f"🎯 Выбираю: <b>{picked}</b>", parse_mode="HTML")
        return True

    # .l [текст] — рамка из сердечек
    if lower.startswith(".l "):
        body = text.split(maxsplit=1)[1].strip()
        if body:
            await message.answer(_heart_frame(body))
        return True

    # .troll <mode> [секунды] — настройка стиля и длительности для пользователя по реплаю или по ID
    if lower.startswith(".troll"):
        if not is_owner(uid):
            return True
        tokens = text.split()
        if len(tokens) < 2:
            cur_sec = STATE.get("troll_default_seconds", 30)
            await message.answer(
                f"Использование: <code>.troll anime|boomer|caps [секунды]</code> (ответом на сообщение).\n"
                f"Текущая длительность по умолчанию: <b>{cur_sec} сек</b>.",
                parse_mode="HTML",
            )
            return True

        mode = tokens[1].lower()
        if mode in ("off", "stop"):
            target_uid = message.reply_to_message.from_user.id if (message.reply_to_message and message.reply_to_message.from_user) else None
            if target_uid and str(target_uid) in STATE.get("active_trolls", {}):
                STATE["active_trolls"].pop(str(target_uid), None)
                save_state(STATE)
                await message.answer("Режим изменённого стиля для пользователя отключён.")
            else:
                STATE["active_trolls"].clear()
                save_state(STATE)
                await message.answer("Все активные стили отключены.")
            return True

        if mode not in ("anime", "boomer", "caps"):
            await message.answer("Доступные стили: <code>anime</code>, <code>boomer</code>, <code>caps</code>, <code>off</code>.", parse_mode="HTML")
            return True

        seconds = int(STATE.get("troll_default_seconds", 30))
        if len(tokens) >= 3:
            try:
                sec_val = int(tokens[2])
                if sec_val >= 5:
                    seconds = sec_val
            except ValueError:
                pass

        # Если есть текст прямо в команде (например ".troll anime привет"), преобразуем сразу
        inline_sample = " ".join(tokens[2:]) if (len(tokens) >= 3 and not tokens[2].isdigit()) else ""
        if inline_sample and not message.reply_to_message:
            await message.answer(transform_troll_text(inline_sample, mode))
            return True

        target_user = message.reply_to_message.from_user if message.reply_to_message else None
        if target_user:
            STATE["active_trolls"][str(target_user.id)] = {
                "mode": mode,
                "expires_at": time.time() + seconds,
                "chat_id": message.chat.id,
            }
            save_state(STATE)
            await message.answer(
                f"Стиль <b>{mode}</b> включён для <b>{target_user.full_name}</b> на <b>{seconds} сек</b>.",
                parse_mode="HTML",
            )
        else:
            STATE["troll_default_seconds"] = seconds
            save_state(STATE)
            await message.answer(
                f"Длительность по умолчанию для стиля <b>{mode}</b> установлена: <b>{seconds} сек</b>.\n"
                f"Ответь командой <code>.troll {mode} {seconds}</code> на сообщение пользователя, чтобы применить к нему.",
                parse_mode="HTML",
            )
        return True

    # .access <user_id> <days> — выдать или проверить доступ пользователя на N дней
    if lower.startswith(".access"):
        if not is_owner(uid):
            return True
        parts = text.split()
        if len(parts) < 3:
            await message.answer("Формат: <code>.access &lt;user_id&gt; &lt;дней&gt;</code>", parse_mode="HTML")
            return True
        try:
            target_id = int(parts[1])
            days = int(parts[2])
        except ValueError:
            await message.answer("ID и количество дней должны быть числами.")
            return True

        if days <= 0:
            STATE["user_access"].pop(str(target_id), None)
            save_state(STATE)
            await message.answer(f"Доступ для пользователя <code>{target_id}</code> снят.", parse_mode="HTML")
            return True

        expires_at = time.time() + days * 86400
        STATE["user_access"][str(target_id)] = {
            "days": days,
            "expires_at": expires_at,
            "granted_by": uid,
        }
        save_state(STATE)
        await message.answer(
            f"Доступ выдан пользователю <code>{target_id}</code> на <b>{days} дн.</b>",
            parse_mode="HTML",
        )
        return True

    # .stats — без упоминания технических инструментов/кода
    if lower == ".stats":
        st = STATE.get("stats", {})
        active_users = sum(
            1 for _, v in STATE.get("user_access", {}).items()
            if float(v.get("expires_at", 0)) > time.time()
        )
        auto_st = "включён" if STATE.get("auto_reply_enabled", True) else "выключен"
        await message.answer(
            f"📊 <b>Статистика сервиса</b>\n\n"
            f"• Создано карточек цитат: <b>{st.get('quotes_generated', 0)}</b>\n"
            f"• Ответов помощника: <b>{st.get('ai_requests', 0)}</b>\n"
            f"• Автоответов отправлено: <b>{st.get('auto_replies_sent', 0)}</b>\n"
            f"• Активных подписок: <b>{active_users}</b>\n"
            f"• Автоответчик: <b>{auto_st}</b>",
            parse_mode="HTML",
        )
        return True

    # .q
    if lower == ".q" or lower.startswith(".q "):
        await handle_quote_command(message)
        return True

    return False


# =====================================================================
# 6. КОРРЕКТНЫЙ АВТООТВЕТЧИК (ТОЛЬКО КОГДА ВЛАДЕЛЕЦ РЕАЛЬНО НЕ В ЧАТЕ)
# =====================================================================
OWNER_AWAY_THRESHOLD_SEC = 45.0
AUTO_REPLY_COOLDOWN_SEC = 180.0


def _owner_is_away_from_chat(chat_id: int) -> bool:
    now = time.time()
    last_in_this_chat = owner_last_seen_chat.get(chat_id, 0.0)
    # Если владелец писал в этом чате меньше 45 секунд назад — он на месте, молчим
    if (now - last_in_this_chat) < OWNER_AWAY_THRESHOLD_SEC:
        return False

    # Если владелец активно пишет в других чатах в последние 20 сек, но не в этом — считаем что он в другом чате
    if (now - owner_last_seen_global) < 20.0 and (now - last_in_this_chat) >= 20.0:
        return True

    return (now - last_in_this_chat) >= OWNER_AWAY_THRESHOLD_SEC


async def _maybe_auto_reply(message: Message) -> None:
    if not STATE.get("auto_reply_enabled", True):
        return
    if not message.from_user or message.from_user.is_bot:
        return
    uid = message.from_user.id
    if OWNER_ID and uid == OWNER_ID:
        return
    if message.chat.type not in ("private", "group", "supergroup"):
        return

    chat_id = message.chat.id
    if not _owner_is_away_from_chat(chat_id):
        return

    key = (chat_id, uid)
    now = time.time()
    if now - auto_reply_cooldown.get(key, 0.0) < AUTO_REPLY_COOLDOWN_SEC:
        return

    auto_reply_cooldown[key] = now
    STATE["stats"]["auto_replies_sent"] = int(STATE["stats"].get("auto_replies_sent", 0)) + 1
    save_state(STATE)

    reply_text = str(STATE.get("auto_reply_text") or "Сейчас отошёл от чата, отвечу чуть позже.")
    await message.answer(reply_text)


# =====================================================================
# 7. ХЕНДЛЕРЫ AIOGRAM
# =====================================================================
@router.message(CommandStart())
async def cmd_start(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) > 1 and await handle_bs_dm_start(message, parts[1].strip()):
        return

    uid = message.from_user.id if message.from_user else 0
    ok, days_left = has_active_access(uid)
    access_line = f"Доступ активен: осталось ~{days_left} дн." if ok else "Базовый режим открыт."

    await message.answer(
        f"Привет! Я на связи.\n{access_line}\n\n"
        "Доступные команды:\n"
        "• <code>.q</code> — карточка-цитата\n"
        "• <code>.roll [макс]</code> — случайное число\n"
        "• <code>.choose а, б</code> — выбор варианта\n"
        "• <code>.l текст</code> — рамка из сердечек\n"
        "• Игры: <code>.x</code>, <code>.s</code>, <code>.w</code>, <code>.duel</code>, <code>.b</code>, <code>.rps</code>, <code>.or</code>",
        parse_mode="HTML",
    )


@router.message(Command("ai"))
async def cmd_ai(message: Message):
    query = (message.text or "").split(maxsplit=1)
    prompt = query[1].strip() if len(query) > 1 else ""
    if not prompt:
        await message.answer("Напиши вопрос после <code>/ai</code>.", parse_mode="HTML")
        return
    answer = await ask_ai(prompt)
    await animate_text_reply(message, answer, style=STATE.get("typing_anim_style", "smooth"))


@router.message(F.text)
async def on_text_message(message: Message):
    if not message.from_user:
        return
    uid = message.from_user.id
    chat_id = message.chat.id
    now = time.time()

    # Отмечаем активность владельца только при его реальных сообщениях (не от бота)
    if OWNER_ID and uid == OWNER_ID and not message.from_user.is_bot:
        owner_last_seen_chat[chat_id] = now
        owner_last_seen_global = now

    # Если для пользователя активен стиль .troll — преобразуем его текст 1 раз
    troll_mode = get_active_troll_mode(uid, chat_id)
    if troll_mode and not (message.text or "").startswith("."):
        transformed = transform_troll_text(message.text or "", troll_mode)
        if transformed and transformed != message.text:
            await message.answer(transformed)
            return

    if await handle_game_text(message, OWNER_ID):
        return

    if await handle_utility_and_admin_commands(message):
        return

    await _maybe_auto_reply(message)


@router.callback_query()
async def on_misc_callback(callback: CallbackQuery):
    await callback.answer()


async def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN / BOT_KEY в переменных окружения.")

    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(games_router)
    dp.include_router(router)

    logger.info("Бот запущен. Каталог данных: %s", DATA_DIR)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
