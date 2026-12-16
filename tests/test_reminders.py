from datetime import UTC, datetime, time, timedelta
from secrets import randbelow
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import Session, sessionmaker
from telebot.apihelper import ApiTelegramException

from app import reminders
from app.accounts import User
from app.database import Base, engine
from app.habits.models import Habit


@pytest.fixture
def create_session():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    yield sessionmaker(engine)
    engine.dispose()


def create_recipient(session, user_id, timezone):
    session.add(
        User(
            id=user_id,
            telegram_id=100 + user_id,
            password_hash="test",
            timezone=timezone,
            reminder_time=time(0),
        )
    )
    session.add(Habit(user_id=user_id, name="Чтение", target=2))
    session.commit()


def test_worker_uses_one_local_date_for_scheduling_and_habits(create_session):
    gateway = Mock()
    with create_session() as session:
        create_recipient(session, 1, "Asia/Kamchatka")
        # UTC evening falls on the following local calendar date
        scheduled = datetime(2025, 7, 3, 18, 0, tzinfo=UTC)
        reminders.send_daily_reminder(session, 1, gateway, scheduled)
        reminders.send_daily_reminder(session, 1, gateway, scheduled)
    gateway.send_message.assert_called_once()
    assert gateway.send_message.call_args.args == (101, "Пора отметить привычки.")


def test_one_invalid_timezone_does_not_stop_delivery_to_others(
    create_session, monkeypatch
):
    with create_session() as session:
        create_recipient(session, 1, "Unknown/OldZone")
        create_recipient(session, 2, "UTC")
    gateway = Mock()
    monkeypatch.setattr(reminders, "SessionFactory", create_session)
    reminders.run_delivery_cycle(gateway)
    gateway.send_message.assert_called_once()
    assert gateway.send_message.call_args.args[0] == 102


def test_telegram_retry_delay_survives_local_midnight(create_session):
    gateway = Mock()
    limited = ApiTelegramException(
        "sendMessage",
        None,
        {
            "error_code": 429,
            "description": "Too Many Requests",
            "parameters": {"retry_after": 600},
        },
    )
    gateway.send_message.side_effect = [limited, None]
    # Локальная полночь наступает через одну минуту после первой попытки
    first_attempt = datetime(2026, 1, 1, 20, 59, tzinfo=UTC)
    with create_session() as session:
        create_recipient(session, 1, "Europe/Moscow")
        reminders.send_daily_reminder(session, 1, gateway, first_attempt)
    with create_session() as session:
        reminders.send_daily_reminder(
            session, 1, gateway, first_attempt + timedelta(minutes=1)
        )
    assert gateway.send_message.call_count == 1
    with create_session() as session:
        reminders.send_daily_reminder(
            session, 1, gateway, first_attempt + timedelta(minutes=10)
        )
        reminders.send_daily_reminder(
            session, 1, gateway, first_attempt + timedelta(minutes=11)
        )
    assert gateway.send_message.call_count == 2


@pytest.mark.skipif(
    engine.dialect.name != "postgresql", reason="Проверка блокировки PostgreSQL"
)
def test_locked_recipient_does_not_hold_up_other_deliveries():
    gateway = Mock()
    telegram_id = 10**12 + randbelow(10**12)
    now = datetime.now(UTC)
    committed_user_ids = []
    try:
        with Session(engine) as session:
            users = [
                User(
                    telegram_id=telegram_id + offset,
                    password_hash="test",
                    reminder_time=time(0),
                )
                for offset in range(2)
            ]
            session.add_all(users)
            session.flush()
            user_ids = [user.id for user in users]
            session.add_all(
                [
                    Habit(user_id=user_id, name="Чтение", target=1)
                    for user_id in user_ids
                ]
            )
            session.commit()
            committed_user_ids = user_ids
        with Session(engine) as busy_session:
            busy_session.scalar(
                select(User).where(User.id == user_ids[0]).with_for_update()
            )
            with Session(engine) as worker:
                # Тайм-аут превращает ожидание чужой транзакции в быстрое падение теста
                worker.execute(text("SET LOCAL lock_timeout = '300ms'"))
                for user_id in user_ids:
                    reminders.send_daily_reminder(worker, user_id, gateway, now)
        gateway.send_message.assert_called_once()
        assert gateway.send_message.call_args.args[0] == telegram_id + 1
        with Session(engine) as worker:
            reminders.send_daily_reminder(worker, user_ids[0], gateway, now)
        assert gateway.send_message.call_count == 2
    finally:
        with Session(engine) as session:
            session.execute(delete(User).where(User.id.in_(committed_user_ids)))
            session.commit()


def test_expired_sender_cannot_overwrite_replacement(create_session):
    from requests import Timeout

    first = Mock()
    replacement = Mock()
    replacement.send_message.side_effect = Timeout()
    now = datetime(2026, 1, 1, 12, tzinfo=UTC)
    reclaimed = now + timedelta(seconds=reminders.CLAIM_SECONDS)
    with create_session() as worker:
        create_recipient(worker, 1, "UTC")

        def slow_send(*args, **kwargs):
            assert not worker.in_transaction()
            with create_session() as other:
                reminders.send_daily_reminder(other, 1, replacement, now)
                replacement.send_message.assert_not_called()
                reminders.send_daily_reminder(other, 1, replacement, reclaimed)

        first.send_message.side_effect = slow_send
        reminders.send_daily_reminder(worker, 1, first, now)
        delivery = worker.get(reminders.ReminderDelivery, (1, now.date()))
        assert not delivery.finished
        assert delivery.retry_after == int(reclaimed.timestamp()) + 300
        assert delivery.claim_id is None
        replacement.send_message.assert_called_once()


@pytest.mark.skipif(
    engine.dialect.name != "postgresql", reason="Проверка блокировки PostgreSQL"
)
def test_login_and_settings_succeed_while_telegram_request_is_in_flight():
    from app.auth import Credentials, login, register
    from app.habits.schemas import SettingsPatch
    from app.habits.service import edit_settings

    telegram_id = 10**12 + randbelow(10**12)
    credentials = Credentials(telegram_id=telegram_id, password="secure-123")
    now = datetime.now(UTC)
    gateway = Mock()
    registered_user_id = None
    try:
        with Session(engine) as setup:
            register(credentials, setup)
            user = setup.scalar(select(User).where(User.telegram_id == telegram_id))
            user_id = user.id
            registered_user_id = user_id
            user.reminder_time = time(0)
            setup.add(Habit(user_id=user_id, name="Чтение", target=1))
            setup.commit()

        with Session(engine) as worker:

            def change_account(*args, **kwargs):
                assert not worker.in_transaction()
                with Session(engine) as api:
                    api.execute(text("SET LOCAL lock_timeout = '500ms'"))
                    login(credentials, api)
                    api.execute(text("SET LOCAL lock_timeout = '500ms'"))
                    settings = edit_settings(
                        SettingsPatch(timezone="Europe/Moscow"),
                        api,
                        api.get(User, user_id),
                    )
                    assert settings["timezone"] == "Europe/Moscow"
                with Session(engine) as other:
                    duplicate = Mock()
                    reminders.send_daily_reminder(other, user_id, duplicate, now)
                    duplicate.send_message.assert_not_called()

            gateway.send_message.side_effect = change_account
            reminders.send_daily_reminder(worker, user_id, gateway, now)
        gateway.send_message.assert_called_once()
        assert "Чтение" in gateway.send_message.call_args.args[1]
    finally:
        with Session(engine) as cleanup:
            cleanup.execute(delete(User).where(User.id == registered_user_id))
            cleanup.commit()


def test_session_revoked_after_claim_hides_names(create_session):
    from sqlalchemy import event

    now = datetime.now(UTC)
    gateway = Mock()
    with create_session(expire_on_commit=False) as worker:
        create_recipient(worker, 1, "UTC")
        user = worker.get(User, 1)
        user.token_digest = "active"
        user.token_expires_at = int(now.timestamp()) + 600
        worker.commit()

        def revoke_after_claim(_):
            with create_session() as api:
                user = api.get(User, 1)
                user.token_digest = None
                user.token_expires_at = None
                api.commit()

        event.listen(worker, "after_commit", revoke_after_claim, once=True)
        reminders.send_daily_reminder(worker, 1, gateway, now)
    assert gateway.send_message.call_args.args == (101, "Пора отметить привычки.")


def test_deleted_habit_is_not_sent_after_claim(create_session):
    from sqlalchemy import event

    now = datetime.now(UTC)
    gateway = Mock()
    with create_session() as worker:
        create_recipient(worker, 1, "UTC")

        def remove_habit(_):
            with create_session() as api:
                api.execute(delete(Habit).where(Habit.user_id == 1))
                api.commit()

        event.listen(worker, "after_commit", remove_habit, once=True)
        reminders.send_daily_reminder(worker, 1, gateway, now)
    gateway.send_message.assert_not_called()
