import logging
import re
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import CONFIDENCE_THRESHOLD, TIMEZONE
from date_parser import parse_freeform_date
from parser import parse_deadline
from schemas import DeadlineTask
from storage import add_task, clear_tasks, delete_task, list_tasks, parse_due_date

router = Router()
logger = logging.getLogger(__name__)

UNCERTAINTY_RE = re.compile(
    r"\b(кажет\w*|может|наверн\w*|врод\w*|уточн\w*|примерн\w*|не\s+точн\w*|или\s+.+\s+или)\b",
    re.I,
)
PLACEHOLDER_DATE_RE = re.compile(r"[<>]|ближайш\w+|позже|неизвест\w+|следующ\w+", re.I)

FIELD_LABELS_RU = {
    "subject": "предмет",
    "summary": "суть задания",
    "due_date": "дата и время",
}

WORK_TYPE_SUBJECT_RE = re.compile(
    r"^(лаб\w*|лабораторн\w*(\s+работ\w*)?|дз|домаш\w*(\s+задан\w*)?|домашк\w*|"
    r"практик\w*|курсов\w*|контрольн\w*|презентац\w*|отч[её]т\w*|реферат\w*|задани\w*)$",
    re.I,
)


class TaskStates(StatesGroup):
    waiting_missing = State()
    waiting_confirm = State()
    waiting_edit = State()


def _confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Сохранить", callback_data="task:save"),
                InlineKeyboardButton(text="✏️ Исправить", callback_data="task:edit"),
            ]
        ]
    )


def _format_card(task: DeadlineTask) -> str:
    return (
        f"Проверьте задачу (уверенность {task.confidence:.2f}):\n"
        f"• Предмет: {task.subject or '—'}\n"
        f"• Суть: {task.summary or '—'}\n"
        f"• Дедлайн: {task.due_date or '—'}"
    )


def _format_missing_message(missing: list[str]) -> str:
    labels = list(dict.fromkeys(FIELD_LABELS_RU.get(field, field) for field in missing))
    return (
        f"Не хватает данных ({', '.join(labels)}). "
        "Напишите недостающее одним сообщением (например: «Матан, 2026-12-30 18:00»)."
    )


def _sanitize_due_date(due_str: str | None) -> str | None:
    if not due_str:
        return None
    cleaned = due_str.strip()
    if not cleaned or PLACEHOLDER_DATE_RE.search(cleaned):
        return None
    return cleaned


def _sanitize_subject(subject: str | None) -> str | None:
    if not subject:
        return None
    cleaned = " ".join(subject.strip().split())
    if not cleaned or WORK_TYPE_SUBJECT_RE.match(cleaned):
        return None
    return cleaned


def _to_local_str(dt) -> str:
    local_dt = dt.astimezone(ZoneInfo(TIMEZONE)) if getattr(dt, "tzinfo", None) is not None else dt
    return local_dt.strftime("%Y-%m-%d %H:%M")


def _tasks_delete_kb(rows: list[tuple]) -> InlineKeyboardMarkup | None:
    buttons: list[InlineKeyboardButton] = []
    for task_id, _subject, _summary, _due_at, reminded in rows:
        label = f"🗑 #{task_id}" if not reminded else f"🗑 ✓#{task_id}"
        buttons.append(
            InlineKeyboardButton(
                text=label,
                callback_data=f"task:del:{task_id}",
            )
        )
    if not buttons:
        return None

    rows_kb = [buttons[i: i + 3] for i in range(0, len(buttons), 3)]
    return InlineKeyboardMarkup(inline_keyboard=rows_kb)


def _clear_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🗑 Да, очистить", callback_data="db:clear:yes"),
                InlineKeyboardButton(text="Отмена", callback_data="db:clear:no"),
            ]
        ]
    )


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer(
        "Привет! Перешлите сюда сообщение с домашкой или дедлайном — "
        "я извлеку предмет, суть, дату и поставлю напоминание за 24 часа.\n\n"
        "Доступные команды:\n"
        "/start — показать это сообщение и список команд\n"
        "/tasks — посмотреть список сохранённых дедлайнов\n"
        "/clear — очистить все ваши сохранённые дедлайны\n"
        "/cancel — отменить текущий черновик или уточнение"
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Текущий черновик отменён.")


@router.message(Command("tasks"))
async def cmd_tasks(message: Message) -> None:
    rows = list_tasks(message.chat.id)
    if not rows:
        await message.answer("Активных задач пока нет.")
        return

    lines = ["Ваши дедлайны:"]
    for task_id, subject, summary, due_at, reminded in rows:
        mark = " (напомнено)" if reminded else ""
        lines.append(f"#{task_id} · {due_at} · {subject}: {summary}{mark}")

    text = "\n".join(lines)[:4096]
    await message.answer(text, reply_markup=_tasks_delete_kb(rows))


@router.message(Command("clear"))
async def cmd_clear(message: Message) -> None:
    rows = list_tasks(message.chat.id)
    if not rows:
        await message.answer("Ваша база дедлайнов уже пуста.")
        return

    await message.answer(
        f"Удалить все ваши сохранённые дедлайны ({len(rows)} шт.)? Это действие нельзя отменить.",
        reply_markup=_clear_confirm_kb(),
    )


# Срабатывает, если бот ждёт недостающие поля черновика
@router.message(TaskStates.waiting_missing, F.text)
async def handle_missing_reply(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    draft_data = dict(data.get("draft") or {})
    reply_text = (message.text or "").strip()
    raw_base = data.get("raw_text", "")

    parsed_dt = parse_freeform_date(reply_text, timezone_name=TIMEZONE, default_hour=18)
    if (
            parsed_dt is not None
            and not _sanitize_due_date(draft_data.get("due_date"))
            and draft_data.get("subject")
            and draft_data.get("summary")
    ):
        draft_data["due_date"] = _to_local_str(parsed_dt)
        draft_data["missing_fields"] = [
            f for f in (draft_data.get("missing_fields") or []) if f != "due_date"
        ]
        task = DeadlineTask(**draft_data)
        updated_raw = f"{raw_base}\nУточнение: {reply_text}" if raw_base else reply_text
        await state.set_state(TaskStates.waiting_confirm)
        await state.update_data(raw_text=updated_raw, draft=task.model_dump())
        await message.answer(_format_card(task), reply_markup=_confirm_kb())
        return

    combined = f"{raw_base}\nУточнение: {reply_text}" if raw_base else reply_text
    await _process_text(message, state, combined, draft_data=draft_data)


# Срабатывает, когда пользователь нажал "Исправить"
@router.message(TaskStates.waiting_edit, F.text)
async def handle_edit_reply(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    reply_text = (message.text or "").strip()
    prev_draft = dict(data.get("draft") or {})
    raw_base = data.get("raw_text", "")

    combined = f"{raw_base}\nИсправление пользователя: {reply_text}" if raw_base else reply_text
    await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
    task = await parse_deadline(combined)

    if task.fallback:
        if prev_draft:
            fallback_task = DeadlineTask(**prev_draft)
            if not _sanitize_due_date(fallback_task.due_date):
                parsed_dt = parse_freeform_date(reply_text, timezone_name=TIMEZONE, default_hour=18)
                if parsed_dt is not None:
                    fallback_task.due_date = _to_local_str(parsed_dt)
                    fallback_task.missing_fields = [
                        f for f in (fallback_task.missing_fields or []) if f != "due_date"
                    ]
            await state.set_state(TaskStates.waiting_confirm)
            await state.update_data(raw_text=combined, draft=fallback_task.model_dump())
            await message.answer(
                "ИИ временно не ответил, оставил текущий черновик:\n" + _format_card(fallback_task),
                reply_markup=_confirm_kb(),
            )
            return
        await message.answer(
            "Не удалось разобрать сообщение (сбой ИИ/формата). Попробуйте ещё раз или /cancel."
        )
        return

    if not task.subject and prev_draft.get("subject"):
        task.subject = prev_draft["subject"]
    if not task.summary and prev_draft.get("summary"):
        task.summary = prev_draft["summary"]

    task.subject = _sanitize_subject(task.subject)
    if not task.subject:
        task.subject = _sanitize_subject(prev_draft.get("subject"))

    task.due_date = _sanitize_due_date(task.due_date)
    if not task.due_date and prev_draft.get("due_date"):
        task.due_date = _sanitize_due_date(prev_draft["due_date"])

    due_dt = parse_due_date(task.due_date, TIMEZONE)
    missing = [f for f in task.missing_fields if not (f == "due_date" and due_dt is not None)]
    if not task.subject:
        missing.append("subject")
    if not task.summary:
        missing.append("summary")
    if due_dt is None:
        missing.append("due_date")
    missing = list(dict.fromkeys(missing))

    await state.update_data(raw_text=combined, draft=task.model_dump())
    if missing:
        await state.set_state(TaskStates.waiting_missing)
        await message.answer(_format_missing_message(missing))
        return

    await state.set_state(TaskStates.waiting_confirm)
    await message.answer(_format_card(task), reply_markup=_confirm_kb())


@router.message(F.text | F.caption)
async def handle_forwarded_or_text(message: Message, state: FSMContext) -> None:
    raw_text = (message.text or message.caption or "").strip()
    if not raw_text:
        await message.answer("Не удалось прочитать текст сообщения.")
        return
    await _process_text(message, state, raw_text)


@router.message()
async def handle_unsupported(message: Message) -> None:
    await message.answer(
        "Этот формат пока не поддерживается. Перешлите текстовое сообщение или добавьте подпись."
    )


async def _process_text(
        message: Message,
        state: FSMContext,
        raw_text: str,
        draft_data: dict | None = None,
) -> None:
    await message.bot.send_chat_action(chat_id=message.chat.id, action="typing")
    task = await parse_deadline(raw_text)

    if task.fallback:
        logger.info("Decision chat=%s route=fallback", message.chat.id)
        if draft_data:
            fallback_task = DeadlineTask(**draft_data)
            if not _sanitize_due_date(fallback_task.due_date):
                parsed_dt = parse_freeform_date(raw_text, timezone_name=TIMEZONE, default_hour=18)
                if parsed_dt is not None:
                    fallback_task.due_date = _to_local_str(parsed_dt)
                    fallback_task.missing_fields = [
                        f for f in (fallback_task.missing_fields or []) if f != "due_date"
                    ]
            await state.set_state(TaskStates.waiting_confirm)
            await state.update_data(raw_text=raw_text, draft=fallback_task.model_dump())
            await message.answer(
                "ИИ временно не ответил, оставил текущий черновик:\n" + _format_card(fallback_task),
                reply_markup=_confirm_kb(),
            )
            return
        await message.answer(
            "Не удалось разобрать сообщение (сбой ИИ/формата). Попробуйте ещё раз или /cancel."
        )
        return

    if not task.is_deadline:
        logger.info("Decision chat=%s route=not_deadline conf=%.2f", message.chat.id, task.confidence)
        await message.answer(
            "Не похоже на задание с дедлайном. Перешлите другое сообщение или /cancel."
        )
        return

    if draft_data:
        if not task.subject and draft_data.get("subject"):
            task.subject = draft_data["subject"]
        if not task.summary and draft_data.get("summary"):
            task.summary = draft_data["summary"]

    task.subject = _sanitize_subject(task.subject)
    if draft_data and not task.subject:
        task.subject = _sanitize_subject(draft_data.get("subject"))

    task.due_date = _sanitize_due_date(task.due_date)
    due_dt = parse_due_date(task.due_date, TIMEZONE)
    if due_dt is None:
        fallback_dt = parse_freeform_date(raw_text, timezone_name=TIMEZONE, default_hour=18)
        if fallback_dt is not None:
            due_dt = parse_due_date(_to_local_str(fallback_dt), TIMEZONE)
            if due_dt is not None:
                task.due_date = due_dt.strftime("%Y-%m-%d %H:%M")
                task.missing_fields = [f for f in task.missing_fields if f != "due_date"]

    if UNCERTAINTY_RE.search(raw_text):
        task.confidence = min(task.confidence, 0.5)

    missing = [f for f in task.missing_fields if not (f == "due_date" and due_dt is not None)]
    if not task.subject:
        missing.append("subject")
    if not task.summary:
        missing.append("summary")
    if due_dt is None:
        missing.append("due_date")
    missing = list(dict.fromkeys(missing))

    logger.info(
        "Decision chat=%s due_dt=%s missing=%s conf=%.2f",
        message.chat.id,
        due_dt.strftime("%Y-%m-%d %H:%M") if due_dt else None,
        missing,
        task.confidence,
    )

    if missing:
        await state.set_state(TaskStates.waiting_missing)
        await state.update_data(raw_text=raw_text, draft=task.model_dump())
        await message.answer(_format_missing_message(missing))
        return

    if task.confidence < CONFIDENCE_THRESHOLD:
        await state.set_state(TaskStates.waiting_confirm)
        await state.update_data(raw_text=raw_text, draft=task.model_dump())
        await message.answer(_format_card(task), reply_markup=_confirm_kb())
        return

    task_id = add_task(message.chat.id, task.subject, task.summary, due_dt)
    await state.clear()
    await message.answer(
        f"Сохранено #{task_id}: {task.subject} — {task.summary}\n"
        f"Дедлайн: {due_dt:%Y-%m-%d %H:%M} (напомню за 24 часа)."
    )


@router.callback_query(TaskStates.waiting_confirm, F.data == "task:save")
async def cb_save_task(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    task = DeadlineTask(**data["draft"])
    cleaned_due = _sanitize_due_date(task.due_date)
    due_dt = parse_due_date(cleaned_due, TIMEZONE)
    if not callback.message or due_dt is None:
        await callback.answer("Ошибка данных задачи", show_alert=True)
        return

    task_id = add_task(
        callback.message.chat.id,
        task.subject or "Без предмета",
        task.summary or "Задание",
        due_dt,
    )
    await state.clear()
    await callback.message.edit_text(
        f"Сохранено #{task_id}: {task.subject} ({due_dt:%Y-%m-%d %H:%M})."
    )
    await callback.answer()


@router.callback_query(TaskStates.waiting_confirm, F.data == "task:edit")
async def cb_edit_task(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(TaskStates.waiting_edit)
    if callback.message:
        await callback.message.answer("Напишите, что нужно поправить (предмет, суть или дату).")
    await callback.answer()


@router.callback_query(F.data.startswith("task:del:"))
async def cb_delete_task(callback: CallbackQuery) -> None:
    if not callback.message or not callback.data:
        await callback.answer()
        return

    raw_id = callback.data.split(":")[-1]
    if not raw_id.isdigit():
        await callback.answer("Некорректный ID", show_alert=True)
        return

    task_id = int(raw_id)
    deleted = delete_task(callback.message.chat.id, task_id)
    if not deleted:
        await callback.answer("Задача уже удалена", show_alert=True)
        return

    rows = list_tasks(callback.message.chat.id)
    if not rows:
        await callback.message.edit_text("Активных задач пока нет.", reply_markup=None)
    else:
        lines = ["Ваши дедлайны:"]
        for r_id, subject, summary, due_at, reminded in rows:
            mark = " (напомнено)" if reminded else ""
            lines.append(f"#{r_id} · {due_at} · {subject}: {summary}{mark}")
        await callback.message.edit_text(
            "\n".join(lines)[:4096],
            reply_markup=_tasks_delete_kb(rows),
        )
    await callback.answer(f"Удалено #{task_id}")


@router.callback_query(F.data == "db:clear:yes")
async def cb_clear_yes(callback: CallbackQuery) -> None:
    if not callback.message:
        await callback.answer()
        return

    deleted_count = clear_tasks(callback.message.chat.id)
    await callback.message.edit_text(
        f"База очищена. Удалено дедлайнов: {deleted_count}.",
        reply_markup=None,
    )
    await callback.answer("Очищено")


@router.callback_query(F.data == "db:clear:no")
async def cb_clear_no(callback: CallbackQuery) -> None:
    if not callback.message:
        await callback.answer()
        return

    await callback.message.edit_text("Очистка отменена.", reply_markup=None)
    await callback.answer()
