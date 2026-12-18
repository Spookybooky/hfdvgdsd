import asyncio
import html
import logging
import random
from typing import Awaitable, Callable

from aiogram import Bot, Router
from aiogram.types import Message

utils_router = Router()

# Зависимости, которые передаются из основного бота при инициализации
_send_business_reply: Callable[[Message, str, str | None], Awaitable[Message]] | None = None
_edit_business_msg: Callable[[Bot, str, int, str, str | None], Awaitable[bool]] | None = None
_safe_delete_business_msg: Callable[[Bot, str, int], Awaitable[bool]] | None = None
_build_quote_image: Callable[[str, str, str | None], Awaitable[bytes | None]] | None = None
_render_quote_card_playwright: Callable[[str, str, str | None], Awaitable[bytes | None]] | None = None
_escape_html: Callable[[str], str] | None = None

_spam_tasks: dict[tuple[str, int], asyncio.Task] = {}

ANIMATIONS: dict[str, list[str]] = {
    "loading": [
        "⏳ Загрузка [■□□□□□□□□□] 10%",
        "⏳ Загрузка [■■■□□□□□□□] 30%",
        "⏳ Загрузка [■■■■■□□□□□] 50%",
        "⏳ Загрузка [■■■■■■■□□□] 70%",
        "⏳ Загрузка [■■■■■■■■■■] 100%",
        "✅ Готово!",
    ],
    "type": ["⌨️ .", "⌨️ ..", "⌨️ ...", "💬 Готово"],
    "matrix": [
        "🟩 01001011 11010010",
        "🟩 10110100 00101101",
        "🟩 Wake up, Neo...",
        "🟩 System unlocked.",
    ],
    "boom": ["💣 3...", "💣 2...", "💣 1...", "💥 БУМ!"],
    "hack": [
        "💻 Подключение к узлу...",
        "💻 Подбор ключей [███░░░]",
        "💻 Обход защиты [██████]",
        "🔓 Доступ получен.",
    ],
    "heart": ["🤍", "🩷", "❤️", "💖"],
    "fire": ["🕯️", "🔥", "🔥🔥", "🌋"],
    "ghost": ["👻 ...бу", "👻 появ...", "🌫️ исчез."],
    "party": ["🎉", "🎊🎉", "🥳🎊🎉"],
    "cyber": ["⚡ SYNC 01", "⚡ SYNC 02", "🦾 CYBER ONLINE"],
    "neon": ["🟣 NEON", "🔵 NEON", "🩷 NEON"],
    "glitch": ["▒░ GLITCH", "▓▒░ ERR_0x4F", "✨ RESTORED"],
    "rain": ["☁️", "🌦️", "🌧️", "🌈"],
    "rocket": ["🚀 3", "🚀 2", "🚀 1", "🚀💨 ПОЕХАЛИ"],
    "skull": ["💀 ...", "☠️ ...", "🪦 ..."],
}


def init_utils_module(
    *,
    send_business_reply,
    edit_business_msg,
    safe_delete_business_msg,
    build_quote_image=None,
    render_quote_card_playwright=None,
    escape_html=None,
    spam_tasks: dict[tuple[str, int], asyncio.Task] | None = None,
):
    global _send_business_reply, _edit_business_msg, _safe_delete_business_msg
    global _build_quote_image, _render_quote_card_playwright, _escape_html, _spam_tasks

    _send_business_reply = send_business_reply
    _edit_business_msg = edit_business_msg
    _safe_delete_business_msg = safe_delete_business_msg
    _build_quote_image = build_quote_image
    _render_quote_card_playwright = render_quote_card_playwright
    _escape_html = escape_html or html.escape
    if spam_tasks is not None:
        _spam_tasks = spam_tasks


def _extract_quote_payload(message: Message, raw_arg: str) -> tuple[str, str]:
    reply = message.reply_to_message
    if reply:
        author = "Собеседник"
        if reply.from_user:
            full_name = f"{reply.from_user.first_name or ''} {reply.from_user.last_name or ''}".strip()
            author = full_name or (reply.from_user.username or "Собеседник")
        quote_text = (reply.text or reply.caption or raw_arg).strip()
        return author, quote_text

    if "|" in raw_arg:
        author, quote_text = raw_arg.split("|", 1)
        return author.strip() or "Цитата", quote_text.strip()
    return "Цитата", raw_arg.strip()


async def _run_animation(bot: Bot, message: Message, conn_id: str, frames: list[str], delay: float = 0.45):
    if not _send_business_reply or not _edit_business_msg:
        return
    sent = await _send_business_reply(message, frames[0], None)
    for frame in frames[1:]:
        await asyncio.sleep(delay)
        try:
            await _edit_business_msg(bot, conn_id, sent.message_id, frame, None)
        except Exception as e:
            logging.debug(f"Не удалось обновить кадр анимации: {e}")
            break


async def _spam_loop(bot: Bot, conn_id: str, chat_id: int, text: str, count: int, delay: float):
    try:
        for _ in range(count):
            await bot.send_message(
                business_connection_id=conn_id,
                chat_id=chat_id,
                text=text,
            )
            await asyncio.sleep(delay)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logging.warning(f"Ошибка в .spam для чата {chat_id}: {e}")
    finally:
        _spam_tasks.pop((conn_id, chat_id), None)


async def handle_utils_command(
    message: Message,
    bot: Bot,
    *,
    conn_id: str,
    chat_id: int,
    text: str,
    text_lower: str,
) -> bool:
    """Возвращает True, если команда относится к «Утилитам и эффектам» (без .calc и .tr)."""
    esc = _escape_html or html.escape

    # --- Цитата / карточка (.q) ---
    if text_lower == ".q" or text_lower.startswith(".q "):
        raw_arg = text[2:].strip()
        author, quote_text = _extract_quote_payload(message, raw_arg)
        if not quote_text:
            if _send_business_reply:
                await _send_business_reply(
                    message,
                    "❌ Ответь на сообщение с <code>.q</code> или напиши <code>.q Автор | текст</code>.",
                    "HTML",
                )
            return True

        avatar_url: str | None = None
        if message.reply_to_message and message.reply_to_message.from_user:
            user = message.reply_to_message.from_user
            if user.username:
                avatar_url = f"https://t.me/i/userpic/320/{user.username}.jpg"

        img_bytes: bytes | None = None
        if _render_quote_card_playwright:
            try:
                img_bytes = await _render_quote_card_playwright(author, quote_text, avatar_url)
            except Exception as e:
                logging.warning(f"Playwright рендер .q не сработал: {e}")
        if img_bytes is None and _build_quote_image:
            try:
                img_bytes = await _build_quote_image(author, quote_text, avatar_url)
            except Exception as e:
                logging.warning(f"Fallback рендер .q не сработал: {e}")

        if img_bytes:
            from aiogram.types import BufferedInputFile

            await bot.send_photo(
                business_connection_id=conn_id,
                chat_id=chat_id,
                photo=BufferedInputFile(img_bytes, filename="quote.png"),
                reply_to_message_id=message.message_id,
            )
        elif _send_business_reply:
            await _send_business_reply(
                message,
                f"💬 <blockquote>{esc(quote_text)}</blockquote>\n— <b>{esc(author)}</b>",
                "HTML",
            )
        return True

    # --- Форматирование ссылки (.l) ---
    if text_lower.startswith(".l "):
        payload = text[3:].strip()
        if "|" in payload:
            label, url = [p.strip() for p in payload.split("|", 1)]
        else:
            parts = payload.split(maxsplit=1)
            if len(parts) < 2:
                if _send_business_reply:
                    await _send_business_reply(message, "❌ Формат: <code>.l текст | https://...</code>", "HTML")
                return True
            url, label = parts[0].strip(), parts[1].strip()
        if _send_business_reply:
            await _send_business_reply(message, f'<a href="{esc(url)}">{esc(label)}</a>', "HTML")
        return True

    # --- Тролль-эффект (.troll) ---
    if text_lower == ".troll" or text_lower.startswith(".troll "):
        target = text[6:].strip()
        phrases = [
            "Подожди, у меня сейчас 999 пинга...",
            "Сообщение доставлено, но собеседник в другом измерении.",
            "Ошибка 418: я чайник, а не чат.",
            "Автоответчик: я уже ушёл за хлебом.",
        ]
        line = random.choice(phrases)
        if target:
            line = f"{target}: {line}"
        if _send_business_reply:
            await _send_business_reply(message, esc(line), "HTML")
        return True

    # --- Спам / повтор (.spam / .stopspam) ---
    if text_lower == ".stopspam":
        task = _spam_tasks.pop((conn_id, chat_id), None)
        if task and not task.done():
            task.cancel()
            if _send_business_reply:
                await _send_business_reply(message, "🛑 Отправка остановлена.", None)
        elif _send_business_reply:
            await _send_business_reply(message, "ℹ️ Активной отправки в этом чате нет.", None)
        return True

    if text_lower.startswith(".spam "):
        # Формат: .spam <кол-во> <интервал_сек> <текст>
        parts = text.split(maxsplit=3)
        if len(parts) < 4 or not parts[1].isdigit():
            if _send_business_reply:
                await _send_business_reply(
                    message,
                    "❌ Формат: <code>.spam 5 1.0 текст</code> (макс. 20 сообщений)",
                    "HTML",
                )
            return True
        count = min(int(parts[1]), 20)
        try:
            delay = max(0.3, min(float(parts[2]), 10.0))
        except ValueError:
            delay = 1.0
        spam_text = parts[3].strip()
        if not spam_text:
            return True

        old = _spam_tasks.get((conn_id, chat_id))
        if old and not old.done():
            old.cancel()

        task = asyncio.create_task(_spam_loop(bot, conn_id, chat_id, spam_text, count, delay))
        _spam_tasks[(conn_id, chat_id)] = task
        return True

    # --- Анимации (.loading, .boom, .matrix и т.д.) ---
    cmd_name = text_lower.lstrip(".").split()[0] if text_lower.startswith(".") else ""
    if cmd_name in ANIMATIONS:
        await _run_animation(bot, message, conn_id, ANIMATIONS[cmd_name])
        return True

    return False
