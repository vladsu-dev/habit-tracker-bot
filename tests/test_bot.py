import json
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.bot_presenter import HabitPresenter, Input


def message(text, *, kind="private"):
    return SimpleNamespace(
        chat=SimpleNamespace(type=kind, id=19),
        from_user=SimpleNamespace(id=19),
        message_id=2,
        text=text,
    )


def setup(handler):
    bot = Mock()
    client = httpx.Client(base_url="http://api", transport=httpx.MockTransport(handler))
    return HabitPresenter(bot, client, "service-key"), bot


@pytest.mark.parametrize("action", ["register", "login"])
def test_password_flow(action):
    def handle(request):
        bot.delete_message.assert_called_once_with(19, 2)
        assert request.url.path == f"/auth/{action}"
        assert request.headers["X-Bot-Key"] == "service-key"
        assert json.loads(request.content) == {
            "telegram_id": 19,
            "password": "private-password",
        }
        return httpx.Response(200, json={"access_token": "secret-bearer"})

    tracker, bot = setup(handle)
    tracker.handle_action(19, action)
    assert "Telegram" in bot.send_message.call_args.args[1]
    tracker.handle_message(message("private-password", kind="group"))
    bot.delete_message.assert_not_called()
    tracker.handle_message(message("private-password"))
    assert tracker.get_token(19) == "secret-bearer"
    assert "private-password" not in str(bot.send_message.call_args_list)
    assert "secret-bearer" not in str(bot.send_message.call_args_list)


def test_password_expired_is_deleted_before_discarding():
    tracker, bot = setup(lambda _: pytest.fail("unexpected API request"))
    tracker.inputs[19] = Input("login", monotonic() - 1)
    tracker.handle_message(message("expired-password"))
    bot.delete_message.assert_called_once_with(19, 2)
    assert 19 not in tracker.inputs
    assert "expired-password" not in str(bot.send_message.call_args_list)


@pytest.mark.parametrize("mark,expected", [("0", False), ("1", True)])
def test_reminder_buttons_and_session_loss(mark, expected):
    requests = []

    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            assert request.headers["Authorization"] == "Bearer token"
            assert request.method == "PUT"
            assert request.url.path == "/habits/42/marks/2026-11-25"
            assert json.loads(request.content) == {"completed": expected}
            return httpx.Response(
                200,
                json={
                    "id": 42,
                    "name": "Разминка",
                    "count": 7 + int(expected),
                    "target": 8,
                    "completed": expected,
                },
            )
        return httpx.Response(401)

    tracker, bot = setup(handle)
    tracker.sessions[19] = ("token", monotonic() + 20)
    tracker.handle_action(19, f"mark:42:2026-11-25:{mark}")
    confirmation = bot.send_message.call_args.args[1]
    assert "Разминка" in confirmation
    assert f"{7 + int(expected)} из 8" in confirmation
    assert ("Цель достигнута" in confirmation) == expected
    tracker.handle_action(19, "today")
    assert not tracker.get_token(19)
    tracker.handle_action(19, "today")
    assert len(requests) == 2
    assert "Войдите" in bot.send_message.call_args.args[1]


def test_edit_target_and_logout():
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(204)

    tracker, _bot = setup(handle)
    tracker.sessions[19] = ("token", monotonic() + 60)
    tracker.handle_action(19, "edit:28")
    tracker.handle_message(message("  Прогулка  "))
    tracker.handle_message(message("0"))
    assert not requests
    tracker.handle_message(message("20"))
    assert requests[0].method == "PATCH"
    assert requests[0].url.path == "/habits/28"
    assert json.loads(requests[0].content) == {"name": "Прогулка", "target": 20}
    tracker.handle_action(19, "logout")
    assert requests[1].url.path == "/auth/logout"
    assert not tracker.get_token(19)


def test_default_goal_and_archive_are_accessible_from_menu():
    requests = []

    def handle(request):
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(201, json={})
        return httpx.Response(
            200,
            json={
                "date": "2026-11-25",
                "habits": [
                    {
                        "id": 28,
                        "name": "Прогулка",
                        "target": 21,
                        "count": 21,
                        "completed": None,
                    }
                ],
            },
        )

    tracker, bot = setup(handle)
    tracker.sessions[19] = ("token", monotonic() + 60)
    tracker.handle_action(19, "add")
    tracker.handle_message(message("Прогулка"))
    button = bot.send_message.call_args.kwargs["reply_markup"].keyboard[0][0]
    tracker.handle_action(19, button.callback_data)
    tracker.handle_action(19, button.callback_data)
    assert len(requests) == 1
    assert json.loads(requests[0].content) == {"name": "Прогулка"}
    tracker.handle_action(19, "all")
    assert requests[-1].url.params["include_completed"] == "true"
    card = bot.send_message.call_args_list[-2]
    actions = [
        button.callback_data
        for row in card.kwargs["reply_markup"].keyboard
        for button in row
    ]
    assert actions == ["rename:28", "goal:28", "delete:28"]


def test_settings_and_confirmed_deletion():
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path == "/settings":
            return httpx.Response(
                200,
                json={
                    "timezone": "UTC",
                    "reminder_time": "20:00",
                    "default_target": 21,
                },
            )
        return httpx.Response(204)

    tracker, bot = setup(handle)
    tracker.sessions[19] = ("token", monotonic() + 60)
    tracker.handle_action(19, "settings")
    assert "20:00" in bot.send_message.call_args.args[1]
    assert "21" in bot.send_message.call_args.args[1]
    for field, value in [("timezone", "Asia/Kamchatka"), ("reminder_time", "08:30")]:
        tracker.handle_action(19, field)
        tracker.handle_message(message(value))
        assert requests[-1].method == "PATCH"
        assert json.loads(requests[-1].content) == {field: value}
    tracker.handle_action(19, "default_target")
    tracker.handle_message(message("0"))
    assert len(requests) == 3
    tracker.handle_message(message("35"))
    assert json.loads(requests[-1].content) == {"default_target": 35}
    tracker.handle_action(19, "delete:28")
    assert len(requests) == 4
    button = bot.send_message.call_args.kwargs["reply_markup"].keyboard[0][0]
    tracker.handle_action(19, button.callback_data)
    assert requests[-1].method == "DELETE"
    assert requests[-1].url.path == "/habits/28"


@pytest.mark.parametrize("first_status", [204, 503])
def test_private_polling_entrypoint(monkeypatch, first_status):
    from app import bot as entrypoint

    telegram = Mock()
    build_bot = Mock(return_value=telegram)
    monkeypatch.setattr(entrypoint.telebot, "TeleBot", build_bot)
    monkeypatch.setattr(entrypoint.telebot.logger, "disabled", False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy")
    monkeypatch.setenv("BOT_SERVICE_KEY", "service")
    monkeypatch.setenv("API_URL", "http://api")
    attempts = []

    def reset(request):
        telegram.infinity_polling.assert_not_called()
        assert request.method == "POST"
        assert request.url.path == "/auth/reset-bot-sessions"
        assert request.headers["X-Bot-Key"] == "service"
        assert not request.content
        attempts.append(request)
        return httpx.Response(first_status if len(attempts) == 1 else 204)

    make_client = httpx.Client
    monkeypatch.setattr(
        entrypoint.httpx,
        "Client",
        lambda **kwargs: make_client(transport=httpx.MockTransport(reset), **kwargs),
    )
    if first_status != 204:
        with pytest.raises(httpx.HTTPStatusError):
            entrypoint.run_bot()
        telegram.infinity_polling.assert_not_called()
    entrypoint.run_bot()
    assert len(attempts) == (1 if first_status == 204 else 2)
    build_bot.assert_called_with("dummy", threaded=False)
    telegram.register_callback_query_handler.assert_called_once()
    telegram.register_message_handler.assert_called_once()
    telegram.infinity_polling.assert_called_once_with(
        skip_pending=False, allowed_updates=["message", "callback_query"]
    )


def test_cancelled_delete_button_stays_cancelled_when_prompt_reopens():
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(204)

    tracker, bot = setup(handle)
    tracker.sessions[19] = ("token", monotonic() + 60)
    tracker.handle_action(19, "delete:28")
    first_button = bot.send_message.call_args.kwargs["reply_markup"].keyboard[0][0]
    tracker.handle_action(19, "menu")
    tracker.handle_action(19, "delete:28")
    current_button = bot.send_message.call_args.kwargs["reply_markup"].keyboard[0][0]
    tracker.handle_action(19, first_button.callback_data)
    assert not requests
    tracker.handle_action(19, current_button.callback_data)
    tracker.handle_action(19, current_button.callback_data)
    assert [(request.method, request.url.path) for request in requests] == [
        ("DELETE", "/habits/28")
    ]


def test_logout_closes_session_even_after_edit_prompt_expires():
    def handle(request):
        assert request.url.path == "/auth/logout"
        return httpx.Response(204)

    tracker, _ = setup(handle)
    tracker.sessions[19] = ("token", monotonic() + 60)
    tracker.inputs[19] = Input("name", monotonic() - 1)
    tracker.handle_message(message("/logout"))
    assert tracker.get_token(19) is None


def test_create_reuses_form_key_when_first_response_is_lost():
    submitted = []

    def handle(request):
        submitted.append(request.headers.get("Idempotency-Key"))
        if len(submitted) == 1:
            raise httpx.ReadTimeout("test timeout", request=request)
        return httpx.Response(201, json={})

    tracker, _ = setup(handle)
    tracker.sessions[19] = ("token", monotonic() + 60)
    for _ in range(2):
        tracker.handle_action(19, "add")
        tracker.handle_message(message("Читать"))
        tracker.handle_message(message("3"))
        if len(submitted) == 1:
            tracker.handle_message(message("3"))
    assert submitted[0] and submitted[0] == submitted[1]
    assert submitted[2] != submitted[0]


def test_save_day_mark_even_if_callback_acknowledgement_times_out():
    from requests.exceptions import Timeout

    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "id": 28,
                "name": "Чтение",
                "target": 21,
                "count": 3,
                "completed": True,
            },
        )

    tracker, bot = setup(handle)
    tracker.sessions[19] = ("token", monotonic() + 60)
    bot.answer_callback_query.side_effect = Timeout()
    tracker.handle_callback(
        SimpleNamespace(
            id="callback",
            message=message(""),
            from_user=SimpleNamespace(id=19),
            data="mark:28:2026-11-26:1",
        )
    )
    assert [(request.method, request.url.path) for request in requests] == [
        ("PUT", "/habits/28/marks/2026-11-26")
    ]


@pytest.mark.parametrize("initial", ["login", "register"])
@pytest.mark.parametrize("command", ["/login", "/register", "/register@tracker_bot"])
def test_commands_restart_password_prompt(initial, command):
    tracker, bot = setup(lambda _: pytest.fail("command submitted to the API"))
    bot.user.username = "Tracker_Bot"
    tracker.handle_action(19, initial)
    tracker.handle_message(message(command))
    assert tracker.inputs[19].action == command[1:].split("@")[0]
    assert "Введите отдельный пароль" in bot.send_message.call_args.args[1]


@pytest.mark.parametrize(
    "command", ["/unrecognized", "/login password", "/logout@elsewhere"]
)
def test_unrecognized_or_misdirected_commands_are_not_credentials(command):
    tracker, bot = setup(lambda _: pytest.fail("unexpected API request"))
    bot.user.username = "Tracker_Bot"
    tracker.handle_action(19, "register")
    tracker.handle_message(message(command))
    assert tracker.inputs[19].action == "register"
    assert command not in str(bot.send_message.call_args_list)


def test_logout_after_restart_uses_trusted_telegram_identity():
    def handle(request):
        assert request.method == "POST"
        assert request.url.path == "/auth/logout-by-telegram"
        assert request.headers["X-Bot-Key"] == "service-key"
        assert "Authorization" not in request.headers
        assert json.loads(request.content) == {"telegram_id": 19}
        return httpx.Response(204)

    tracker, bot = setup(handle)
    tracker.handle_message(message("/logout"))
    assert "Вы вышли" in bot.send_message.call_args.args[1]


@pytest.mark.parametrize("deletion_fails", [False, True])
@pytest.mark.parametrize(
    "value", ["queued-password", "/lostpass", "/lost!pass", "//lostpass"]
)
def test_restarted_bot_handles_possible_password(deletion_fails, value):
    from requests.exceptions import Timeout

    tracker, bot = setup(lambda _: pytest.fail("unexpected API request"))
    if deletion_fails:
        bot.delete_message.side_effect = Timeout()
    tracker.handle_message(message(value))
    bot.delete_message.assert_called_once_with(19, 2)
    replies = str(bot.send_message.call_args_list)
    assert value not in replies
    assert ("вручную" in replies) == deletion_fails
    assert (
        bot.send_message.call_args.kwargs["reply_markup"].keyboard[0][0].callback_data
        == "login"
    )


def test_restarted_bot_answers_queued_mark_with_login_prompt():
    tracker, bot = setup(lambda _: pytest.fail("unexpected API request"))
    tracker.handle_callback(
        SimpleNamespace(
            id="queued-mark",
            message=message(""),
            from_user=SimpleNamespace(id=19),
            data="mark:28:2026-11-26:1",
        )
    )
    bot.answer_callback_query.assert_called_once_with("queued-mark")
    assert "Войдите" in bot.send_message.call_args.args[1]


@pytest.mark.parametrize("action", ["register", "login"])
@pytest.mark.parametrize("password", ["/register", "//existing", "/" * 128])
def test_escaped_slash_password(action, password):
    def handle(request):
        assert request.url.path == f"/auth/{action}"
        assert json.loads(request.content)["password"] == password
        return httpx.Response(200, json={"access_token": "logged-in"})

    tracker, bot = setup(handle)
    tracker.handle_action(19, action)
    assert "ещё один /" in bot.send_message.call_args.args[1]
    tracker.handle_message(message("/" + password))
    assert tracker.get_token(19) == "logged-in"
    bot.delete_message.assert_called_once_with(19, 2)


def test_habit_name_can_start_with_slash():
    tracker, _ = setup(lambda _: pytest.fail("unexpected API request"))
    tracker.sessions[19] = ("token", monotonic() + 60)
    tracker.handle_action(19, "add")
    tracker.handle_message(message("/Читать каждый день"))
    assert tracker.inputs[19].action == "target"
    assert tracker.inputs[19].name == "/Читать каждый день"


@pytest.mark.parametrize(
    ("action", "invalid", "value", "payload"),
    [
        ("rename", "   ", " Чтение ", {"name": "Чтение"}),
        ("goal", "0", "7", {"target": 7}),
    ],
)
def test_edit_one_field_preserves_the_other(action, invalid, value, payload):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={})

    tracker, _ = setup(handle)
    tracker.sessions[19] = ("token", monotonic() + 60)
    tracker.handle_action(19, f"{action}:28")
    tracker.handle_message(message(invalid))
    assert not requests
    tracker.handle_message(message(value))
    assert len(requests) == 1
    assert requests[0].method == "PATCH"
    assert requests[0].url.path == "/habits/28"
    assert json.loads(requests[0].content) == payload
    assert 19 not in tracker.inputs
