from datetime import datetime
from zoneinfo import ZoneInfo
from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from config import TIMEZONE
from storage import get_due_reminders, mark_reminded


async def check_and_send_reminders(bot: Bot) -> None:
    now_str = datetime.now(ZoneInfo(TIMEZONE)).strftime("%Y-%m-%d %H:%M")
    for task_id, chat_id, subject, summary, due_at in get_due_reminders(now_str):
        text = (
            f"⏰ Напоминание о дедлайне (через ~24 ч)\n"
            f"Предмет: {subject}\n"
            f"Задание: {summary}\n"
            f"Срок: {due_at}"
        )
        await bot.send_message(chat_id=chat_id, text=text)
        mark_reminded(task_id)


def create_scheduler(bot: Bot) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=ZoneInfo(TIMEZONE))
    scheduler.add_job(
        check_and_send_reminders,
        trigger="interval",
        minutes=1,
        args=[bot],
        id="deadline_reminders",
        replace_existing=True,
    )
    return scheduler
