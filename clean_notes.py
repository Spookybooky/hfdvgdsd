import asyncio
import logging
import time
from typing import Awaitable, Callable

from aiogram import Bot, Router
from aiogram.types import Message

clean_router = Router()

# Зависимости, которые передаются из основного бота при инициализации
_db_execute: Callable[..., Awaitable] | None = None
_db_fetchall: Callable[..., Awaitable[list]] | None = None
_db_fetchone: Callable[..., Awaitable] | None = None
_save_runtime_kv: Callable[[str, object], Awaitable] | None = None
_get_owner_id: Callable[[Bot, str], Awaitable[int | None]] | None = None
_safe_delete_business_msg: Callable[[Bot, str, int], Awaitable[bool]] | None = None
_send_business_reply: Callable[[Message, str, str | None], Awaitable[Message]] | None = None
_escape_html: Callable[[str], str] | None = None

_muted_chats: dict[int, bool] = {}
_bot_deleted_messages: dict[tuple[str, int], float] = {}
_cleanup_bot_tracked: Callable[[float | None], None] | None = None


def init_cleanup_module(
    *,
    db_execute,
    db_fetchall,
    db_fetchone,
    save_runtime_kv,
    get_owner_id=None,
    safe_delete_business_msg=None,
    send_business_reply=None,
    escape_html=None,
    muted_chats: dict[int, bool] | None = None,
    bot_deleted_messages: dict[tuple[str, int], float] | None = None,
    cleanup_bot_tracked=None,
):
    global _db_execute, _db_fetchall, _db_fetchone, _save_runtime_kv
    global _get_owner_id, _safe_delete_business_msg, _send_business_reply, _escape_html
    global _muted_chats, _bot_deleted_messages, _cleanup_bot_tracked

    _db_execute = db_execute
    _db_fetchall = db_fetchall
    _db_fetchone = db_fetchone
    _save_runtime_kv = save_runtime_kv
    _get_owner_id = get_owner_id
    _safe_delete_business_msg = safe_delete_business_msg
    _send_business_reply = send_business_reply
    _escape_html = escape_html
    if muted_chats is not None:
        _muted_chats = muted_chats
    if bot_deleted_messages is not None:
        _bot_deleted_messages = bot_deleted_messages
    _cleanup_bot_tracked = cleanup_bot_tracked


# --- Работа с БД: таймер автоудаления и заметки ---

async def get_chat_ttl(db_fetchone_or_chat_id, chat_id: int | None = None) -> int:
    if chat_id is None:
        fetcher = _db_fetchone
        target_chat_id = int(db_fetchone_or_chat_id)
    else:
        fetcher = db_fetchone_or_chat_id
        target_chat_id = int(chat_id)
    if fetcher is None:
        return 0
    row = await fetcher(
        "SELECT ttl_seconds FROM chat_autodelete WHERE chat_id = ?",
        (target_chat_id,)
    )
    return int(row[0]) if row else 0


async def set_chat_ttl(chat_id: int, ttl_seconds: int):
    await _db_execute(
        "INSERT INTO chat_autodelete (chat_id, ttl_seconds) VALUES (?, ?) "
        "ON CONFLICT(chat_id) DO UPDATE SET ttl_seconds = excluded.ttl_seconds",
        (chat_id, ttl_seconds)
    )


async def schedule_incoming_delete(conn_id: str, chat_id: int, message_id: int, delete_at: float):
    await _db_execute(
        "INSERT INTO scheduled_deletes (conn_id, chat_id, message_id, delete_at) VALUES (?, ?, ?, ?)",
        (conn_id, chat_id, message_id, delete_at)
    )


async def upsert_note(chat_id: int, name: str, content: str):
    await _db_execute(
        "INSERT INTO chat_notes (chat_id, name, content) VALUES (?, ?, ?) "
        "ON CONFLICT(chat_id, name) DO UPDATE SET content = excluded.content",
        (chat_id, name.lower(), content)
    )


async def get_note(chat_id: int, name: str) -> str | None:
    row = await _db_fetchone(
        "SELECT content FROM chat_notes WHERE chat_id = ? AND name = ?",
        (chat_id, name.lower())
    )
    return row[0] if row else None


async def delete_note(chat_id: int, name: str) -> bool:
    cur = await _db_execute(
        "DELETE FROM chat_notes WHERE chat_id = ? AND name = ?",
        (chat_id, name.lower())
    )
    return (cur.rowcount or 0) > 0


async def list_notes(db_fetchall_or_chat_id, chat_id: int | None = None) -> list[str]:
    if chat_id is None:
        fetcher = _db_fetchall
        target_chat_id = int(db_fetchall_or_chat_id)
    else:
        fetcher = db_fetchall_or_chat_id
        target_chat_id = int(chat_id)
    if fetcher is None:
        return []
    rows = await fetcher(
        "SELECT name FROM chat_notes WHERE chat_id = ? ORDER BY name ASC",
        (target_chat_id,)
    )
    return [r[0] for r in rows]


# --- Парсинг и форматирование длительности ---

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


# --- Фоновый воркер автоудаления ---

async def autodelete_worker(bot_instance: Bot):
    while True:
        await asyncio.sleep(5)
        try:
            now = time.time()
            if _cleanup_bot_tracked:
                _cleanup_bot_tracked(now)
            due_rows = await _db_fetchall(
                "SELECT id, conn_id, chat_id, message_id FROM scheduled_deletes WHERE delete_at <= ? LIMIT 100",
                (now,)
            )
            if due_rows:
                grouped: dict[tuple[str, int], list[int]] = {}
                ids_to_remove = []
                for row_id, conn_id, chat_id, msg_id in due_rows:
                    ids_to_remove.append(row_id)
                    grouped.setdefault((conn_id, chat_id), []).append(msg_id)

                for (conn_id, chat_id), msg_ids in grouped.items():
                    for i in range(0, len(msg_ids), 50):
                        chunk = msg_ids[i:i + 50]
                        for mid in chunk:
                            _bot_deleted_messages[(conn_id, int(mid))] = now
                        try:
                            await bot_instance.delete_business_messages(
                                business_connection_id=conn_id,
                                message_ids=chunk
                            )
                        except Exception as e:
                            logging.warning(f"Автоудаление не сработало для {chunk} в чате {chat_id}: {e}")

                placeholders = ",".join("?" for _ in ids_to_remove)
                await _db_execute(
                    f"DELETE FROM scheduled_deletes WHERE id IN ({placeholders})",
                    tuple(ids_to_remove)
                )

            cutoff = now - 7 * 86400
            await _db_execute("DELETE FROM cached_messages WHERE timestamp < ?", (cutoff,))
        except Exception as e:
            logging.error(f"Ошибка в фоновом воркере автоудаления: {e}")


# --- Обработчик команд категории «Очистка и заметки» ---

async def handle_cleanup_command(
    message: Message,
    bot: Bot,
    *,
    conn_id: str,
    owner_id: int,
    chat_id: int,
    text: str,
    text_lower: str,
    now_ts: float,
) -> bool:
    """Возвращает True, если команда относится к категории «Очистка и заметки» и обработана."""
    esc = _escape_html or (lambda s: s)

    if text_lower.startswith(".note "):
        parts = text.split(maxsplit=2)
        if len(parts) < 3:
            await _send_business_reply(message, "❌ Формат: <code>.note имя текст заметки</code>", "HTML")
            return True
        n_name, n_body = parts[1].strip().lower(), parts[2].strip()
        await upsert_note(chat_id, n_name, n_body)
        await _send_business_reply(message, f"📌 Заметка <code>{esc(n_name)}</code> сохранена.", "HTML")
        return True

    if text_lower.startswith(".get "):
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            await _send_business_reply(message, "❌ Формат: <code>.get имя</code>", "HTML")
            return True
        n_name = parts[1].strip().lower()
        content_note = await get_note(chat_id, n_name)
        if content_note is None:
            await _send_business_reply(message, f"⚠️ Заметка <code>{esc(n_name)}</code> не найдена.", "HTML")
        else:
            await _send_business_reply(message, f"📌 <b>{esc(n_name)}</b>:\n{esc(content_note)}", "HTML")
        return True

    if text_lower == ".notes":
        names = await list_notes(chat_id)
        if not names:
            await _send_business_reply(message, "📭 В этом чате пока нет заметок.", None)
        else:
            listed = "\n".join(f"• <code>{esc(n)}</code>" for n in names)
            await _send_business_reply(message, f"🗂 <b>Заметки чата:</b>\n{listed}", "HTML")
        return True

    if text_lower.startswith(".delnote "):
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            await _send_business_reply(message, "❌ Формат: <code>.delnote имя</code>", "HTML")
            return True
        n_name = parts[1].strip().lower()
        ok = await delete_note(chat_id, n_name)
        if ok:
            await _send_business_reply(message, f"🗑 Заметка <code>{esc(n_name)}</code> удалена.", "HTML")
        else:
            await _send_business_reply(message, f"⚠️ Заметка <code>{esc(n_name)}</code> не найдена.", "HTML")
        return True

    if text_lower.startswith(".autodel"):
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            cur_ttl = await get_chat_ttl(chat_id)
            await _send_business_reply(
                message,
                f"⏳ Текущий таймер автоудаления входящих: <b>{format_duration(cur_ttl)}</b>\n"
                f"Пример: <code>.autodel 1h</code>, <code>.autodel 1d</code>, <code>.autodel off</code>",
                "HTML"
            )
            return True
        seconds = parse_duration(parts[1])
        if seconds is None:
            await _send_business_reply(
                message,
                "❌ Неверный формат. Используй <code>10s</code>, <code>30m</code>, <code>1h</code>, <code>1d</code> или <code>off</code>.",
                "HTML"
            )
            return True
        await set_chat_ttl(chat_id, seconds)
        if seconds == 0:
            await _send_business_reply(message, "🗑 Автоудаление входящих сообщений в этом чате <b>выключено</b>.", "HTML")
        else:
            await _send_business_reply(
                message,
                f"⏳ Автоудаление входящих сообщений включено: через <b>{format_duration(seconds)}</b>.",
                "HTML"
            )
        return True

    if text_lower == ".clear_all":
        rows = await _db_fetchall(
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
                _bot_deleted_messages[(conn_id, int(mid))] = now_ts
            try:
                await bot.delete_business_messages(
                    business_connection_id=conn_id,
                    message_ids=chunk
                )
                deleted_ok += len(chunk)
            except Exception as e:
                logging.warning(f"Частичная ошибка при .clear_all в чате {chat_id}: {e}")

        await _db_execute("DELETE FROM cached_messages WHERE conn_id = ? AND chat_id = ?", (conn_id, chat_id))
        await _db_execute("DELETE FROM scheduled_deletes WHERE conn_id = ? AND chat_id = ?", (conn_id, chat_id))
        await _send_business_reply(
            message,
            f"🧹 История чата в кэше очищена, отправлен запрос на удаление {deleted_ok} сообщений.",
            "HTML"
        )
        return True

    if text_lower == ".mute":
        _muted_chats[chat_id] = True
        if _save_runtime_kv:
            await _save_runtime_kv("muted_chats", {str(k): v for k, v in _muted_chats.items()})
        await _send_business_reply(message, "🔇 Мут включён.", None)
        return True

    if text_lower == ".unmute":
        _muted_chats[chat_id] = False
        if _save_runtime_kv:
            await _save_runtime_kv("muted_chats", {str(k): v for k, v in _muted_chats.items()})
        await _send_business_reply(message, "🔊 Мут выключен.", None)
        return True

    return False


async def handle_clean_notes_command(
    *,
    message: Message,
    bot: Bot,
    conn_id: str,
    chat_id: int,
    text: str,
    text_lower: str,
    now_ts: float,
    db_execute=None,
    db_fetchall=None,
    db_fetchone=None,
    muted_chats: dict[int, bool] | None = None,
    bot_deleted_messages: dict[tuple[str, int], float] | None = None,
    save_runtime_kv=None,
    send_business_reply=None,
    escape_html=None,
    owner_id: int | None = None,
) -> bool:
    """Совместимость с вызовом из bot_restored.py."""
    if any(x is not None for x in (db_execute, db_fetchall, db_fetchone, save_runtime_kv, send_business_reply, escape_html)):
        init_cleanup_module(
            db_execute=db_execute or _db_execute,
            db_fetchall=db_fetchall or _db_fetchall,
            db_fetchone=db_fetchone or _db_fetchone,
            save_runtime_kv=save_runtime_kv or _save_runtime_kv,
            send_business_reply=send_business_reply or _send_business_reply,
            escape_html=escape_html or _escape_html,
            muted_chats=muted_chats if muted_chats is not None else _muted_chats,
            bot_deleted_messages=bot_deleted_messages if bot_deleted_messages is not None else _bot_deleted_messages,
            cleanup_bot_tracked=_cleanup_bot_tracked,
        )
    resolved_owner = owner_id if owner_id is not None else (message.from_user.id if message.from_user else 0)
    return await handle_cleanup_command(
        message,
        bot,
        conn_id=conn_id,
        owner_id=resolved_owner,
        chat_id=chat_id,
        text=text,
        text_lower=text_lower,
        now_ts=now_ts,
    )
