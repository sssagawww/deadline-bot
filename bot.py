import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from config import BOT_TOKEN
from handlers import router
from scheduler import create_scheduler
from storage import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)


async def set_commands(bot: Bot) -> None:
    commands = [
        BotCommand(command="start", description="Запуск и список команд"),
        BotCommand(command="tasks", description="Список сохранённых дедлайнов"),
        BotCommand(command="clear", description="Очистить ваши дедлайны"),
        BotCommand(command="cancel", description="Отменить текущий черновик"),
    ]
    await bot.set_my_commands(commands)


async def main() -> None:
    init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(router)

    await set_commands(bot)

    scheduler = create_scheduler(bot)
    scheduler.start()

    try:
        await dp.start_polling(bot)
    finally:
        scheduler.shutdown(wait=False)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())