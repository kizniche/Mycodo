"""Sending one message, by ntfy or by email. It waits for the server: for a thread of its own.

Both are Python's own: urllib and smtplib. What a server says is only ever shown, never followed: an answer that sends
the message somewhere else is an error, since a token would go there with it.
"""

import json
import re
import smtplib
import ssl
import urllib.error
import urllib.request
from base64 import b64encode
from collections.abc import Mapping
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any

from mycodo.services.notifications import EMAIL, NTFY, USUAL_PORTS
from mycodo.text import addresses, sound

# Seconds a server may take to answer, for each step of it
TIMEOUT = 20.0
# And a mail server once it has the text, which it may look through for spam first. RFC 5321 gives it this long.
TEXT_TIMEOUT = 600.0
# Bytes of a message ntfy takes as one: a longer one becomes a file that's attached
NTFY_MOST = 4000
TITLE_MOST = 200
# How a mail server is greeted. Left out, this computer's name is looked up, which takes long where nothing knows it,
# and mostly ends in an address like this one.
HELLO = "[127.0.0.1]"
# What's read of an answer, and shown of it
READ_MOST, SAID_MOST = 10_000, 300


class NotSent(Exception):
    """Why a message wasn't sent.

    :param reached: whether the server was reached, and refused it: the next message can be another matter
    :param wait: seconds the server asked to wait
    :param away: nobody answered: trying again costs nothing
    :param final: the server won't take it later either
    :param unsure: the server had all of it when the connection ended, so it can have been sent
    """

    def __init__(
        self,
        why: str,
        reached: bool = False,
        wait: float | None = None,
        away: bool = False,
        final: bool = False,
        unsure: bool = False,
    ) -> None:
        super().__init__(why)
        self.reached, self.wait = reached or final or unsure, wait
        self.away, self.final, self.unsure = away, final, unsure


@dataclass(frozen=True)
class Mail:
    """What's sent."""

    title: str
    text: str
    # ntfy's: 3 is the usual, 4 also wakes up a phone. And what its app puts before the title.
    priority: int = 3
    tag: str = ""
    # For email: others than those that are set up
    to: tuple[str, ...] = ()
    # The page of Mycodo's that it opens, if it's known where that is
    link: str = ""


def send(way: str, settings: Mapping[str, Any], mail: Mail) -> None:
    """Send it. Raises NotSent."""
    {NTFY: _by_ntfy, EMAIL: _by_email}[way](settings, mail)


def without_addresses(text: str) -> str:
    """Without whom an email goes to: for a log, which more users may read than the settings."""
    return re.sub(r"[^\s<>()\[\],;:\"']+@(?=[^\s@])", "…@", text)


def _one_line(text: str, most: int = TITLE_MOST) -> str:
    line = " ".join(sound(text).split())
    return line if len(line) <= most else line[: most - 1] + "…"


def _short(text: str, most: int) -> str:
    """At most so many bytes, cut between two letters."""
    sent = sound(text).encode()
    return sent.decode() if len(sent) <= most else sent[: most - 3].decode(errors="ignore") + "…"


class _Stays(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *given: Any, **more: Any) -> None:
        return None


def _by_ntfy(settings: Mapping[str, Any], mail: Mail) -> None:
    server = str(settings["ntfy_server"])
    asked = {
        "topic": settings["ntfy_topic"],
        "title": _one_line(mail.title),
        "message": _short(mail.text, NTFY_MOST) or _one_line(mail.title),
        "priority": mail.priority,
    }
    if mail.tag:
        asked["tags"] = [mail.tag]
    if mail.link:
        asked["click"] = mail.link
    request = urllib.request.Request(server, method="POST", data=json.dumps(asked).encode())
    request.add_header("Content-Type", "application/json")
    request.add_header("User-Agent", "Mycodo")
    if settings.get("ntfy_token"):
        request.add_unredirected_header("Authorization", f"Bearer {settings['ntfy_token']}")
    try:
        with urllib.request.build_opener(_Stays).open(request, timeout=TIMEOUT) as answer:
            said = answer.read(READ_MOST)
    except urllib.error.HTTPError as error:
        raise _refused(server, error) from None
    except urllib.error.URLError as error:
        raise NotSent(f"{server} can't be reached: {_plain(error.reason)}", away=True) from None
    except OSError as error:
        # It has all of it by then
        raise NotSent(f"{server} got it and didn't say whether it's sent: {_plain(error)}", unsure=True) from None
    except Exception as error:
        # An answer that isn't HTTP
        raise NotSent(f"{server} answered something that isn't understood: {_plain(error)}") from None
    try:
        right = isinstance(json.loads(said).get("id"), str)
    except (ValueError, AttributeError):
        right = False
    if not right:
        raise NotSent(f"{server} answered, and not as an ntfy server does", reached=True)


def _refused(server: str, error: urllib.error.HTTPError) -> NotSent:
    with error:
        if 300 <= error.code < 400:
            to = _one_line(str(error.headers.get("Location", "")), 100)
            return NotSent(f"{server} sends it on{f' to {to}' if to else ''}: enter the address it's at", reached=True)
        try:
            said = json.loads(error.read(READ_MOST)).get("error")
        except (OSError, ValueError, AttributeError):
            said = None
    known = {
        401: "the access token isn't right, or one is needed",
        403: "this topic can't be sent to: it needs an access token, or another one",
        429: "too many messages were sent to it for now",
    }
    why = known.get(error.code) or _one_line(str(said or error.reason or ""), SAID_MOST)
    wait = None
    if error.code == 429:
        try:
            wait = min(max(float(error.headers.get("Retry-After", "")), 0.0), 86400.0)
        except ValueError:
            wait = None
    # Too many, or a fault of the server: that goes for every message
    reached = error.code < 500 and error.code != 429
    return NotSent(f"{server} refused it ({error.code}): {why}", reached=reached, wait=wait)


class _GivesText(smtplib.SMTP):
    """Waits longer for an answer once the text is being given, and knows that it was."""

    gave_text = False

    def data(self, msg: Any) -> tuple[int, bytes]:
        self.gave_text = True
        if self.sock is not None:
            self.sock.settimeout(TEXT_TIMEOUT)
        return super().data(msg)


class _GivesTextOverTLS(_GivesText, smtplib.SMTP_SSL):
    pass


def _log_in(server: smtplib.SMTP, user: str, password: str) -> None:
    if (user + password).isascii():
        server.login(user, password)
        return
    # smtplib can only send ASCII. The standard for this (RFC 4616) has UTF-8.
    server.ehlo_or_helo_if_needed()
    if not server.has_extn("auth"):
        raise smtplib.SMTPNotSupportedError("it takes no login")
    code, said = server.docmd("AUTH", "PLAIN " + b64encode(f"\0{user}\0{password}".encode()).decode())
    if code not in (235, 503):
        raise smtplib.SMTPAuthenticationError(code, said)


def _by_email(settings: Mapping[str, Any], mail: Mail) -> None:
    sender = str(settings["email_from"] or settings["email_user"])
    recipients = list(mail.to) or addresses(settings["email_to"])
    message = EmailMessage()
    message["Subject"] = _one_line(mail.title)
    message["From"], message["To"] = sender, ", ".join(recipients)
    message["Date"], message["Message-ID"] = formatdate(localtime=True), make_msgid(domain=sender.rpartition("@")[2])
    # So that a mailbox that answers by itself doesn't answer this
    message["Auto-Submitted"] = "auto-generated"
    text = sound(mail.text) or _one_line(mail.title)
    message.set_content(f"{text}\n\n{mail.link}" if mail.link else text)
    host, how = str(settings["email_server"]), settings["email_encryption"]
    port = int(settings["email_port"] or USUAL_PORTS[how])
    where = f"{host}:{port}"
    server: _GivesText | None = None
    try:
        checked = ssl.create_default_context()
        if how == "tls":
            server = _GivesTextOverTLS(host, port, HELLO, timeout=TIMEOUT, context=checked)
        else:
            server = _GivesText(host, port, HELLO, timeout=TIMEOUT)
        if how == "starttls":
            server.starttls(context=checked)
        if settings["email_user"] and settings["email_password"]:
            _log_in(server, settings["email_user"], settings["email_password"])
        refused = server.send_message(message, from_addr=sender, to_addrs=recipients)
    except smtplib.SMTPAuthenticationError as error:
        raise NotSent(f"{where} refused the user or the password: {_answer(error)}") from None
    except smtplib.SMTPRecipientsRefused as error:
        first = next(iter(error.recipients.items()), ("", (0, b"")))
        said = _one_line(first[1][1].decode(errors="replace"), SAID_MOST)
        final = all(code >= 500 for code, _ in error.recipients.values())
        raise NotSent(f"{where} refused {first[0]}: {said}", reached=True, final=final) from None
    except smtplib.SMTPResponseException as error:
        raise NotSent(f"{where} refused it: {_answer(error)}", final=error.smtp_code >= 500) from None
    except smtplib.SMTPNotSupportedError as error:
        raise NotSent(f"{where} doesn't offer what's set here: {_plain(error)}") from None
    except ssl.SSLCertVerificationError as error:
        raise NotSent(f"{where} has a certificate this computer doesn't trust: {error.verify_message}") from None
    except ssl.SSLError as error:
        raise NotSent(f"{where} doesn't speak TLS like this: try the other encryption ({_plain(error)})") from None
    except smtplib.SMTPServerDisconnected as error:
        # What smtplib makes of a server that says nothing, too
        silent = isinstance(error.__context__, TimeoutError)
        why = "it didn't answer in time" if silent else "it closed the connection"
        if server is not None and server.gave_text:
            raise NotSent(f"{where} got it and didn't say whether it's sent: {why}", unsure=True) from None
        raise NotSent(f"{where} can't be reached: {why}", away=True) from None
    except (OSError, smtplib.SMTPException, ValueError) as error:
        raise NotSent(f"{where} can't be reached: {_plain(error)}", away=True) from None
    finally:
        if server is not None:
            _say_goodbye(server)
    if refused:
        # Sent to the others: it isn't sent again
        raise SomeRefused(f"{where} refused {', '.join(refused)}. The others got it")


def _say_goodbye(server: smtplib.SMTP) -> None:
    """Whatever comes of this, the message is sent or it isn't."""
    try:
        if server.sock is not None:
            server.sock.settimeout(TIMEOUT)
            server.quit()
    except (OSError, smtplib.SMTPException, ValueError):
        pass
    finally:
        server.close()


class SomeRefused(Exception):
    """An email that reached some of its recipients."""


def _answer(error: smtplib.SMTPResponseException) -> str:
    said = error.smtp_error
    text = said.decode(errors="replace") if isinstance(said, bytes) else str(said)
    return _one_line(f"{error.smtp_code} {text}", SAID_MOST)


def _plain(error: object) -> str:
    if isinstance(error, TimeoutError):
        return "it didn't answer in time"
    if isinstance(error, OSError) and error.strerror:
        return _one_line(error.strerror, SAID_MOST)
    return _one_line(str(error) or type(error).__name__, SAID_MOST)
