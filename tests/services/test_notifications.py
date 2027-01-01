"""The settings of messages: what's right, and that what's secret of them stays that."""

import pytest

from mycodo.registry import InvalidOptions
from mycodo.registry.options import check_options
from mycodo.services.notifications import OPTIONS, NotificationService, new_topic
from mycodo.services.settings import NOTIFICATIONS, SettingsService

NTFY = {"ntfy": True, "ntfy_topic": "mycodo-abc"}
EMAIL = {
    "email": True,
    "email_to": "me@example.org",
    "email_server": "smtp.example.org",
    "email_user": "me@example.org",
}


@pytest.fixture
def service(database):
    return NotificationService(database)


def wrong(service, **given):
    with pytest.raises(InvalidOptions) as said:
        service.save(given)
    return said.value.errors


def test_they_are_declared_as_a_modules_are():
    assert check_options(OPTIONS, "options") == []


def test_nothing_is_sent_until_a_user_says_so(service):
    values = service.values()
    assert service.ways() == [] and not values["problems"]
    assert (values["after_outputs"], values["after_others"], values["most"]) == (0, 300, 10)
    assert values["over"] and values["remind"] is None and values["ntfy_details"]
    assert values["ntfy_server"] == "https://ntfy.sh"


def test_what_isnt_given_stays(service):
    service.save(NTFY | {"after_others": 60})
    service.save({"problems": True})
    assert service.ways() == ["ntfy"] and service.values()["after_others"] == 60
    service.save(EMAIL)
    assert service.ways() == ["ntfy", "email"]


def test_a_secret_is_never_shown_and_stays_until_another_is_typed(service):
    service.save(NTFY | {"ntfy_token": "tk_one"})
    shown = service.shown()
    assert shown.values["ntfy_token"] is None and shown.saved_secrets == ("ntfy_token",)
    service.save({"ntfy_token": None, "after_others": 60})
    assert service.values()["ntfy_token"] == "tk_one"
    service.save({"ntfy_token": "tk_two"})
    assert service.values()["ntfy_token"] == "tk_two"
    # Typed empty (by a program: a page's empty field keeps it), it's gone
    service.save({"ntfy_token": ""})
    assert service.values()["ntfy_token"] is None and service.shown().saved_secrets == ()


def test_a_secret_is_only_for_the_server_it_was_saved_with(service):
    service.save(NTFY | EMAIL | {"ntfy_token": "tk_one", "email_password": "x"})
    assert "Type it again" in wrong(service, ntfy_server="https://elsewhere.example")["ntfy_token"]
    assert "Type it again" in wrong(service, email_server="smtp.elsewhere.example")["email_password"]
    assert service.values()["ntfy_server"] == "https://ntfy.sh"
    service.save({"ntfy_server": "https://elsewhere.example", "ntfy_token": "tk_two"})
    # The same one, written another way
    service.save({"ntfy_server": "https://elsewhere.example/"})
    assert service.values()["ntfy_server"] == "https://elsewhere.example"


@pytest.mark.parametrize(
    ("given", "where"),
    [
        (NTFY | {"ntfy_topic": None}, "ntfy_topic"),
        (NTFY | {"ntfy_topic": "with space"}, "ntfy_topic"),
        (NTFY | {"ntfy_topic": "a/b"}, "ntfy_topic"),
        (NTFY | {"ntfy_topic": "a" * 65}, "ntfy_topic"),
        (NTFY | {"ntfy_server": "ntfy.sh"}, "ntfy_server"),
        (NTFY | {"ntfy_server": "file:///etc/passwd"}, "ntfy_server"),
        (NTFY | {"ntfy_server": "https://ntfy.sh/mytopic"}, "ntfy_server"),
        (NTFY | {"ntfy_server": "https://user:pass@ntfy.sh"}, "ntfy_server"),
        (NTFY | {"ntfy_server": "https://ntfy.sh:99999"}, "ntfy_server"),
        (NTFY | {"ntfy_server": "https://"}, "ntfy_server"),
        (NTFY | {"ntfy_server": "https://ntfy sh"}, "ntfy_server"),
        (NTFY | {"ntfy_token": "tk one"}, "ntfy_token"),
        (NTFY | {"ntfy_token": "tk\nX-Other: 1"}, "ntfy_token"),
        (EMAIL | {"email_to": ""}, "email_to"),
        (EMAIL | {"email_to": "me"}, "email_to"),
        (EMAIL | {"email_to": "Me <me@example.org>"}, "email_to"),
        (EMAIL | {"email_to": "\n".join(f"{n}@example.org" for n in range(21))}, "email_to"),
        (EMAIL | {"email_server": "https://smtp.example.org"}, "email_server"),
        (EMAIL | {"email_server": None}, "email_server"),
        (EMAIL | {"email_port": 0}, "email_port"),
        (EMAIL | {"email_encryption": "ssl"}, "email_encryption"),
        (EMAIL | {"email_user": "me"}, "email_from"),
        (EMAIL | {"email_from": "a@b\r\nBcc: c@d"}, "email_from"),
        (EMAIL | {"email_user": None, "email_from": "me@example.org", "email_password": "x"}, "email_user"),
        ({"after_outputs": -1}, "after_outputs"),
        ({"most": 0}, "most"),
        ({"address": "192.168.1.20"}, "address"),
        ({"address": "https://192.168.1.20/devices"}, "address"),
        ({"address": "javascript:alert(1)"}, "address"),
        ({"other": 1}, "other"),
    ],
)
def test_what_isnt_right_is_said_at_its_field(service, given, where):
    assert list(wrong(service, **given)) == [where]
    assert service.ways() == []


def test_the_address_a_message_opens(service):
    assert not service.values()["address"]
    service.save({"address": "https://192.168.1.20:8444/"})
    assert service.values()["address"] == "https://192.168.1.20:8444"


def test_a_way_thats_off_can_be_half_filled_in(service):
    service.save({"email_to": "nothing yet", "ntfy_topic": "with space"})
    assert service.ways() == []


def test_settings_of_another_version(service, database):
    service.save(NTFY)
    settings = SettingsService(database)
    settings.set(NOTIFICATIONS, settings.get(NOTIFICATIONS) | {"most": "many", "new_one": True})
    values = service.values()
    assert values["most"] == 10 and values["ntfy_topic"] == "mycodo-abc" and "new_one" not in values


def test_devices_left_out(service):
    assert service.left_out() == set()
    service.leave_out("a", True)
    service.leave_out("b", True)
    service.leave_out("a", True)
    service.leave_out("b", False)
    assert service.left_out() == {"a"}


def test_a_topic_nobody_guesses(service):
    topics = {new_topic() for _ in range(100)}
    assert len(topics) == 100 and all(len(one) == 27 for one in topics)
    service.save({"ntfy": True, "ntfy_topic": topics.pop()})
