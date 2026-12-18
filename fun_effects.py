import asyncio
import io
import logging
import os
import random
import re
import time
from pathlib import Path
from typing import Awaitable, Callable

from aiogram import Bot, Router
from aiogram.types import BufferedInputFile, Message
from PIL import Image, ImageDraw

fun_router = Router()

_db_fetchall: Callable[..., Awaitable[list]] | None = None
_save_runtime_kv: Callable[[str, object], Awaitable] | None = None
_mark_bot_touched: Callable[[str | None, int | None], None] | None = None
_safe_delete_business_msg: Callable[[Bot, str, int], Awaitable[bool]] | None = None
_safe_delete_own_msg: Callable[[Message | None], Awaitable[None]] | None = None
_safe_edit_text: Callable[[Message, str, str | None], Awaitable[None]] | None = None
_send_business_reply: Callable[[Message, str, str | None], Awaitable[Message]] | None = None
_escape_html: Callable[[str], str] | None = None

_quote_cache_dir: Path = Path("quote_cache")
_troll_mode: dict[int, dict] = {}
_poop_mode: dict[int, dict] = {}
_ebalka_tasks: dict[int, asyncio.Task] = {}
_ping_tasks: dict[int, asyncio.Task] = {}

TROLL_STYLES = ("anime", "boomer", "caps", "goblin", "drama")

HEART_VARIANTS = {
    "red": ("❤️", "🧡", "💛", "💚", "💙", "💜", "🩷", "🤍"),
    "pink": ("🩷", "💖", "💗", "💓", "💞", "💕", "💘", "🤍"),
    "blue": ("💙", "🩵", "🩶", "🤍", "💎", "🔹", "💠", "🫧"),
    "dark": ("🖤", "🩶", "🤍", "💜", "🥀", "🕯", "🌑", "♠️"),
    "gold": ("💛", "🧡", "🤎", "✨", "🌟", "💫", "👑", "🥂"),
}

_FONT_ALPHABETS = [
    ("АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯабвгдеёжзийклмнопрстуфхцчшщъыьэюя",
     "🇦🇧🇻🇬🇩🇪🇬🇯🇿🇮🇰🇱🇲🇳🇴🇵🇷🇸🇹🇺🇫🇭🇨🇨🇸🇸🇺🇺🇺🇪🇺🇦🇦🇧🇻🇬🇩🇪🇬🇯🇿🇮🇰🇱🇲🇳🇴🇵🇷🇸🇹🇺🇫🇭🇨🇨🇸🇸🇺🇺🇺🇪🇺🇦"),
]


def init_fun_module(
    *,
    db_fetchall=None,
    save_runtime_kv=None,
    mark_bot_touched=None,
    safe_delete_business_msg=None,
    safe_delete_own_msg=None,
    safe_edit_text=None,
    send_business_reply=None,
    escape_html=None,
    quote_cache_dir: Path | None = None,
    troll_mode: dict[int, dict] | None = None,
    poop_mode: dict[int, dict] | None = None,
    ebalka_tasks: dict[int, asyncio.Task] | None = None,
    ping_tasks: dict[int, asyncio.Task] | None = None,
):
    global _db_fetchall, _save_runtime_kv, _mark_bot_touched
    global _safe_delete_business_msg, _safe_delete_own_msg, _safe_edit_text, _send_business_reply, _escape_html
    global _quote_cache_dir, _troll_mode, _poop_mode, _ebalka_tasks, _ping_tasks

    if db_fetchall is not None:
        _db_fetchall = db_fetchall
    if save_runtime_kv is not None:
        _save_runtime_kv = save_runtime_kv
    if mark_bot_touched is not None:
        _mark_bot_touched = mark_bot_touched
    if safe_delete_business_msg is not None:
        _safe_delete_business_msg = safe_delete_business_msg
    if safe_delete_own_msg is not None:
        _safe_delete_own_msg = safe_delete_own_msg
    if safe_edit_text is not None:
        _safe_edit_text = safe_edit_text
    if send_business_reply is not None:
        _send_business_reply = send_business_reply
    if escape_html is not None:
        _escape_html = escape_html
    if quote_cache_dir is not None:
        _quote_cache_dir = Path(quote_cache_dir)
    if troll_mode is not None:
        _troll_mode = troll_mode
    if poop_mode is not None:
        _poop_mode = poop_mode
    if ebalka_tasks is not None:
        _ebalka_tasks = ebalka_tasks
    if ping_tasks is not None:
        _ping_tasks = ping_tasks


def transform_troll_text(text: str, style: str) -> str:
    s = (text or "").strip()
    if not s:
        return s
    st = (style or "anime").lower()
    if st == "caps":
        return s.upper() + "!!!"
    if st == "boomer":
        return f"Ну вот раньше так не писали... {s} (с уважением, дед)"
    if st == "goblin":
        return f"хе-хе *шуршит монетками* {s.lower()}..."
    if st == "drama":
        return f"О нет... как же так... «{s}»... разбито сердце 💔"
    return f"ня~ {s} ✨"


async def apply_troll_once(
    bot: Bot,
    conn_id: str,
    chat_id: int,
    message_id: int,
    text: str,
    style: str,
):
    new_txt = transform_troll_text(text, style)
    if not new_txt or new_txt == text:
        return
    if _mark_bot_touched:
        _mark_bot_touched(conn_id, message_id)
    try:
        await bot.edit_business_message_text(
            business_connection_id=conn_id,
            chat_id=chat_id,
            message_id=message_id,
            text=new_txt,
        )
    except Exception as e:
        logging.debug(f"apply_troll_once skipped: {e}")


async def safe_set_poop_reaction(bot: Bot, chat_id: int, message_id: int):
    try:
        from aiogram.types import ReactionTypeEmoji
        await bot.set_message_reaction(
            chat_id=chat_id,
            message_id=message_id,
            reaction=[ReactionTypeEmoji(emoji="💩")],
        )
    except Exception as e:
        logging.debug(f"safe_set_poop_reaction skipped: {e}")


def stylize_font(text: str, style_idx: int) -> str:
    if not text:
        return text
    leet_map = str.maketrans("аеиостуАЕИОСТУ", "431057431057")
    if style_idx % 2 == 1:
        return text.translate(leet_map)
    return " ".join(list(text))


async def handle_fun_effects_command(
    *,
    message: Message,
    bot: Bot,
    conn_id: str,
    owner_id: int,
    user_id: int | None = None,
    primary_admin_id: int | None = None,
    chat_id: int,
    text: str,
    text_lower: str,
    now_ts: float,
    quote_cache_dir: Path | None = None,
    troll_mode: dict[int, dict] | None = None,
    poop_mode: dict[int, dict] | None = None,
    ebalka_tasks: dict[int, asyncio.Task] | None = None,
    ping_tasks: dict[int, asyncio.Task] | None = None,
    db_fetchall=None,
    save_runtime_kv=None,
    mark_bot_touched=None,
    safe_delete_business_msg=None,
    safe_delete_own_msg=None,
    safe_edit_text=None,
    send_business_reply=None,
    escape_html=None,
) -> bool:
    init_fun_module(
        db_fetchall=db_fetchall,
        save_runtime_kv=save_runtime_kv,
        mark_bot_touched=mark_bot_touched,
        safe_delete_business_msg=safe_delete_business_msg,
        safe_delete_own_msg=safe_delete_own_msg,
        safe_edit_text=safe_edit_text,
        send_business_reply=send_business_reply,
        escape_html=escape_html,
        quote_cache_dir=quote_cache_dir,
        troll_mode=troll_mode,
        poop_mode=poop_mode,
        ebalka_tasks=ebalka_tasks,
        ping_tasks=ping_tasks,
    )

    esc = _escape_html or (lambda s: s)
    reply_fn = _send_business_reply

    if text_lower.startswith(".roll"):
        parts = text.split(maxsplit=1)
        max_val = 100
        if len(parts) > 1 and parts[1].strip().isdigit():
            max_val = max(1, min(1_000_000_000, int(parts[1].strip())))
        val = random.randint(1, max_val)
        if reply_fn:
            await reply_fn(message, f"🎲 Выпало: <b>{val}</b> (1–{max_val})", "HTML")
        return True

    if text_lower.startswith(".choose "):
        raw = text[8:].strip()
        items = [x.strip() for x in re.split(r"[,|/]+", raw) if x.strip()]
        if len(items) < 2:
            if reply_fn:
                await reply_fn(message, "❌ Укажи минимум 2 варианта через запятую.", None)
            return True
        pick = random.choice(items)
        if reply_fn:
            await reply_fn(message, f"🎯 Выбираю: <b>{esc(pick)}</b>", "HTML")
        return True

    if text_lower.startswith(".find "):
        query = text[6:].strip()
        if not query or _db_fetchall is None:
            return True
        rows = await _db_fetchall(
            "SELECT user_name, text FROM cached_messages WHERE conn_id = ? AND chat_id = ? AND text LIKE ? ORDER BY timestamp DESC LIMIT 10",
            (conn_id, chat_id, f"%{query}%"),
        )
        if not rows:
            if reply_fn:
                await reply_fn(message, f"🔎 По запросу <code>{esc(query)}</code> ничего не найдено.", "HTML")
            return True
        lines = [f"• <b>{esc(str(u or 'Юзер'))}</b>: {esc(str(t or '')[:120])}" for u, t in rows]
        if reply_fn:
            joined = chr(10).join(lines)
            await reply_fn(message, f"🔎 Найдено ({len(rows)}):{chr(10)}{joined}", "HTML")
        return True

    if text_lower == ".stats":
        cnt = 0
        if _db_fetchall is not None:
            rows = await _db_fetchall(
                "SELECT COUNT(*) FROM cached_messages WHERE conn_id = ? AND chat_id = ?",
                (conn_id, chat_id),
            )
            cnt = int(rows[0][0]) if rows else 0
        troll_on = chat_id in _troll_mode and float(_troll_mode[chat_id].get("expires", 0)) > now_ts
        poop_left = _poop_mode.get(chat_id, {}).get("left", 0)
        if reply_fn:
            nl = chr(10)
            await reply_fn(
                message,
                f"📊 <b>Статистика чата</b>{nl}"
                f"• Сообщений в кэше: <b>{cnt}</b>{nl}"
                f"• Троллинг: <b>{'вкл' if troll_on else 'выкл'}</b>{nl}"
                f"• Реакций 💩 осталось: <b>{poop_left}</b>",
                "HTML",
            )
        return True

    if text_lower.startswith(".troll"):
        parts = text.split()
        if len(parts) > 1 and parts[1].lower() in ("off", "stop", "0"):
            _troll_mode.pop(chat_id, None)
            if _save_runtime_kv:
                await _save_runtime_kv("troll_mode", _troll_mode)
            if reply_fn:
                await reply_fn(message, "🛑 Троллинг в чате выключен.", None)
            return True
        style = parts[1].lower() if len(parts) > 1 and parts[1].lower() in TROLL_STYLES else "anime"
        _troll_mode[chat_id] = {"style": style, "expires": now_ts + 3600}
        if _save_runtime_kv:
            await _save_runtime_kv("troll_mode", _troll_mode)
        if reply_fn:
            await reply_fn(message, f"😈 Троллинг включён (стиль: <code>{style}</code>, 1 час).", "HTML")
        return True

    if text_lower.startswith(".poop"):
        parts = text.split()
        if len(parts) > 1 and parts[1].lower() in ("off", "stop", "0"):
            _poop_mode.pop(chat_id, None)
            if reply_fn:
                await reply_fn(message, "💩 Режим реакций выключен.", None)
            return True
        count = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 5
        _poop_mode[chat_id] = {"left": max(1, min(100, count)), "last_ts": now_ts}
        if reply_fn:
            await reply_fn(message, f"💩 Буду ставить реакцию на следующие {count} сообщений.", None)
        return True

    if text_lower.startswith(".font "):
        raw = text[6:].strip()
        if raw and reply_fn:
            await reply_fn(message, stylize_font(raw, int(now_ts) % 2), None)
        return True

    if text_lower.startswith(".q") and message.reply_to_message:
        src_msg = message.reply_to_message
        q_text = (src_msg.text or src_msg.caption or "Цитата").strip()
        q_author = src_msg.from_user.full_name if src_msg.from_user else "Участник"
        img = Image.new("RGB", (640, 220), (24, 24, 32))
        draw = ImageDraw.Draw(img)
        draw.text((28, 36), f"{q_author}:", fill=(160, 200, 255))
        draw.text((28, 84), q_text[:120], fill=(245, 245, 250))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        if _safe_delete_business_msg:
            await _safe_delete_business_msg(bot, conn_id, message.message_id)
        sent = await message.answer_photo(BufferedInputFile(buf.getvalue(), filename="quote.png"))
        if _mark_bot_touched:
            _mark_bot_touched(sent.business_connection_id, sent.message_id)
        return True

    return False
