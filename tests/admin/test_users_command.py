"""mycodo-admin user: the web interface's users from the command line."""

import sys

import pytest
from argon2 import PasswordHasher

from mycodo.admin import users as command
from mycodo.admin.cli import main
from mycodo.admin.system import AdminError
from mycodo.db import Database, upgrade
from mycodo.services.users import UserService, WrongLogin

linux = pytest.mark.skipif(sys.platform == "win32", reason="An installation's paths are Linux's")

QUICK = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


@pytest.fixture
def installed(system, monkeypatch):
    """An installation with its settings and a settings database. Returns its users."""
    system.path("/etc/mycodo").mkdir(parents=True)
    system.path("/etc/mycodo/mycodo.toml").write_text("", encoding="utf-8")
    system.path("/var/lib/mycodo").mkdir(parents=True)
    database = Database(system.path("/var/lib/mycodo/mycodo.db"))
    upgrade(database)
    # Hashing that takes no time, for the command too
    monkeypatch.setattr(command, "UserService", lambda database: UserService(database, hasher=QUICK))
    return UserService(database, hasher=QUICK)


@linux
def test_a_user_who_cant_log_in_gets_a_new_password(system, installed):
    said = []
    command.list_users(system, said.append)
    assert said == ["There are no users yet: the web interface's first page creates the Admin"]
    admin = installed.create_first_admin("kyle", "correct horse", "kyle@example.com")
    guest = next(role for role in installed.roles() if role.key == "guest")
    installed.add("sam", "another password", guest.id)
    token, _ = installed.log_in("kyle", "correct horse")
    said.clear()
    command.list_users(system, said.append)
    assert said == ["kyle  Admin  kyle@example.com", "sam   Guest"]

    command.reset_password(system, " Kyle ", said.append, ask=lambda: "battery staple")
    assert said[-1] == "kyle has a new password, and is logged out everywhere"
    # Whoever had the old password, or a browser that was logged in with it, is out
    assert installed.login(token) is None and installed.logins(admin.id) == []
    with pytest.raises(WrongLogin):
        installed.log_in("kyle", "correct horse")
    installed.log_in("kyle", "battery staple")
    # Run with sudo, it carries on as the mycodo user: what it writes beside the database is the daemon's to use
    assert system.became == "mycodo"

    with pytest.raises(AdminError, match="There's no user called pat. The users: kyle, sam"):
        command.reset_password(system, "pat", said.append, ask=lambda: "battery staple")
    with pytest.raises(AdminError, match="A password has at least 8 characters"):
        command.reset_password(system, "kyle", said.append, ask=lambda: "short")
    installed.log_in("kyle", "battery staple")
    # Someone in the mycodo group can list the users without sudo. A new password needs it, and that's said.
    system.root_user = False
    command.list_users(system, said.append)
    assert said[-2:] == ["kyle  Admin  kyle@example.com", "sam   Guest"]
    with pytest.raises(AdminError, match="^To give a user a new password, run this with sudo$"):
        command.reset_password(system, "kyle", said.append, ask=lambda: "another one here")
    installed.log_in("kyle", "battery staple")


@linux
def test_a_database_another_version_made_is_said_in_a_line(system, installed):
    from sqlalchemy import text

    installed.create_first_admin("kyle", "correct horse")
    # As a database from before a column was added
    database = Database(system.path("/var/lib/mycodo/mycodo.db"))
    with database.write() as session:
        session.execute(text("ALTER TABLE user DROP COLUMN density"))
    with pytest.raises(AdminError, match="The settings database isn't one this version of Mycodo can use") as error:
        command.list_users(system)
    assert "no such column" in str(error.value) and "SELECT" not in str(error.value)
    with pytest.raises(AdminError, match="The settings database isn't one this version of Mycodo can use"):
        command.reset_password(system, "kyle", ask=lambda: "battery staple")


@linux
def test_the_new_password_comes_from_the_terminal_twice_or_from_the_input(system, installed, monkeypatch):
    import io

    installed.create_first_admin("kyle", "correct horse")
    typed = iter(["battery staple", "battery stable"])
    monkeypatch.setattr(command.sys, "stdin", type("Terminal", (), {"isatty": lambda self: True})())
    monkeypatch.setattr(command.getpass, "getpass", lambda prompt: next(typed))
    with pytest.raises(AdminError, match="The two passwords aren't the same"):
        command.reset_password(system, "kyle", lambda line: None)
    installed.log_in("kyle", "correct horse")
    # From a script: one line
    monkeypatch.setattr(command.sys, "stdin", io.StringIO("from a script\n"))
    command.reset_password(system, "kyle", lambda line: None)
    installed.log_in("kyle", "from a script")


@linux
def test_what_the_command_needs(system, monkeypatch):
    # Someone who may not read the settings
    with pytest.raises(AdminError, match="can only be read by root and the mycodo group: run this with sudo"):
        command.list_users(system)
    # An installation whose daemon never ran
    system.path("/etc/mycodo").mkdir(parents=True)
    system.path("/etc/mycodo/mycodo.toml").write_text("", encoding="utf-8")
    with pytest.raises(AdminError, match="Mycodo has no settings yet"):
        command.list_users(system)
    assert not system.path("/var/lib/mycodo/mycodo.db").exists()
    # Someone who isn't root stays who they are
    system.root_user = False
    system.became = None
    with pytest.raises(AdminError):
        command.list_users(system)
    assert system.became is None


def test_the_command_line_says_what_is_wrong_in_a_line(capsys, monkeypatch):
    def refuses(system, *more):
        raise AdminError("/etc/mycodo/mycodo.toml can only be read by root and the mycodo group")

    asked = []
    monkeypatch.setattr(command, "list_users", refuses)
    monkeypatch.setattr(command, "reset_password", lambda system, name: asked.append(name))
    assert main(["user", "list"]) == 1
    assert (
        capsys.readouterr().err
        == "mycodo-admin: /etc/mycodo/mycodo.toml can only be read by root and the mycodo group\n"
    )
    assert main(["user", "reset-password", "kyle"]) == 0 and asked == ["kyle"]
    with pytest.raises(SystemExit):
        main(["user"])
    with pytest.raises(SystemExit):
        main(["user", "reset-password"])
