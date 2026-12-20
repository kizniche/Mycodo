"""Users, passwords and logins."""

from datetime import timedelta

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select

from mycodo.db import Login, Permission, User
from mycodo.services import NotAllowed, NotFound, ServiceError
from mycodo.services import users as users_module
from mycodo.services.users import TooManyTries, UserService, WrongLogin

# Hashing that takes no time: the real settings make every test wait
QUICK = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)


@pytest.fixture
def users(database):
    return UserService(database, hasher=QUICK)


@pytest.fixture
def admin(users):
    return users.create_first_admin("Kyle", "correct horse", "Kyle@Example.com")


def role(users, key):
    return next(role for role in users.roles() if role.key == key)


def test_the_first_user_is_the_admin_and_there_is_only_one_first(users, database):
    assert not users.has_users()
    admin = users.create_first_admin("Kyle", "correct horse", "Kyle@Example.com")
    assert users.has_users()
    # Names and addresses are kept in lowercase, so they're found however they're typed
    assert (admin.name, admin.email, admin.role.key) == ("kyle", "kyle@example.com", "admin")
    assert admin.may(Permission.EDIT_CODE) and admin.may("edit_users")
    with pytest.raises(NotAllowed, match="There is a user already"):
        users.create_first_admin("mallory", "another password")
    assert [user.name for user in users.all()] == ["kyle"]
    # The password is stored as an Argon2 hash, never as it was typed
    with database.read() as session:
        stored = session.scalars(select(User)).one().password_hash
    assert stored.startswith("$argon2id$") and "correct horse" not in stored


@pytest.mark.parametrize(
    "name, password, email, problem",
    [
        ("k", "correct horse", None, "A user's name is 2 to 64 letters"),
        ("kyle gabriel", "correct horse", None, "A user's name is 2 to 64 letters"),
        ("kyle", "short", None, "A password has at least 8 characters"),
        ("kyle", "x" * 1025, None, "A password has at most 1024 characters"),
        ("kyle", "correct horse", "not-an-address", "That isn't an email address"),
    ],
)
def test_what_a_user_needs(users, name, password, email, problem):
    with pytest.raises(ServiceError, match=problem):
        users.create_first_admin(name, password, email)
    assert not users.has_users()


def test_logging_in_gives_a_token_and_only_its_hash_is_kept(users, admin, database):
    token, login = users.log_in(" KYLE ", "correct horse", user_agent="Firefox", address="192.0.2.7")
    assert login.user.id == admin.id and (login.user_agent, login.address) == ("Firefox", "192.0.2.7")
    assert len(token) >= 40 and login.csrf_token and login.csrf_token != token
    with database.read() as session:
        stored = session.scalars(select(Login)).one()
        assert token not in (stored.token_hash, stored.csrf_token) and len(stored.token_hash) == 64
    found = users.login(token)
    assert found.id == login.id and found.user.role.key == "admin"
    assert users.login("another token") is None and users.login(None) is None and users.login("") is None
    # A second browser is a second login, and each ends on its own
    other, _ = users.log_in("kyle", "correct horse")
    assert len(users.logins(admin.id)) == 2
    users.log_out(token)
    assert users.login(token) is None and users.login(other) is not None


def test_a_wrong_name_and_a_wrong_password_look_the_same(users, admin):
    for name, password in (("kyle", "wrong password"), ("nobody", "correct horse"), ("kyle", "x" * 5000)):
        with pytest.raises(WrongLogin) as error:
            users.log_in(name, password)
        assert str(error.value) == "The name or the password isn't right"


def test_too_many_wrong_passwords_have_to_wait(users, admin, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(users_module.time, "monotonic", lambda: now[0])
    for _ in range(5):
        with pytest.raises(WrongLogin):
            users.log_in("kyle", "a guess", address="192.0.2.7")
    # Also with the right password, and also for another name from the same address
    with pytest.raises(TooManyTries, match="Too many wrong passwords. Try again in 5 minutes") as error:
        users.log_in("kyle", "correct horse", address="192.0.2.7")
    assert 0 < error.value.seconds <= 300
    with pytest.raises(TooManyTries):
        users.log_in("someone-else", "a guess", address="192.0.2.7")
    with pytest.raises(TooManyTries):
        users.log_in("kyle", "correct horse", address="198.51.100.1")
    # After the wait it works, and a right password starts the count again
    now[0] += 301
    users.log_in("kyle", "correct horse", address="192.0.2.7")
    for _ in range(4):
        with pytest.raises(WrongLogin):
            users.log_in("kyle", "a guess", address="198.51.100.1")
    users.log_in("kyle", "correct horse", address="198.51.100.1")


def test_a_login_runs_out_and_lasts_longer_when_its_used(database, monkeypatch):
    users = UserService(database, hasher=QUICK, login_lifetime=timedelta(days=30))
    users.create_first_admin("kyle", "correct horse")
    token, login = users.log_in("kyle", "correct horse")
    real = users_module.utcnow
    later = [timedelta(0)]
    monkeypatch.setattr(users_module, "utcnow", lambda: real() + later[0])
    # Used after three weeks: it lasts 30 days from then
    later[0] = timedelta(days=21)
    assert users.login(token) is not None
    later[0] = timedelta(days=45)
    used = users.login(token)
    assert used is not None and used.expires_at > login.expires_at
    # Not used for longer than that: it's gone, and the next login clears it away
    later[0] = timedelta(days=80)
    assert users.login(token) is None and users.logins(login.user.id) == []
    users.log_in("kyle", "correct horse")
    with database.read() as session:
        assert len(session.scalars(select(Login)).all()) == 1


def test_a_new_password_ends_the_users_other_logins(users, admin):
    here, _ = users.log_in("kyle", "correct horse")
    there, _ = users.log_in("kyle", "correct horse")
    users.set_password(admin.id, "battery staple", keep_login=here)
    assert users.login(here) is not None and users.login(there) is None
    with pytest.raises(WrongLogin):
        users.log_in("kyle", "correct horse")
    users.log_in("kyle", "battery staple")
    with pytest.raises(ServiceError, match="at least 8 characters"):
        users.set_password(admin.id, "short")
    # Logging out everywhere, as after a lost phone
    users.log_out_everywhere(admin.id)
    assert users.logins(admin.id) == []


def test_more_users_their_roles_and_the_last_admin(users, admin):
    editor = users.add("Sam", "another password", role(users, "editor").id, "sam@example.com")
    assert editor.role.key == "editor" and editor.may("edit_settings") and not editor.may("edit_users")
    with pytest.raises(ServiceError, match="There is a user called sam already"):
        users.add("SAM", "another password", role(users, "guest").id)
    with pytest.raises(ServiceError, match="Another user has that email address"):
        users.add("pat", "another password", role(users, "guest").id, "Sam@example.com")
    with pytest.raises(NotFound):
        users.add("pat", "another password", "no-such-role")
    # The only Admin can't be deleted or given a lesser role: Mycodo would have nobody to manage it
    with pytest.raises(NotAllowed, match="This is the only Admin"):
        users.delete(admin.id)
    with pytest.raises(NotAllowed, match="This is the only Admin"):
        users.update(admin.id, role_id=role(users, "editor").id)
    promoted = users.update(editor.id, role_id=role(users, "admin").id, name="Samira", email=None)
    assert (promoted.name, promoted.email, promoted.role.key) == ("samira", None, "admin")
    users.delete(admin.id)
    assert [user.name for user in users.all()] == ["samira"]
    with pytest.raises(NotFound):
        users.get(admin.id)


def test_a_users_own_look(users, admin):
    changed = users.update(admin.id, theme="dark", density="comfortable", language="de")
    assert (changed.theme, changed.density, changed.language) == ("dark", "comfortable", "de")
    assert users.update(admin.id, theme=None).theme is None
    with pytest.raises(ServiceError, match="The theme is one of light, dark"):
        users.update(admin.id, theme="neon")
    with pytest.raises(ServiceError, match="The density is one of compact, comfortable"):
        users.update(admin.id, density="tiny")


def test_a_password_hashed_with_older_settings_is_brought_up_to_date(database):
    old = UserService(database, hasher=PasswordHasher(time_cost=1, memory_cost=8, parallelism=1))
    admin = old.create_first_admin("kyle", "correct horse")
    newer = UserService(database, hasher=PasswordHasher(time_cost=2, memory_cost=16, parallelism=1))
    newer.log_in("kyle", "correct horse")
    with database.read() as session:
        stored = session.get(User, admin.id).password_hash
    assert "m=16,t=2" in stored
    newer.log_in("kyle", "correct horse")
