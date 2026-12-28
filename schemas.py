from typing import Optional
from pydantic import BaseModel, Field


class DeadlineTask(BaseModel):
    is_deadline: bool = Field(description="Есть ли в сообщении учебное задание или дедлайн")
    subject: Optional[str] = Field(default=None, description="Предмет или курс")
    summary: Optional[str] = Field(default=None, description="Краткая суть задания")
    due_date: Optional[str] = Field(
        default=None,
        description="Дата и время сдачи, если указаны или однозначно следуют из текста",
    )
    confidence: float = Field(ge=0.0, le=1.0, description="Уверенность в разборе от 0.0 до 1.0")
    missing_fields: list[str] = Field(
        default_factory=list,
        description="Какие обязательные поля отсутствуют: subject, summary, due_date",
    )
    fallback: bool = Field(default=False, description="True, если использован запасной разбор")
