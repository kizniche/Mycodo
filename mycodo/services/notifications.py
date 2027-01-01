"""What Mycodo sends messages about, and how: the settings of the Notifications page.

They're declared as a module declares its options, so the page draws and checks them the same way, and are saved as one
setting. A password or a token is never given out: whoever shows the settings only learns that there's one.
"""

import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from mycodo.db import Database
from mycodo.module.declaration import Option
from mycodo.registry import InvalidOptions
from mycodo.registry import options as option_tools
from mycodo.services.settings import LEFT_OUT, NOTIFICATIONS, SettingsService
from mycodo.text import addresses, is_address

# The ways a message can be sent
NTFY, EMAIL = "ntfy", "email"
WAYS = (NTFY, EMAIL)
NTFY_SERVER = "https://ntfy.sh"
USUAL_PORTS = {"starttls": 587, "tls": 465, "none": 25}
# What can be read is made of these: no 0, 1, 8 or 9, which are easily taken for a letter when a topic is typed
_LETTERS = "abcdefghijklmnopqrstuvwxyz234567"
_HOST = re.compile(r"[^\s/@?#\x00-\x1f\x7f]+")

OPTIONS: list[Option] = [
    {
        "id": "problems",
        "type": "boolean",
        "label": "Tell me when a device has a problem",
        "section": "Problems",
        "default": False,
        "help": "Every Input, Output and Function that's active, also one that's added later. You get one message when "
        "a problem starts, not one for each failed measurement. Also when Mycodo itself ended unexpectedly, or the "
        "power failed, once it runs again. On a device's own page you can leave that one out.",
    },
    {
        "id": "after_outputs",
        "type": "duration",
        "label": "An Output: when it has lasted",
        "section": "Problems",
        "default": 0,
        "min": 0,
        "max": 86400,
        "required": True,
        "show_if": {"option": "problems", "equals": True},
        "help": "0 is at once: a heater that can't be switched off shouldn't wait.",
    },
    {
        "id": "after_others",
        "type": "duration",
        "label": "An Input or a Function: when it has lasted",
        "section": "Problems",
        "default": 300,
        "min": 0,
        "max": 86400,
        "required": True,
        "show_if": {"option": "problems", "equals": True},
        "help": "A sensor that misses a reading or two isn't worth a message.",
    },
    {
        "id": "over",
        "type": "boolean",
        "label": "Tell me when it's over",
        "section": "Problems",
        "default": True,
        "show_if": {"option": "problems", "equals": True},
        "help": "Only for a problem you were told of. It's over when the device has been all right for a minute.",
    },
    {
        "id": "remind",
        "type": "number",
        "label": "Remind me while it lasts, every",
        "section": "Problems",
        "min": 0.5,
        "max": 720,
        "unit": "hours",
        "show_if": {"option": "problems", "equals": True},
        "help": "Empty: never.",
    },
    {
        "id": "ntfy",
        "type": "boolean",
        "label": "Send with ntfy",
        "section": "ntfy",
        "default": False,
        "help": "An app for Android and iPhone that shows what's sent to a topic. It's free and needs no account.",
    },
    {
        "id": "ntfy_topic",
        "type": "text",
        "label": "Topic",
        "section": "ntfy",
        "required": True,
        "max_length": 64,
        "show_if": {"option": "ntfy", "equals": True},
        "help": "Subscribe to exactly this topic in the app. On ntfy.sh anyone who knows its name can read what's sent "
        "to it, so keep the long one that Mycodo made up, and treat it like a password.",
    },
    {
        "id": "ntfy_server",
        "type": "text",
        "label": "Server",
        "section": "ntfy",
        "default": NTFY_SERVER,
        "required": True,
        "max_length": 300,
        "show_if": {"option": "ntfy", "equals": True},
        "help": "https://ntfy.sh, or a server of your own.",
    },
    {
        "id": "ntfy_token",
        "type": "secret",
        "label": "Access token",
        "section": "ntfy",
        "max_length": 500,
        "show_if": {"option": "ntfy", "equals": True},
        "help": "Only for a server or a topic that needs one. It begins with tk_.",
    },
    {
        "id": "ntfy_details",
        "type": "boolean",
        "label": "With the device's name and what's wrong",
        "section": "ntfy",
        "default": True,
        "show_if": {"option": "ntfy", "equals": True},
        "help": "Without it the message only says that a device has a problem, and the rest is on Mycodo's pages. What "
        "an Action sends is always sent as you wrote it.",
    },
    {
        "id": "email",
        "type": "boolean",
        "label": "Send by email",
        "section": "Email",
        "default": False,
    },
    {
        "id": "email_to",
        "type": "multiline_text",
        "label": "Recipients",
        "section": "Email",
        "required": True,
        "max_length": 2000,
        "show_if": {"option": "email", "equals": True},
        "help": "One address on each line.",
    },
    {
        "id": "email_server",
        "type": "text",
        "label": "Mail server",
        "section": "Email",
        "required": True,
        "max_length": 253,
        "show_if": {"option": "email", "equals": True},
        "help": "Your provider's server for sending mail (SMTP), such as smtp.gmail.com.",
    },
    {
        "id": "email_encryption",
        "type": "select",
        "label": "Encryption",
        "section": "Email",
        "choices": [
            {"value": "starttls", "label": "STARTTLS (usually port 587)"},
            {"value": "tls", "label": "TLS (usually port 465)"},
            {"value": "none", "label": "None (usually port 25)"},
        ],
        "default": "starttls",
        "required": True,
        "show_if": {"option": "email", "equals": True},
        "help": "Without encryption anyone on the way can read the password. Only for a server on your own network.",
    },
    {
        "id": "email_port",
        "type": "integer",
        "label": "Port",
        "section": "Email",
        "min": 1,
        "max": 65535,
        "show_if": {"option": "email", "equals": True},
        "help": "Empty: the usual one for the encryption.",
    },
    {
        "id": "email_user",
        "type": "text",
        "label": "User",
        "section": "Email",
        "max_length": 320,
        "show_if": {"option": "email", "equals": True},
        "help": "Usually your whole address. Empty for a server that needs no login.",
    },
    {
        "id": "email_password",
        "type": "secret",
        "label": "Password",
        "section": "Email",
        "max_length": 500,
        "show_if": {"option": "email", "equals": True},
        "help": "Gmail and some others want an app password here, which you make in your account there. It isn't the "
        "password you log in with.",
    },
    {
        "id": "email_from",
        "type": "text",
        "label": "Sender",
        "section": "Email",
        "max_length": 320,
        "show_if": {"option": "email", "equals": True},
        "help": "The address it's sent from. Empty: the user, when that's an address.",
    },
    {
        "id": "most",
        "type": "integer",
        "label": "Messages in an hour, at most",
        "section": "All messages",
        "default": 10,
        "min": 1,
        "max": 100,
        "required": True,
        "help": "A broken network can stop twenty devices at once. Problems over this limit are put together in the "
        "next message, and that Mycodo itself ended unexpectedly is always told. Messages that your own Functions "
        "send with an Action are counted apart, with the same limit. What's to do in a program is told in any case.",
    },
    {
        "id": "name",
        "type": "text",
        "label": "Name of this Mycodo",
        "section": "All messages",
        "max_length": 40,
        "help": "Put in front of every title, for when you have more than one Mycodo. Empty: nothing.",
    },
    {
        "id": "address",
        "type": "text",
        "label": "Address of this Mycodo",
        "section": "All messages",
        "max_length": 300,
        "help": "As you open it in your browser, such as https://192.168.1.20. A message then opens the page of the "
        "device it's about, for example to press Done. Empty: messages open nothing. The server that a message goes "
        "through sees this address.",
    },
]
SECRETS = tuple(option["id"] for option in OPTIONS if option["type"] == "secret")
# What a password or a token is for: it isn't sent anywhere else, so it's typed again for another one
_BELONGS_TO = {"ntfy_token": "ntfy_server", "email_password": "email_server"}
_MODEL = option_tools.build_model("notifications", OPTIONS)
# As they are before anything is set: nothing is sent
UNSET: Mapping[str, Any] = option_tools.to_stored(option_tools.validate(_MODEL, {}))


def new_topic() -> str:
    """A name for a topic that nobody guesses."""
    return "mycodo-" + "".join(secrets.choice(_LETTERS) for _ in range(20))


@dataclass(frozen=True)
class Shown:
    """The settings without what's secret of them."""

    values: dict[str, Any]
    saved_secrets: tuple[str, ...]


class NotificationService:
    def __init__(self, database: Database) -> None:
        self._settings = SettingsService(database)

    def values(self) -> dict[str, Any]:
        """The settings with their secrets: for the daemon, which sends with them."""
        saved = {key: value for key, value in self._settings.get(NOTIFICATIONS).items() if key in _KNOWN}
        try:
            return option_tools.to_stored(option_tools.validate(_MODEL, saved))
        except InvalidOptions as error:
            # Saved by another version, for which it was right: what isn't any more is as it comes
            wrong = {path.split(".")[0] for path in error.errors}
            return option_tools.to_stored(
                option_tools.validate(_MODEL, {key: value for key, value in saved.items() if key not in wrong})
            )

    def shown(self) -> Shown:
        values = self.values()
        kept = tuple(one for one in SECRETS if values.get(one))
        return Shown(values | dict.fromkeys(SECRETS), kept)

    def save(self, given: Mapping[str, Any]) -> None:
        """Save them: what isn't given stays, and so does a secret that's None. Raises InvalidOptions with what's
        wrong, by setting."""
        before = self.values()
        if unknown := sorted(set(given) - set(_KNOWN)):
            raise InvalidOptions(dict.fromkeys(unknown, "There's no such setting"))
        typed = {one for one in SECRETS if given.get(one) is not None}
        # An empty one takes the saved one away
        values = before | {key: value for key, value in given.items() if key not in SECRETS or key in typed}
        stored = option_tools.to_stored(option_tools.validate(_MODEL, values))
        for one in SECRETS:
            stored[one] = stored[one] or None
        errors = dict.fromkeys(option_tools.missing_required(OPTIONS, stored), "This is needed")
        errors |= {name: why for name, why in _wrong(stored).items() if name not in errors}
        for name, of in _BELONGS_TO.items():
            if stored[name] and name not in typed and stored[of] != before[of] and name not in errors:
                errors[name] = "Type it again for this server: the saved one is only for the server it was saved with"
        if errors:
            raise InvalidOptions(errors)
        self._settings.set(NOTIFICATIONS, stored)

    def ways(self) -> list[str]:
        """The ways that are set up."""
        values = self.values()
        return [way for way in WAYS if values[way]]

    # Devices that nothing is sent about

    def left_out(self) -> set[str]:
        return {str(one) for one in self._settings.get(LEFT_OUT)}

    def leave_out(self, device_id: str, leave: bool) -> bool:
        """Leave a device out, or don't any more. Returns whether that's a change."""
        now = self.left_out()
        if leave == (device_id in now):
            return False
        self._settings.set(LEFT_OUT, sorted(now | {device_id} if leave else now - {device_id}))
        return True


_KNOWN = {option["id"] for option in OPTIONS}


def _server(typed: str | None) -> str | None:
    """An address as it's used: how it's asked, the server's name and its port. None for one that's something else."""
    try:
        parts = urlsplit((typed or "").rstrip("/"))
        right = parts.scheme in ("http", "https") and bool(_HOST.fullmatch(parts.hostname or "")) and parts.port != 0
    except ValueError:
        return None
    if not right or parts.path or parts.query or parts.fragment or "@" in parts.netloc or "\\" in parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}"


def _wrong(values: dict[str, Any]) -> dict[str, str]:
    """What the kinds of the settings don't say themselves. Tidies up what's right."""
    errors = {}
    if values["address"]:
        address = _server(values["address"])
        if address is None:
            errors["address"] = "An address such as https://192.168.1.20, with nothing after the name"
        else:
            values["address"] = address
    if values["ntfy"]:
        if not re.fullmatch(r"[-_A-Za-z0-9]{1,64}", values["ntfy_topic"] or ""):
            errors["ntfy_topic"] = "A topic has letters, digits, - and _ only"
        server = _server(values["ntfy_server"])
        if server is None:
            errors["ntfy_server"] = "An address such as https://ntfy.sh, with nothing after the name"
        else:
            values["ntfy_server"] = server
        if re.search(r"[^\x21-\x7e]", values["ntfy_token"] or ""):
            errors["ntfy_token"] = "A token has no spaces and no letters with accents. Copy it again"
    if values["email"]:
        try:
            if not addresses(values["email_to"]):
                errors["email_to"] = "This is needed"
        except ValueError as error:
            errors["email_to"] = str(error)
        if not _HOST.fullmatch(values["email_server"] or ""):
            errors["email_server"] = "The server's name only, such as smtp.gmail.com"
        sender = values["email_from"] or values["email_user"] or ""
        if not is_address(sender):
            errors["email_from"] = "An email address is needed" + (
                ": the user isn't one" if values["email_user"] and not values["email_from"] else ""
            )
        if values["email_password"] and not values["email_user"]:
            errors["email_user"] = "The password needs a user"
    return errors
