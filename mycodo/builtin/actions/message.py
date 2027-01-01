"""Send the user a message, by ntfy or by email."""

import time
from collections.abc import Mapping
from typing import Any

from mycodo.module import Action, ActionModule, ModuleError
from mycodo.text import NOT_SENT, addresses

MODULE: ActionModule = {
    "kind": "action",
    "id": "message",
    "name": "Send a message",
    "manufacturer": "Mycodo",
    "description": "Sends a message to your phone with ntfy, or an email. How they're sent is set up once, under "
    "Notifications. It isn't needed for a device with a problem: Notifications can tell you of those by itself.",
    "applies_to": ["function", "input"],
    "options": [
        {
            "id": "title",
            "type": "text",
            "label": "Title",
            "default": "{name}",
            "max_length": 200,
            "help": "An email's subject. It can hold the same as the text.",
        },
        {
            "id": "text",
            "type": "multiline_text",
            "label": "Text",
            "required": True,
            "max_length": 4000,
            "default": "{message}",
            "help": "It can hold {name}, {value}, {unit}, {time} and {message}, and whatever else its Function "
            "passes to its Actions.",
        },
        {
            "id": "send_by",
            "type": "select",
            "label": "Send with",
            "choices": [
                {"value": "all", "label": "All that's set up under Notifications"},
                {"value": "ntfy", "label": "ntfy"},
                {"value": "email", "label": "Email"},
            ],
            "default": "all",
            "required": True,
        },
        {
            "id": "email_to",
            "type": "multiline_text",
            "label": "Recipients of the email",
            "max_length": 2000,
            "show_if": {"option": "send_by", "in": ["all", "email"]},
            "help": "One address on each line. Empty: those that are set up under Notifications.",
        },
        {
            "id": "pause",
            "type": "duration",
            "label": "Shortest time between two messages",
            "default": 300,
            "min": 0,
            "max": 2592000,
            "required": True,
            "help": "Those in between are left out, and the next one says how many. 0 sends each. What's to do in a "
            "program doesn't wait for this.",
        },
    ],
}

SENT_AT, LEFT_OUT = "sent_at", "left_out"


class SendMessage(Action):
    @classmethod
    def validate(cls, options: Any) -> None:
        try:
            addresses(options.email_to)
        except ValueError as error:
            raise ModuleError(f"Recipients of the email: {error}") from None

    def run(self, values: Mapping[str, Any]) -> str:
        now, last, needed = time.time(), self.state.get(SENT_AT), str(values.get("needed") or "")
        left_out = int(self.state.get(LEFT_OUT) or 0)
        # One that seems to be sent later than now is from before the clock was set
        if not needed and last is not None and 0 <= now - last < self.options.pause:
            self.state[LEFT_OUT] = left_out + 1
            return f"Not sent: the last message was less than {self.options.pause:g} seconds ago"
        # A title is one line, whatever is put into it
        title = " ".join(self.fill(self.options.title or "", values).split())
        text = self.fill(self.options.text, values).strip() or title
        if left_out and not needed:
            many = "1 message before this one was" if left_out == 1 else f"{left_out} messages before this one were"
            text += f"\n\n{many} left out."
        by = [] if self.options.send_by == "all" else [self.options.send_by]
        to = addresses(self.options.email_to) if self.options.send_by != "ntfy" else []
        said = self.send_message(text, title, by=by, to=to, needed=needed)
        if needed or said.startswith(NOT_SENT):
            # It isn't one of those that have a time between them, or nothing went out
            return said
        self.state[SENT_AT] = now
        if left_out:
            self.state[LEFT_OUT] = 0
        return said
