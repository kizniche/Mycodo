"""Sending a message by ntfy and by email, to servers that are played here."""

import re
import ssl

import pytest

from mycodo.daemon import sending
from mycodo.daemon.sending import Mail, NotSent, SomeRefused, send, without_addresses

from .played_servers import PlayedMail, PlayedNtfy, certificate

MAIL = Mail("Probe has a problem", "No probe at 0x76\nSince 14:05.", 4, "warning")


@pytest.fixture
def ntfy():
    played = PlayedNtfy()
    yield played
    played.close()


@pytest.fixture
def mail_server():
    made = []

    def make(**how):
        made.append(PlayedMail(**how))
        return made[-1]

    yield make
    for one in made:
        one.close()


def by_ntfy(server, **more):
    return {"ntfy_server": server.url, "ntfy_topic": "mycodo-abc", "ntfy_token": None} | more


def by_email(server, **more):
    return {
        "email_server": "127.0.0.1",
        "email_port": server.port,
        "email_encryption": "none",
        "email_user": None,
        "email_password": None,
        "email_from": "mycodo@example.org",
        "email_to": "one@example.org\ntwo@example.org",
    } | more


def test_ntfy_gets_the_message(ntfy):
    send("ntfy", by_ntfy(ntfy), MAIL)
    assert ntfy.got == [
        {
            "topic": "mycodo-abc",
            "title": "Probe has a problem",
            "message": "No probe at 0x76\nSince 14:05.",
            "priority": 4,
            "tags": ["warning"],
        }
    ]
    assert ntfy.paths == ["/"] and "Authorization" not in ntfy.headers[0]
    # What asks doesn't say more of itself than its name
    assert ntfy.headers[0]["User-Agent"] == "Mycodo"
    send("ntfy", by_ntfy(ntfy, ntfy_token="tk_secret"), Mail("Pump\nroom", ""))
    assert ntfy.headers[1]["Authorization"] == "Bearer tk_secret"
    assert ntfy.got[1]["title"] == ntfy.got[1]["message"] == "Pump room" and "tags" not in ntfy.got[1]
    # Touched, it opens a page
    send("ntfy", by_ntfy(ntfy), Mail("Hops", "Now", link="https://192.168.1.20/devices/f1"))
    assert ntfy.got[2]["click"] == "https://192.168.1.20/devices/f1" and "click" not in ntfy.got[1]


def test_what_is_too_long_for_ntfy_is_cut_between_two_letters(ntfy):
    send("ntfy", by_ntfy(ntfy), Mail("ü" * 300, "°" * 5000))
    got = ntfy.got[0]
    assert len(got["title"]) == 200 and got["title"].endswith("…")
    assert 3990 < len(got["message"].encode()) <= 4000 and re.fullmatch("°+…", got["message"])


@pytest.mark.parametrize(
    ("answer", "why", "reached", "wait"),
    [
        ((401, {"error": "unauthorized"}, {}), "the access token isn't right", True, None),
        ((403, {"error": "forbidden"}, {}), "this topic can't be sent to", True, None),
        ((400, {"error": "topic is no good"}, {}), "(400): topic is no good", True, None),
        ((429, {}, {"Retry-After": "120"}), "too many messages", False, 120.0),
        ((429, {}, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}), "too many messages", False, None),
        ((500, b"<html>oh</html>", {}), "(500)", False, None),
        ((200, b"<html>a page of something else</html>", {}), "not as an ntfy server does", True, None),
        ((200, [1], {}), "not as an ntfy server does", True, None),
        ((200, {"id": 7}, {}), "not as an ntfy server does", True, None),
    ],
)
def test_what_an_ntfy_server_refuses(ntfy, answer, why, reached, wait):
    ntfy.answer = answer
    with pytest.raises(NotSent) as said:
        send("ntfy", by_ntfy(ntfy), MAIL)
    assert why in str(said.value) and said.value.reached is reached and said.value.wait == wait


def test_a_message_and_its_token_arent_sent_on_to_somewhere_else(ntfy):
    other = PlayedNtfy()
    try:
        for status in (301, 302, 307, 308):
            ntfy.answer = (status, {}, {"Location": other.url})
            with pytest.raises(NotSent, match="sends it on to"):
                send("ntfy", by_ntfy(ntfy, ntfy_token="tk_secret"), MAIL)
        assert other.paths == []
    finally:
        other.close()


def test_a_server_that_isnt_there(ntfy, mail_server):
    gone = PlayedNtfy()
    gone.close()
    with pytest.raises(NotSent, match="can't be reached") as said:
        send("ntfy", by_ntfy(gone), MAIL)
    assert not said.value.reached
    mail = mail_server()
    mail.close()
    with pytest.raises(NotSent, match="can't be reached") as said:
        send("email", by_email(mail), MAIL)
    assert not said.value.reached


def test_a_server_that_doesnt_answer(monkeypatch):
    import socket

    monkeypatch.setattr(sending, "TIMEOUT", 0.2)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        port = silent.getsockname()[1]
        with pytest.raises(NotSent, match="didn't answer in time"):
            send("ntfy", {"ntfy_server": f"http://127.0.0.1:{port}", "ntfy_topic": "a", "ntfy_token": None}, MAIL)

        class Silent:
            pass

        Silent.port = port
        with pytest.raises(NotSent, match="didn't answer in time"):
            send("email", by_email(Silent), MAIL)


def test_an_email(mail_server):
    server = mail_server()
    send("email", by_email(server), Mail("Prüfung\r\nBcc: other@example.org", "20 °C\n.\nlast"))
    (got,) = server.got
    assert server.to == [["one@example.org", "two@example.org"]]
    # A title can't add a header of its own
    assert got["Subject"] == "Prüfung Bcc: other@example.org" and got["Bcc"] is None
    assert got["From"] == "mycodo@example.org" and got["To"] == "one@example.org, two@example.org"
    assert got["Date"] and got["Message-ID"].endswith("@example.org>") and got["Auto-Submitted"] == "auto-generated"
    assert got.get_content().replace("\r\n", "\n").rstrip("\n").split("\n")[0] == "20 °C"
    assert got.get_content().rstrip().endswith("last")
    # An Action's own recipients
    send("email", by_email(server), Mail("Dosed", "10 ml", to=("three@example.org",)))
    assert server.to[1] == ["three@example.org"]
    send("email", by_email(server), Mail("Hops", "Now", link="https://192.168.1.20/devices/f1"))
    lines = server.got[2].get_content().replace("\r\n", "\n").rstrip("\n")
    assert lines == "Now\n\nhttps://192.168.1.20/devices/f1"


@pytest.mark.parametrize("how", ["tls", "starttls"])
def test_an_email_with_encryption_and_a_login(mail_server, tmp_path, monkeypatch, how):
    path, context = certificate(tmp_path)
    server = mail_server(login=("mycodo", "pä ss"), tls=context, how=how)
    settings = by_email(server, email_encryption=how, email_user="mycodo", email_password="pä ss")
    # A certificate that nothing vouches for isn't taken, and the password isn't sent
    with pytest.raises(NotSent, match="certificate this computer doesn't trust"):
        send("email", settings, MAIL)
    assert server.logins == []
    trusts = ssl.create_default_context(cafile=path)
    monkeypatch.setattr(ssl, "create_default_context", lambda: trusts)
    send("email", settings, MAIL)
    assert server.encrypted == [True] and server.logins == [("mycodo", "pä ss")]
    with pytest.raises(NotSent, match="refused the user or the password: 535"):
        send("email", settings | {"email_password": "wrong"}, MAIL)


def test_a_mail_server_without_the_encryption_thats_set(mail_server):
    server = mail_server(login=("mycodo", "x"))
    settings = by_email(server, email_user="mycodo", email_password="x")
    with pytest.raises(NotSent, match="doesn't offer what's set here"):
        send("email", settings | {"email_encryption": "starttls"}, MAIL)
    with pytest.raises(NotSent, match="doesn't speak TLS like this"):
        send("email", settings | {"email_encryption": "tls"}, MAIL)
    # Nothing was sent without it instead
    assert server.logins == [] and server.got == []


def test_recipients_a_mail_server_refuses(mail_server):
    server = mail_server(refuses=("two@example.org",))
    with pytest.raises(SomeRefused, match="refused two@example.org. The others got it"):
        send("email", by_email(server), MAIL)
    assert server.to == [["one@example.org"]]
    with pytest.raises(NotSent, match="refused two@example.org: no such user") as said:
        send("email", by_email(server, email_to="two@example.org"), MAIL)
    assert said.value.reached
    # For now, and for good
    for answer, reached in (("451 try later", False), ("554 go away", True)):
        with pytest.raises(NotSent, match=answer) as said:
            send("email", by_email(mail_server(says_no=answer)), MAIL)
        assert said.value.reached is reached


def test_a_mail_server_that_looks_through_the_text_first_is_waited_for(mail_server, monkeypatch):
    monkeypatch.setattr(sending, "TIMEOUT", 0.3)
    server = mail_server()
    server.looks_for = 0.6
    send("email", by_email(server), MAIL)
    assert len(server.got) == 1
    # Too long for that too: it has the text, so it can have been sent
    monkeypatch.setattr(sending, "TEXT_TIMEOUT", 0.2)
    with pytest.raises(NotSent, match="got it and didn't say whether it's sent: it didn't answer in time") as said:
        send("email", by_email(server), MAIL)
    assert said.value.unsure and said.value.reached and not said.value.away


def test_what_a_mail_server_says_at_the_end_changes_nothing(mail_server):
    server = mail_server()
    server.goodbye = "250 ok"
    send("email", by_email(server), MAIL)
    assert len(server.got) == 1


def test_an_ntfy_server_that_takes_it_and_doesnt_answer_in_time(ntfy, monkeypatch):
    monkeypatch.setattr(sending, "TIMEOUT", 0.2)
    ntfy.thinks_for = 0.5
    with pytest.raises(NotSent, match="got it and didn't say whether it's sent") as said:
        send("ntfy", by_ntfy(ntfy), MAIL)
    assert said.value.unsure and len(ntfy.got) == 1


def test_what_is_refused_for_good_is_known_from_what_is_for_now(mail_server):
    for answer, final in (("451 try later", False), ("554 go away", True)):
        with pytest.raises(NotSent) as said:
            send("email", by_email(mail_server(says_no=answer)), MAIL)
        assert said.value.final is final
    with pytest.raises(NotSent) as said:
        send("email", by_email(mail_server(refuses=("one@example.org", "two@example.org"))), MAIL)
    assert said.value.final


def test_a_log_doesnt_say_whom_an_email_goes_to():
    said = "smtp.example.org:587 refused me@example.org: 550 5.1.1 <me@example.org>: no such user"
    assert (
        without_addresses(said) == "smtp.example.org:587 refused …@example.org: 550 5.1.1 <…@example.org>: no such user"
    )
    assert without_addresses("10 ml @ 20 °C") == "10 ml @ 20 °C"
