import logging
import os
import time
from datetime import UTC, date, datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from requests import RequestException
from sqlalchemy import BigInteger, Date, ForeignKey, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column
from telebot import TeleBot, types
from telebot.apihelper import ApiException, ApiTelegramException

from app.accounts import User
from app.database import Base, SessionFactory
from app.habits.service import list_habit_rows

logger = logging.getLogger(__name__)

CLAIM_SECONDS = 120


class ReminderDelivery(Base):
    __tablename__ = "reminder_deliveries"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    retry_after: Mapped[int] = mapped_column(BigInteger, default=0)
    claim_id: Mapped[UUID | None] = mapped_column()
    finished: Mapped[bool] = mapped_column(default=False)


def list_pending_habits(session: Session, user: User, day: date) -> list[dict]:
    return [
        habit
        for habit in list_habit_rows(session, user, day)
        if habit["completed"] is None
    ]


def claim_delivery(
    session: Session, user_id: int, now: datetime
) -> tuple[date, UUID] | None:
    # Занятый профиль обработает владелец блокировки или следующий цикл
    user = session.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if user is None:
        return
    local_now = now.astimezone(ZoneInfo(user.timezone))
    if local_now.time() < user.reminder_time:
        return
    day = local_now.date()
    delivery = session.get(
        ReminderDelivery, (user.id, day), with_for_update=True, populate_existing=True
    )
    timestamp = int(now.timestamp())
    if delivery and delivery.finished:
        return
    # Срок Telegram действует и после смены локальной даты или часового пояса
    active_delay = select(ReminderDelivery.user_id).where(
        ReminderDelivery.user_id == user.id,
        ReminderDelivery.finished.is_(False),
        ReminderDelivery.retry_after > timestamp,
    )
    if session.scalar(select(active_delay.exists())):
        return
    pending = list_pending_habits(session, user, day)
    if not pending:
        return None
    if delivery is None:
        delivery = ReminderDelivery(user_id=user.id, day=day)
        session.add(delivery)
    # Поздний ответ по старой дате уже не должен менять срок следующей попытки
    session.execute(
        update(ReminderDelivery)
        .where(
            ReminderDelivery.user_id == user_id,
            ReminderDelivery.day != day,
            ReminderDelivery.claim_id.is_not(None),
        )
        .values(claim_id=None)
    )
    claim_id = uuid4()
    delivery.claim_id = claim_id
    delivery.retry_after = timestamp + CLAIM_SECONDS
    return day, claim_id


def build_reminder_payload(user: User, day: date, pending: list[dict], timestamp: int):
    keyboard = types.InlineKeyboardMarkup()
    message = "Пора отметить привычки."
    if user.token_digest and (user.token_expires_at or 0) > timestamp:
        lines = [message]
        for number, habit in enumerate(pending[:12], start=1):
            lines.append(f"{number}. {habit['name']}")
            prefix = f"mark:{habit['id']}:{day.isoformat()}:"
            keyboard.row(
                types.InlineKeyboardButton(
                    f"{number}. Выполнил", callback_data=prefix + "1"
                ),
                types.InlineKeyboardButton("Не выполнил", callback_data=prefix + "0"),
            )
        if len(pending) > 12:
            lines.append("Остальные привычки доступны в списке на сегодня.")
        message = "\n".join(lines)
    keyboard.add(types.InlineKeyboardButton("Сегодня", callback_data="today"))
    return user.telegram_id, message, keyboard


def send_daily_reminder(
    session: Session, user_id: int, bot: TeleBot, now: datetime
) -> None:
    started = time.monotonic()
    claim = claim_delivery(session, user_id, now)
    session.commit()
    if claim is None:
        return
    day, claim_id = claim
    owned = (
        ReminderDelivery.user_id == user_id,
        ReminderDelivery.day == day,
        ReminderDelivery.claim_id == claim_id,
    )
    # После фиксации задания профиль и серверный сеанс могли измениться
    user = session.scalar(
        select(User)
        .join(ReminderDelivery)
        .where(*owned)
        .execution_options(populate_existing=True)
    )
    timestamp = int(now.timestamp() + (time.monotonic() - started))
    payload = None
    if user is not None:
        local_now = datetime.fromtimestamp(timestamp, ZoneInfo(user.timezone))
        if local_now.date() == day and local_now.time() >= user.reminder_time:
            # Между резервированием и отправкой пользователь мог удалить привычку или отметить её
            pending = list_pending_habits(session, user, day)
            if pending:
                payload = build_reminder_payload(user, day, pending, timestamp)
    session.commit()

    finished = False
    retry_delay = 0
    if payload and time.monotonic() - started < CLAIM_SECONDS:
        chat_id, message, keyboard = payload
        try:
            bot.send_message(chat_id, message, reply_markup=keyboard, timeout=10)
        except ApiTelegramException as error:
            finished = error.error_code == 403
            parameters = error.result_json.get("parameters", {})
            retry_delay = max(300, parameters.get("retry_after", 0))
            logger.warning("Telegram reminder returned HTTP %s", error.error_code)
        except (ApiException, RequestException):
            retry_delay = 300
            logger.warning("Reminder delivery temporarily unavailable")
        else:
            finished = True
    retry_after = 0
    if retry_delay:
        retry_after = int(now.timestamp() + (time.monotonic() - started)) + retry_delay
    session.execute(
        update(ReminderDelivery)
        .where(*owned)
        .values(finished=finished, retry_after=retry_after, claim_id=None)
    )
    session.commit()


def run_delivery_cycle(bot: TeleBot) -> None:
    with SessionFactory() as session:
        user_ids = session.scalars(select(User.id)).all()
    for user_id in user_ids:
        try:
            with SessionFactory() as session:
                send_daily_reminder(session, user_id, bot, datetime.now(UTC))
        except (SQLAlchemyError, ZoneInfoNotFoundError, ValueError) as error:
            logger.warning("Recipient reminder failed (%s)", type(error).__name__)


def run_worker() -> None:
    bot = TeleBot(os.environ["TELEGRAM_BOT_TOKEN"], threaded=False)
    while True:
        try:
            run_delivery_cycle(bot)
        except SQLAlchemyError as error:
            logger.error("Reminder cycle failed (%s)", type(error).__name__)
        time.sleep(30)


if __name__ == "__main__":
    run_worker()
