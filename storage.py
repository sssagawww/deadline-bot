import sqlite3
from datetime import datetime, timedelta
from typing import Optional

from config import DB_PATH, TIMEZONE
from date_parser import parse_freeform_date


# Создание таблицы (SQLite)
def init_db() -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                user_task_no INTEGER NOT NULL,
                subject TEXT NOT NULL,
                summary TEXT NOT NULL,
                due_at TEXT NOT NULL,
                remind_at TEXT NOT NULL,
                reminded INTEGER NOT NULL DEFAULT 0,
                UNIQUE(chat_id, user_task_no)
            )
            """
        )


def add_task(chat_id: int, subject: str, summary: str, due_at: datetime) -> int:
    remind_at = due_at - timedelta(hours=24)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT COALESCE(MAX(user_task_no), 0) FROM tasks WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        next_no = int(row[0]) + 1

        conn.execute(
            """
            INSERT INTO tasks (chat_id, user_task_no, subject, summary, due_at, remind_at, reminded)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (
                chat_id,
                next_no,
                subject,
                summary,
                due_at.strftime("%Y-%m-%d %H:%M"),
                remind_at.strftime("%Y-%m-%d %H:%M"),
            ),
        )
        conn.commit()
        return next_no


def list_tasks(chat_id: int) -> list[tuple]:
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute(
            """
            SELECT user_task_no, subject, summary, due_at, reminded
            FROM tasks
            WHERE chat_id = ?
            ORDER BY user_task_no ASC
            """,
            (chat_id,),
        ).fetchall()


def delete_task(chat_id: int, user_task_no: int) -> bool:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "DELETE FROM tasks WHERE chat_id = ? AND user_task_no = ?",
            (chat_id, user_task_no),
        )
        if cur.rowcount == 0:
            conn.commit()
            return False

        conn.execute(
            """
            UPDATE tasks
            SET user_task_no = user_task_no - 1
            WHERE chat_id = ? AND user_task_no > ?
            """,
            (chat_id, user_task_no),
        )
        conn.commit()
        return True


def get_due_reminders(now_str: str) -> list[tuple]:
    with sqlite3.connect(DB_PATH) as conn:
        return conn.execute(
            """
            SELECT id, chat_id, subject, summary, due_at
            FROM tasks
            WHERE reminded = 0 AND remind_at <= ?
            """,
            (now_str,),
        ).fetchall()


def mark_reminded(task_id: int) -> None:
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE tasks SET reminded = 1 WHERE id = ?", (task_id,))


def parse_due_date(due_str: Optional[str], timezone_name: str = TIMEZONE) -> Optional[datetime]:
    if not due_str:
        return None
    cleaned = due_str.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            if fmt == "%Y-%m-%d":
                dt = dt.replace(hour=18, minute=0)
            return dt
        except ValueError:
            continue

    dt_tz = parse_freeform_date(cleaned, timezone_name=timezone_name, default_hour=18)
    return dt_tz.replace(tzinfo=None) if dt_tz else None


def clear_tasks(chat_id: int) -> int:
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.execute(
            "DELETE FROM tasks WHERE chat_id = ?",
            (chat_id,),
        )
        conn.commit()
        return int(cur.rowcount)