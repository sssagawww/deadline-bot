import asyncio
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.prompts import ChatPromptTemplate
from langchain_gigachat import GigaChat

from config import GIGACHAT_CREDENTIALS, MODEL_NAME, TIMEZONE
from schemas import DeadlineTask

logger = logging.getLogger(__name__)

WEEKDAYS_RU = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)

SYSTEM_PROMPT = """Ты ассистент-планировщик учебных дедлайнов.
Текущее локальное время пользователя: {now_str} ({tz_name}).

Правила классификации:
1. Ставь is_deadline=true, если в сообщении есть учебное задание, сдача, защита, презентация к сроку или прямое упоминание дедлайна — даже если нет точной даты или фраза звучит как просьба/напоминание в чате. В таком случае не отбрасывай задачу: укажи missing_fields и понизь confidence.
2. Ставь is_deadline=false только если нет ни задания, ни дедлайна (обычная болтовня, реклама, вопрос «кто уже сдал?» без срока).
3. Если есть слова сомнения («кажется», «может», «уточню», «или ... или ...», «вроде»), всё равно оценивай дедлайн, но занижай confidence (<= 0.5).
4. Формат due_date: строго "YYYY-MM-DD HH:MM". Если дата понятна, но время не указано — подставляй 18:00. Если дату определить нельзя — null.

Примеры:
- Вход: «Скиньте, пожалуйста, презентацию по теме нейросетей, а то дедлайн уже скоро.»
  Ответ: is_deadline=true, subject=null, summary="Презентация по теме нейросетей", due_date=null, missing_fields=["subject", "due_date"], confidence=0.35
- Вход: «Кажется, по физике или теормеху просили что-то доделать — может в понедельник, а может и позже, уточню у старосты.»
  Ответ: is_deadline=true, subject="Физика / теормех", summary="Доделать задание", due_date="<ближайший понедельник> 18:00", missing_fields=[], confidence=0.4
- Вход: «По алгоритмам разобрать графы к пятнице»
  Ответ: is_deadline=true, subject="Алгоритмы", summary="Разобрать графы", due_date="<ближайшая пятница> 18:00", missing_fields=[], confidence=0.9
- Вход: «Всем привет, кто-нибудь идёт сегодня в столовую?»
  Ответ: is_deadline=false, subject=null, summary=null, due_date=null, missing_fields=[], confidence=0.95
"""

USER_PROMPT = """Текст сообщения:
{text}
"""

prompt = ChatPromptTemplate.from_messages(
    [
        ("system", SYSTEM_PROMPT),
        ("human", USER_PROMPT),
    ]
)


def _make_llm(temperature: float) -> GigaChat:
    return GigaChat(
        credentials=GIGACHAT_CREDENTIALS,
        model=MODEL_NAME,
        scope="GIGACHAT_API_PERS",
        verify_ssl_certs=False,
        temperature=temperature,
    )


def _parse_sync(text: str) -> DeadlineTask:
    now_dt = datetime.now(ZoneInfo(TIMEZONE))
    now_str = f"{now_dt:%Y-%m-%d %H:%M} ({WEEKDAYS_RU[now_dt.weekday()]})"
    payload = {"text": text, "now_str": now_str, "tz_name": TIMEZONE}

    attempts = [(0.2, 0.0), (0.0, 0.4), (0.0, 1.0)]
    for temp, delay in attempts:
        if delay:
            time.sleep(delay)
        try:
            chain = prompt | _make_llm(temp).with_structured_output(
                DeadlineTask, method="json_schema"
            )
            result = chain.invoke(payload)
            if isinstance(result, DeadlineTask):
                result.fallback = False
                logger.info(
                    "GigaChat parsed (temp=%.1f): is_deadline=%s subject=%r summary=%r "
                    "due_date=%r confidence=%.2f missing=%s",
                    temp,
                    result.is_deadline,
                    result.subject,
                    result.summary,
                    result.due_date,
                    result.confidence,
                    result.missing_fields,
                )
                return result
        except Exception as exc:
            logger.warning("GigaChat parse failed (temp=%.1f): %s", temp, exc)
            continue

    logger.error("GigaChat parse fallback for text: %r", text[:200])
    return DeadlineTask(
        is_deadline=False,
        summary=text[:200],
        confidence=0.0,
        missing_fields=["subject", "due_date"],
        fallback=True,
    )


async def parse_deadline(text: str) -> DeadlineTask:
    return await asyncio.to_thread(_parse_sync, text)