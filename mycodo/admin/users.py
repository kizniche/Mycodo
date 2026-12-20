"""mycodo-admin user: the web interface's users from the command line.

For someone who can't log in any more: whoever may run sudo on the system can give a user a
new password. Unlike install and status, this needs Mycodo's own environment.
"""

import contextlib
import getpass
import os
import sys
from collections.abc import Callable, Iterator

from sqlalchemy.exc import SQLAlchemyError

from mycodo import config
from mycodo.admin.system import CONFIG, ETC, USER, AdminError, System
from mycodo.admin.system import say as say_aloud
from mycodo.db import Database, current_revision
from mycodo.services import ServiceError, UserService

Say = Callable[[str], None]


def list_users(system: System, say: Say = say_aloud) -> None:
    with _readable():
        users = _users(system).all()
    if not users:
        say("There are no users yet: the web interface's first page creates the Admin")
        return
    width = max(len(user.name) for user in users)
    for user in users:
        say(f"{user.name:<{width}}  {user.role.name}" + (f"  {user.email}" if user.email else ""))


def reset_password(system: System, name: str, say: Say = say_aloud, ask: Callable[[], str] | None = None) -> None:
    """Give a user a new password and end their logins.

    :param ask: where the new password comes from, when not the terminal or the input
    """
    if not system.is_root():
        # Someone in the mycodo group can read the settings database, and can't write it
        raise AdminError("To give a user a new password, run this with sudo")
    users = _users(system)
    wanted = name.strip().lower()
    with _readable():
        known = users.all()
    found = next((user for user in known if user.name == wanted), None)
    if found is None:
        names = ", ".join(user.name for user in known) or "none yet"
        raise AdminError(f"There's no user called {wanted}. The users: {names}")
    password = (ask or _ask)()
    try:
        with _readable():
            users.set_password(found.id, password)
    except ServiceError as error:
        raise AdminError(str(error)) from None
    say(f"{found.name} has a new password, and is logged out everywhere")


@contextlib.contextmanager
def _readable() -> Iterator[None]:
    """A database whose tables aren't this version's is said in a line, not as a traceback."""
    try:
        yield
    except SQLAlchemyError as error:
        # The first line is what's wrong; the rest is the statement
        reason = str(getattr(error, "orig", None) or error).splitlines()[0]
        raise AdminError(
            f"The settings database isn't one this version of Mycodo can use ({reason}). It may be from "
            "another version: install again, or start with new settings (mycodo-admin install --new-database)"
        ) from None


def _ask() -> str:
    if not sys.stdin.isatty():
        # From a script: one line of the input
        return sys.stdin.readline().rstrip("\r\n")
    password = getpass.getpass("New password: ")
    if getpass.getpass("The same again: ") != password:
        raise AdminError("The two passwords aren't the same")
    return password


def _users(system: System) -> UserService:
    if not os.access(system.path(ETC), os.R_OK | os.X_OK) or not os.access(system.path(CONFIG), os.R_OK):
        raise AdminError(f"{CONFIG} can only be read by root and the {USER} group: run this with sudo")
    if system.is_root():
        # As the mycodo user from here on: what root writes beside the database, the daemon couldn't
        system.become(USER)
    try:
        settings = config.load(system.path(CONFIG))
        file = system.path(settings.database)
        database = Database(file) if file.exists() else None
        if database is None or current_revision(database) is None:
            raise AdminError("Mycodo has no settings yet: its daemon makes them when it first starts")
    except config.ConfigError as error:
        raise AdminError(str(error)) from None
    except (OSError, SQLAlchemyError) as error:
        raise AdminError(f"The settings database can't be opened: {error}") from None
    return UserService(database)
