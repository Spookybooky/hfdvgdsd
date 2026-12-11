import os
import asyncio
import logging
from aiogram import Bot, Dispatcher, Router
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

BOT_KEY = os.getenv("BOT_KEY")
if not BOT_KEY:
    raise ValueError("BOT_KEY не задан в переменных окружения!")

MAIN_BOT_URL = "https://t.me/Spookyhelperbot"

bot = Bot(token=BOT_KEY)
dp = Dispatcher()
router = Router()
dp.include_router(router)


def get_redirect_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤖 Перейти в @Spookyhelperbot", url=MAIN_BOT_URL)]
    ])


@router.message()
async def handle_any_message(message: Message):
    await message.answer(
        "Это не основной бот, основной бот:",
        reply_markup=get_redirect_keyboard()
    )


async def main():
    logging.info("Бот-заглушка запущен...")
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
