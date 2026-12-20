"""Users, passwords and logins."""

import threading
import time
from datetime import timedelta

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select

from mycodo.db import Login, Permission, User
from mycodo.services import NotAllowed, NotFound, ServiceError
from mycodo.services import users as users_module
from mycodo.services.users import TooBusy, TooManyTries, UserService, WrongLogin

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


class Watched:
    """A hasher that counts what it's asked to do, and how many passwords it checks at the same time."""

    def __init__(self, slow=0.0):
        self.slow, self.hashes, self.checks, self.at_once, self.most = slow, 0, 0, 0, 0
        self._lock = threading.Lock()

    def hash(self, password):
        self.hashes += 1
        return QUICK.hash(password)

    def verify(self, hashed, password):
        with self._lock:
            self.checks += 1
            self.at_once += 1
            self.most = max(self.most, self.at_once)
        try:
            time.sleep(self.slow)
            return QUICK.verify(hashed, password)
        finally:
            with self._lock:
                self.at_once -= 1

    def check_needs_rehash(self, hashed):
        return False


def at_once(count, log_in):
    """Run ``log_in(number)`` in this many threads at the same moment. Returns how each ended."""
    outcomes = []

    def one(number):
        try:
            log_in(number)
            outcomes.append("in")
        except WrongLogin:
            outcomes.append("wrong")
        except TooManyTries:
            outcomes.append("refused")
        except TooBusy:
            outcomes.append("busy")

    threads = [threading.Thread(target=one, args=(number,)) for number in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return sorted(outcomes)


def test_many_logins_at_the_same_moment_count_like_many_in_a_row(database):
    hasher = Watched(slow=0.05)
    users = UserService(database, hasher=hasher)
    users.create_first_admin("kyle", "correct horse")
    # 40 guesses at once: 5 are checked, the rest are refused without a password being hashed
    outcomes = at_once(40, lambda number: users.log_in("kyle", "a guess", address="192.0.2.7"))
    assert outcomes == ["refused"] * 35 + ["wrong"] * 5
    # And no more than two passwords are ever hashed at the same time: each takes memory
    assert hasher.checks == 5 and hasher.most <= 2


def test_a_login_that_waits_too_long_for_its_turn_is_told_to_come_back(database, monkeypatch):
    hasher = Watched(slow=0.5)
    users = UserService(database, hasher=hasher)
    users.create_first_admin("kyle", "correct horse")
    monkeypatch.setattr(users_module, "HASH_WAIT", 0.05)
    # Three from three places, for three names: nothing is over its tries, and two are checked at once
    outcomes = at_once(3, lambda number: users.log_in(f"nobody{number}", "a guess", address=f"192.0.2.{number}"))
    assert outcomes == ["busy", "wrong", "wrong"] and hasher.most == 2
    with pytest.raises(TooBusy, match="Mycodo is busy checking other logins. Try again in a moment"):
        raise TooBusy


def test_the_count_of_tries_keeps_only_what_still_counts(users, admin, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(users_module.time, "monotonic", lambda: now[0])
    kept = users._tries._tries
    # A right password leaves nothing behind
    users.log_in("kyle", "correct horse", address="192.0.2.7")
    assert kept == {}
    # A name longer than a name can be is a try from its address, and the name isn't kept
    with pytest.raises(WrongLogin):
        users.log_in("x" * 100_000, "a guess", address="192.0.2.7")
    assert list(kept) == ["address:192.0.2.7"]
    for number in range(4):
        with pytest.raises(WrongLogin):
            users.log_in(f"nobody{number}", "a guess", address="192.0.2.7")
    assert len(kept) == 5
    # A try that's refused isn't kept either: asking makes no entry
    with pytest.raises(TooManyTries):
        users.log_in("someone-new", "a guess", address="192.0.2.7")
    assert len(kept) == 5 and "name:someone-new" not in kept
    # Tries that have run out go when their key is next asked about
    now[0] += 301
    users.log_in("kyle", "correct horse", address="192.0.2.7")
    assert "address:192.0.2.7" not in kept and len(kept) == 4
    # And the rest are cleared away once there are many
    for number in range(150):
        with pytest.raises(WrongLogin):
            users.log_in(f"guess{number}", "a guess", address=f"198.51.100.{number}")
    assert len(kept) > 256
    now[0] += 301
    with pytest.raises(WrongLogin):
        users.log_in("nobody", "a guess", address="192.0.2.9")
    assert sorted(kept) == ["address:192.0.2.9", "name:nobody"]


def test_a_right_password_isnt_held_against_its_address(users, admin):
    for _ in range(4):
        with pytest.raises(WrongLogin):
            users.log_in("nobody", "a guess", address="192.0.2.7")
    # Ten right logins from the address that had four wrong ones: none of them counts as a try
    for _ in range(10):
        users.log_in("kyle", "correct horse", address="192.0.2.7")
    with pytest.raises(WrongLogin):
        users.log_in("kyle", "a guess", address="192.0.2.7")
    with pytest.raises(TooManyTries):
        users.log_in("kyle", "correct horse", address="192.0.2.7")


def test_a_login_that_is_extended_says_so(database, monkeypatch):
    users = UserService(database, hasher=QUICK)
    users.create_first_admin("kyle", "correct horse")
    token, login = users.log_in("kyle", "correct horse")
    assert not login.renewed and not users.login(token).renewed
    real = users_module.utcnow
    monkeypatch.setattr(users_module, "utcnow", lambda: real() + timedelta(minutes=2))
    # Used after more than a minute: it runs from now, and the caller is told, for the browser's cookie
    used = users.login(token)
    assert used.renewed and used.expires_at > login.expires_at
    assert not users.login(token).renewed


def test_a_password_isnt_hashed_for_a_first_admin_there_cant_be(database):
    hasher = Watched()
    users = UserService(database, hasher=hasher)
    users.create_first_admin("kyle", "correct horse")
    hashed = hasher.hashes
    with pytest.raises(NotAllowed, match="There is a user already"):
        users.create_first_admin("mallory", "another password")
    assert hasher.hashes == hashed


def test_only_a_few_logins_wait_for_their_turn(database, monkeypatch):
    hasher = Watched(slow=0.4)
    users = UserService(database, hasher=hasher)
    users.create_first_admin("kyle", "correct horse")
    # 30 from 30 places for 30 names, so none is over its tries: 2 are checked at a time and 4 wait.
    # The rest are told at once, and don't hold a thread each while they wait.
    started = time.monotonic()
    outcomes = at_once(30, lambda number: users.log_in(f"nobody{number}", "a guess", address=f"192.0.2.{number}"))
    assert outcomes.count("busy") >= 20 and outcomes.count("wrong") <= 10 and hasher.most <= 2
    assert time.monotonic() - started < 5


def test_a_wrong_login_says_whether_the_name_is_a_users_for_the_log_only(users, admin):
    with pytest.raises(WrongLogin) as known:
        users.log_in("kyle", "a guess")
    with pytest.raises(WrongLogin) as unknown:
        users.log_in("nobody", "a guess")
    assert known.value.known_name and not unknown.value.known_name
    # What whoever tried is told is the same
    assert str(known.value) == str(unknown.value)


def test_a_password_that_is_a_users_is_rehashed_whatever_the_rules_are_now(database, monkeypatch):
    old = UserService(database, hasher=PasswordHasher(time_cost=1, memory_cost=8, parallelism=1))
    old.create_first_admin("kyle", "correct horse")
    # The shortest password allowed was raised since, and the hashing was made stronger
    monkeypatch.setattr(users_module, "PASSWORD_MIN", 20)
    newer = UserService(database, hasher=PasswordHasher(time_cost=2, memory_cost=16, parallelism=1))
    newer.log_in("kyle", "correct horse")
    newer.log_in("kyle", "correct horse")
