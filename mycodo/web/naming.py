"""What's in front of the title of every page: this Mycodo's name, so its tabs can be told from those of another one."""

import socket

from mycodo.services import ServiceError
from mycodo.services.settings import TITLE, TITLE_MOST, TITLE_NAME, TITLES, SettingsService


def computer() -> str:
    """The name of this computer, without its network's."""
    return socket.gethostname().split(".")[0]


class Naming:
    """What the titles begin with. It's in every page, so it's kept here and read from the settings once."""

    def __init__(self, settings: SettingsService) -> None:
        self._settings = settings
        self._kept: tuple[str, str] | None = None

    def chosen(self) -> tuple[str, str]:
        """Which of TITLES it is, and the name of one's own."""
        if self._kept is None:
            self._kept = str(self._settings.get(TITLE)), str(self._settings.get(TITLE_NAME))
        return self._kept

    def front(self) -> str:
        """What a title begins with, or ""."""
        which, name = self.chosen()
        return {"computer": computer(), "name": name}.get(which, "")

    def choose(self, which: str, name: str) -> None:
        name = " ".join(name.split())
        if which not in TITLES:
            raise ServiceError("Select what the titles begin with")
        if which == "name" and not name:
            raise ServiceError("Enter a name")
        if len(name) > TITLE_MOST or not name.isprintable():
            raise ServiceError(f"A name has {TITLE_MOST} characters at most")
        self._settings.set(TITLE, which)
        self._settings.set(TITLE_NAME, name)
        self._kept = which, name
