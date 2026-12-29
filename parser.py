import asyncio
import json
import logging
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from langchain_core.messages import HumanMessage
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

Правила классификации и извлечения полей:
1. is_deadline:
   - Ставь true, если в сообщении есть учебное задание, сдача, защита, лабораторная, презентация к сроку или прямое упоминание дедлайна — даже если нет точной даты или фраза звучит как просьба/напоминание в чате. В таком случае не отбрасывай задачу: укажи недостающие поля в missing_fields и понизь confidence.
   - Ставь false только если нет ни задания, ни дедлайна (обычная болтовня, реклама, вопрос «кто уже сдал?» без срока).

2. subject (название предмета):
   - ТОЛЬКО название учебной дисциплины или курса в именительном падеже (например: «Базы данных», «Алгоритмы», «Математический анализ», «ИвИИ»).
   - ЗАПРЕЩЕНО включать в subject тип работы или действия («лабораторная работа», «лаба», «практика», «курсовая», «контрольная», «домашнее задание», «дз», «презентация», «отчёт»). Всё это относится к summary.
   - Если предмет не указан или его нельзя однозначно понять, ставь null и добавляй "subject" в missing_fields.

3. summary (суть задания):
   - Краткое описание того, что нужно сделать и/или сдать (например: «Сдать лабораторную работу (архив с отчётом и скриптами в LMS)», «Разобрать графы», «Презентация по теме нейросетей»).
   - Не дублируй здесь просто название предмета.

4. due_date (дата и время дедлайна):
   - Строго в формате "YYYY-MM-DD HH:MM" (вычисленная относительно {now_str}) или null.
   - ЗАПРЕЩЕНО писать в due_date плейсхолдеры, угловые скобки (<...>), слова «ближайший», «позже», «уточню», названия дней недели или время без даты.
   - Корректно переводи 12-часовое время с указанием времени суток в 24-часовой формат: «11 вечера» -> 23:00, «10 вечера» -> 22:00, «9 утра» -> 09:00, «в 2 дня» -> 14:00.
   - Если дата понятна, но время не указано — подставляй 18:00.
   - Если дату нельзя вычислить в конкретный календарный день — ставь null и добавляй "due_date" в missing_fields.

5. Сомнения и неопределённость:
   - Если есть слова сомнения («кажется», «может», «уточню», «или ... или ...», «вроде»), всё равно оценивай задачу как дедлайн, но занижай confidence (<= 0.5).

6. Исправления пользователя:
   - Если в тексте есть строка «Исправление пользователя: ...», воспринимай её как обновление предыдущего черновика: меняй только те поля, которые пользователь явно исправил или дополнил, а остальные данные из исходного сообщения сохраняй.

Примеры:
- Вход: «Привет! Напоминаю, что лабораторную по базам данных нужно сдать до 5 января в 14:00. Загрузить архив с отчётом и скриптами в LMS.»
  Ответ: is_deadline=true, subject="Базы данных", summary="Сдать лабораторную работу (архив с отчётом и скриптами в LMS)", due_date="2027-01-05 14:00", missing_fields=[], confidence=0.95

- Вход: «Скиньте, пожалуйста, презентацию по теме нейросетей, а то дедлайн уже скоро.»
  Ответ: is_deadline=true, subject=null, summary="Презентация по теме нейросетей", due_date=null, missing_fields=["subject", "due_date"], confidence=0.35

- Вход: «Кажется, по физике или теормеху просили что-то доделать — может в понедельник, а может и позже, уточню у старосты.»
  Ответ: is_deadline=true, subject="Физика / Теормех", summary="Доделать задание", due_date=null, missing_fields=["due_date"], confidence=0.4

- Вход: «По алгоритмам разобрать графы к пятнице»
  Ответ: is_deadline=true, subject="Алгоритмы", summary="Разобрать графы", due_date="2027-01-01 18:00", missing_fields=[], confidence=0.9

- Вход: «По ИвИИ сдать отчёт 31 декабря в 11 вечера»
  Ответ: is_deadline=true, subject="ИвИИ", summary="Сдать отчёт", due_date="2026-12-31 23:00", missing_fields=[], confidence=0.95

- Вход: «Всем привет, кто-нибудь идёт сегодня в столовую?»
  Ответ: is_deadline=false, subject=null, summary=null, due_date=null, missing_fields=[], confidence=0.95
"""

USER_PROMPT = """Текст сообщения:
{text}
"""

JSON_ONLY_INSTRUCTION = (
    "Верни СТРОГО один валидный JSON-объект без markdown-блоков и пояснений "
    "с ключами: is_deadline (bool), subject (string|null), summary (string|null), "
    "due_date (string|null), missing_fields (list[string]), confidence (float). "
    "Если учебная дисциплина не указана или в тексте назван только тип работы "
    "(например, «лаба», «дз», «презентация», «отчёт»), ставь subject=null и добавляй "
    "\"subject\" в missing_fields."
)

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


JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S | re.I)


def _extract_json_payload(raw_text: str) -> dict | None:
    text = (raw_text or "").strip()
    if not text:
        return None

    fence_match = JSON_FENCE_RE.search(text)
    candidate = fence_match.group(1) if fence_match else text

    if not fence_match:
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end == -1 or end <= start:
            return None
        candidate = candidate[start : end + 1]

    try:
        data = json.loads(candidate)
    except json.JSONDecodeError:
        return None

    return data if isinstance(data, dict) else None


def _parse_plain_json_fallback(payload: dict) -> DeadlineTask | None:
    try:
        messages = prompt.format_messages(**payload)
        messages.append(HumanMessage(content=JSON_ONLY_INSTRUCTION))
        raw_response = _make_llm(0.0).invoke(messages)
        content = getattr(raw_response, "content", raw_response)
        if not isinstance(content, str):
            content = str(content or "")

        data = _extract_json_payload(content)
        if not data:
            return None

        if data.get("missing_fields") is None:
            data["missing_fields"] = []
        if data.get("confidence") is None:
            data["confidence"] = 0.5

        task = DeadlineTask.model_validate(data)
        task.fallback = False
        return task
    except Exception as exc:
        logger.warning("GigaChat plain JSON fallback failed: %s", exc)
        return None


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

    plain_result = _parse_plain_json_fallback(payload)
    if plain_result is not None:
        logger.info(
            "GigaChat parsed via plain JSON fallback: is_deadline=%s subject=%r "
            "summary=%r due_date=%r confidence=%.2f missing=%s",
            plain_result.is_deadline,
            plain_result.subject,
            plain_result.summary,
            plain_result.due_date,
            plain_result.confidence,
            plain_result.missing_fields,
        )
        return plain_result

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