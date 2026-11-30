import re
from datetime import date as CalendarDate
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)


def validate_calendar_day(value: str) -> str:
    # Pydantic также принимает отметку времени Unix, хотя бот передаёт местную дату
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Укажите дату в формате ГГГГ-ММ-ДД")
    return value


HabitDay = Annotated[CalendarDate, BeforeValidator(validate_calendar_day)]
Name = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00]+$"
    ),
]
Target = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Patch(Input):
    @model_validator(mode="after")
    def require_values(self):
        if not self.model_fields_set or any(
            getattr(self, key) is None for key in self.model_fields_set
        ):
            raise ValueError(
                "Укажите хотя бы одно поле и заполните каждое переданное значение"
            )
        return self


class HabitCreate(Input):
    name: Name
    target: Target | None = None


class HabitPatch(Patch):
    name: Name | None = None
    target: Target | None = None


class MarkInput(Input):
    completed: StrictBool


class SettingsPatch(Patch):
    timezone: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    reminder_time: (
        Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")] | None
    ) = None
    default_target: Target | None = None

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value):
        if value is not None:
            try:
                ZoneInfo(value)
            except (ValueError, ZoneInfoNotFoundError) as exc:
                raise ValueError(
                    "Укажите часовой пояс IANA, например Europe/Moscow"
                ) from exc
        return value


class HabitStatus(BaseModel):
    id: int
    name: str
    target: int
    count: int
    completed: bool | None


class HabitList(BaseModel):
    date: CalendarDate
    habits: list[HabitStatus]


class ReminderSettings(BaseModel):
    timezone: str
    reminder_time: str
    default_target: int
