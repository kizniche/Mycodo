"""Users, passwords and logins."""

import threading
import time
from datetime import timedelta

import pytest
from argon2 import PasswordHasher
from sqlalchemy import select

from mycodo.db import ApiKey, KnownBrowser, Login, Permission, User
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
        ("k", "correct horse", None, "A username is 2 to 64 letters"),
        ("kyle gabriel", "correct horse", None, "A username is 2 to 64 letters"),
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
        assert str(error.value) == "The username or the password isn't right"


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
    assert changed.menu_place is None and users.update(admin.id, menu_place="top").menu_place == "top"
    with pytest.raises(ServiceError, match="The menu's place is one of side, top"):
        users.update(admin.id, menu_place="bottom")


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
    assert list(kept) == ["place:192.0.2.7"]
    for number in range(4):
        with pytest.raises(WrongLogin):
            users.log_in(f"nobody{number}", "a guess", address="192.0.2.7")
    assert len(kept) == 5
    # A try that's refused isn't kept either: asking makes no entry
    with pytest.raises(TooManyTries):
        users.log_in("someone-new", "a guess", address="192.0.2.7")
    assert len(kept) == 5 and "strangers:someone-new" not in kept
    # Tries that have run out go when their key is next asked about
    now[0] += 301
    users.log_in("kyle", "correct horse", address="192.0.2.7")
    assert "place:192.0.2.7" not in kept and len(kept) == 4
    # And the rest are cleared away once there are many
    for number in range(150):
        with pytest.raises(WrongLogin):
            users.log_in(f"guess{number}", "a guess", address=f"198.51.100.{number}")
    assert len(kept) > 256
    now[0] += 301
    with pytest.raises(WrongLogin):
        users.log_in("nobody", "a guess", address="192.0.2.9")
    assert sorted(kept) == ["place:192.0.2.9", "strangers:nobody"]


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


def guess(users, name, address, password="a guess", browser=None):
    """One try. Returns how it ended."""
    try:
        users.log_in(name, password, address=address, browser=browser)
    except WrongLogin:
        return "wrong"
    except TooManyTries:
        return "refused"
    return "in"


def test_nobody_else_can_lock_a_user_out_of_a_browser_the_user_is_known_in(users, admin):
    # Kyle logs in: his browser keeps a token of its own from then on
    _, login = users.log_in("kyle", "correct horse", address="192.0.2.10")
    browser = login.browser_token
    assert browser and len(browser) >= 32
    # Someone else guesses at his name until they're refused: from elsewhere, and from his own address
    assert [guess(users, "kyle", "203.0.113.66") for _ in range(6)] == ["wrong"] * 5 + ["refused"]
    assert guess(users, "kyle", "192.0.2.10", "correct horse") == "refused"
    # Kyle's browser still gets in, and a typing mistake of his own there is only that
    assert guess(users, "kyle", "192.0.2.10", "correct horse", browser) == "in"
    assert guess(users, "kyle", "192.0.2.10", browser=browser) == "wrong"
    assert guess(users, "kyle", "192.0.2.10", "correct horse", browser) == "in"
    # The same token is kept, so the browser's cookie stays the one it has
    _, again = users.log_in("kyle", "correct horse", address="192.0.2.10", browser=browser)
    assert again.browser_token == browser


def test_coming_from_many_places_doesnt_buy_more_guesses_at_a_name(users, admin):
    _, login = users.log_in("kyle", "correct horse", address="192.0.2.10")
    # Five guesses in all at one name for everyone its user isn't known to, however many places they come from
    outcomes = [guess(users, "kyle", f"203.0.113.{number}") for number in range(1, 9)]
    assert outcomes == ["wrong"] * 5 + ["refused"] * 3
    # Also with the right password: knowing it isn't what's being checked while guessing is refused
    assert guess(users, "kyle", "203.0.113.200", "correct horse") == "refused"
    # Being on the user's own network, or at the user's own address, makes nobody known
    assert guess(users, "kyle", "192.0.2.10") == "refused"
    # Neither does a token that's made up, or another user's
    assert guess(users, "kyle", "192.0.2.10", browser="x" * 43) == "refused"
    other = users.add("sam", "another password", role(users, "admin").id)
    _, sams = users.log_in("sam", "another password", address="192.0.2.20")
    assert guess(users, "kyle", "192.0.2.20", browser=sams.browser_token) == "refused"
    assert other.name == "sam"
    # Kyle's own browser is in all the while
    assert guess(users, "kyle", "192.0.2.10", "correct horse", login.browser_token) == "in"
    # A name that isn't anyone's is counted the same way, so the answer doesn't say which names there are
    outcomes = [guess(users, "nobody", f"203.0.113.{number}") for number in range(11, 19)]
    assert outcomes == ["wrong"] * 5 + ["refused"] * 3


def test_a_known_browser_has_tries_of_its_own_and_no_more(users, admin, database, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(users_module.time, "monotonic", lambda: now[0])
    # Four wrong tries in a new browser, then the right password: in, and known from now on
    assert [guess(users, "kyle", "198.51.100.5") for _ in range(4)] == ["wrong"] * 4
    _, login = users.log_in("kyle", "correct horse", address="198.51.100.5")
    browser = login.browser_token
    with database.read() as session:
        (kept,) = session.scalars(select(KnownBrowser)).all()
        # Only the token's hash is stored
        assert kept.token_hash != browser and len(kept.token_hash) == 64
    now[0] += 301
    # Whoever sits at that browser has five tries, and then it waits too
    tries = [guess(users, "kyle", "198.51.100.5", browser=browser) for _ in range(6)]
    assert tries == ["wrong"] * 5 + ["refused"]
    assert guess(users, "kyle", "198.51.100.5", "correct horse", browser) == "refused"
    # That used up none of the strangers' tries, and they none of its
    assert [guess(users, "kyle", "203.0.113.66") for _ in range(6)] == ["wrong"] * 5 + ["refused"]
    now[0] += 301
    assert guess(users, "kyle", "198.51.100.5", "correct horse", browser) == "in"
    # A new password, and no browser is the user's own until it was typed there: whoever had the old
    # password may have logged in from a browser of theirs
    users.set_password(admin.id, "battery staple")
    with database.read() as session:
        assert session.scalars(select(KnownBrowser)).all() == []
    assert [guess(users, "kyle", "203.0.113.66") for _ in range(5)] == ["wrong"] * 5
    assert guess(users, "kyle", "198.51.100.5", "battery staple", browser) == "refused"


def test_an_ipv6_network_is_one_place_for_strangers(users, admin):
    # One machine has as many IPv6 addresses as it likes: five tries for the lot, whatever the names
    outcomes = [guess(users, f"name{number}", f"2001:db8:0:1::{number}") for number in range(1, 8)]
    assert outcomes == ["wrong"] * 5 + ["refused"] * 2
    assert guess(users, "name9", "2001:db8:0:2::1") == "wrong"
    # A neighbour on the user's own network is a stranger like any other: they can't use up the tries
    # of the user's browser, and get no more guesses than strangers have
    _, login = users.log_in("kyle", "correct horse", address="2001:db8:7:7::10")
    assert [guess(users, "kyle", f"2001:db8:7:7::{number}") for number in range(20, 27)] == ["wrong"] * 5 + [
        "refused"
    ] * 2
    assert guess(users, "kyle", "192.0.2.77") == "refused"
    assert guess(users, "kyle", "2001:db8:7:7::10", "correct horse", login.browser_token) == "in"
    # An IPv4 address written the IPv6 way is that IPv4 address
    assert users_module._place("::ffff:192.0.2.7") == users_module._place("192.0.2.7") == "192.0.2.7"
    assert users_module._place("2001:db8:7:7::10") == "2001:db8:7:7::/64"
    assert users_module._place("fe80::1%eth0") == "fe80::/64"
    assert users_module._place(None) is None and users_module._place("") is None
    assert users_module._place("not-an-address") == "not-an-address"


def test_only_the_newest_browsers_of_a_user_are_remembered(users, admin, database):
    tokens = []
    for number in range(users_module.BROWSERS_KEPT + 5):
        _, login = users.log_in("kyle", "correct horse", address=f"198.51.100.{number}")
        tokens.append(login.browser_token)
    with database.read() as session:
        assert len(session.scalars(select(KnownBrowser)).all()) == users_module.BROWSERS_KEPT
    assert len(set(tokens)) == len(tokens)
    # The oldest one is a stranger's browser again, the newest is known
    for _ in range(5):
        guess(users, "kyle", "203.0.113.66")
    assert guess(users, "kyle", "198.51.100.0", "correct horse", tokens[0]) == "refused"
    assert guess(users, "kyle", "198.51.100.1", "correct horse", tokens[-1]) == "in"
    # They go with the user
    other = users.add("sam", "another password", role(users, "admin").id)
    users.log_in("sam", "another password", address="192.0.2.1")
    users.delete(other.id)
    with database.read() as session:
        assert all(kept.user_id == admin.id for kept in session.scalars(select(KnownBrowser)))


def test_a_token_someone_else_put_into_the_browser_isnt_made_the_users(users, admin):
    # The browser sends a token the server never gave this user: one somebody chose, or another user's
    planted = "p" * 43
    _, login = users.log_in("kyle", "correct horse", address="192.0.2.10", browser=planted)
    assert login.browser_token != planted and len(login.browser_token) >= 32
    other = users.add("sam", "another password", role(users, "admin").id)
    _, sams = users.log_in("sam", "another password", address="192.0.2.20")
    _, again = users.log_in("kyle", "correct horse", address="192.0.2.10", browser=sams.browser_token)
    assert again.browser_token not in (planted, sams.browser_token) and other.name == "sam"
    # Whoever has the planted token is a stranger with it: five guesses in all, and the user isn't kept
    # out of the browser that has the token the server gave it
    assert [guess(users, "kyle", "203.0.113.66", browser=planted) for _ in range(6)] == ["wrong"] * 5 + ["refused"]
    assert guess(users, "kyle", "203.0.113.66") == "refused"
    assert guess(users, "kyle", "192.0.2.10", "correct horse", again.browser_token) == "in"
    # A token that is this user's already is kept as it is
    _, same = users.log_in("kyle", "correct horse", address="192.0.2.10", browser=again.browser_token)
    assert same.browser_token == again.browser_token


def test_a_key_for_the_api_acts_as_its_user_and_only_its_hash_is_kept(users, admin, database):
    key, made = users.add_api_key(admin.id, "  Greenhouse script ")
    assert key.startswith("mycodo_") and len(key) == 50
    assert (made.name, made.last_used_at) == ("Greenhouse script", None)
    with database.read() as session:
        (stored,) = session.scalars(select(ApiKey)).all()
        assert key not in (stored.key_hash, stored.name) and len(stored.key_hash) == 64
    assert users.api_key_user(key) == users.get(admin.id)
    for wrong in (None, "", key[:-1], key + "x", key.removeprefix("mycodo_"), "mycodo_" + "x" * 400):
        assert users.api_key_user(wrong) is None
    # It does what the user's role may at the time it's used, not at the time it was made
    sam = users.add("sam", "another password", role(users, "admin").id)
    sams, _ = users.add_api_key(sam.id, "Greenhouse script")
    users.update(sam.id, role_id=role(users, "monitor").id)
    assert users.api_key_user(sams).role.key == "monitor"
    # A user's keys are their own to list and delete, and go with the user
    assert [one.name for one in users.api_keys(admin.id)] == ["Greenhouse script"]
    with pytest.raises(NotFound, match="There's no such key"):
        users.delete_api_key(sam.id, made.id)
    users.delete_api_key(admin.id, made.id)
    assert users.api_key_user(key) is None and users.api_keys(admin.id) == []
    with pytest.raises(NotFound):
        users.delete_api_key(admin.id, made.id)
    users.delete(sam.id)
    assert users.api_key_user(sams) is None


def test_what_a_key_needs_and_how_many_a_user_has(users, admin, monkeypatch):
    users.add_api_key(admin.id, "one")
    for name, problem in (
        (" ", "A key needs a name"),
        ("x" * 101, "at most 100 characters"),
        ("one", "You have a key called one already"),
    ):
        with pytest.raises(ServiceError, match=problem):
            users.add_api_key(admin.id, name)
    with pytest.raises(NotFound):
        users.add_api_key("no-such-user", "one")
    monkeypatch.setattr(users_module, "API_KEYS_PER_USER", 2)
    users.add_api_key(admin.id, "two")
    with pytest.raises(ServiceError, match="A user has at most 2 keys"):
        users.add_api_key(admin.id, "three")


def test_when_a_key_was_last_used_is_written_once_a_minute(users, admin, database, monkeypatch):
    key, made = users.add_api_key(admin.id, "one")
    users.api_key_user(key)
    first = users.api_keys(admin.id)[0].last_used_at
    assert first is not None
    users.api_key_user(key)
    assert users.api_keys(admin.id)[0].last_used_at == first
    with database.write() as session:
        session.get(ApiKey, made.id).last_used_at = first - timedelta(minutes=2)
    users.api_key_user(key)
    assert users.api_keys(admin.id)[0].last_used_at >= first


def test_a_user_changes_their_password_with_the_one_they_have(users, admin, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(users_module.time, "monotonic", lambda: now[0])
    here, _ = users.log_in("kyle", "correct horse")
    there, _ = users.log_in("kyle", "correct horse")
    key, _ = users.add_api_key(admin.id, "one")
    with pytest.raises(ServiceError, match="at least 8 characters"):
        users.change_password(admin.id, "correct horse", "short", keep_login=here)
    with pytest.raises(WrongLogin):
        users.change_password(admin.id, "x" * 2000, "battery staple", keep_login=here)
    assert users.login(there) is not None and users.api_key_user(key) is not None
    users.change_password(admin.id, "correct horse", "battery staple", keep_login=here)
    # As any new password: the other logins end and the keys go. The login it was changed in stays.
    assert users.login(here) is not None and users.login(there) is None
    assert users.api_key_user(key) is None
    users.log_in("kyle", "battery staple")
    # Guesses at the current password are counted for the user, and a right one starts the count again
    for _ in range(4):
        with pytest.raises(WrongLogin):
            users.change_password(admin.id, "a guess", "another one!")
    users.change_password(admin.id, "battery staple", "another one!")
    for _ in range(5):
        with pytest.raises(WrongLogin):
            users.change_password(admin.id, "a guess", "the next one")
    with pytest.raises(TooManyTries):
        users.change_password(admin.id, "another one!", "the next one")
    # Which doesn't keep the user from logging in, or anyone else from changing theirs
    users.log_in("kyle", "another one!")
    sam = users.add("sam", "another password", role(users, "editor").id)
    users.change_password(sam.id, "another password", "sam's new one")
    now[0] += 301
    users.change_password(admin.id, "another one!", "the next one")
    with pytest.raises(NotFound):
        users.change_password("no-such-user", "another one!", "the next one")


def test_the_browser_a_password_is_changed_in_is_known_by_a_new_token(users, admin, database):
    _, before = users.log_in("kyle", "correct horse", address="192.0.2.10")
    browser = users.change_password(admin.id, "correct horse", "battery staple")
    assert browser != before.browser_token and len(browser) >= 32
    with database.read() as session:
        assert len(session.scalars(select(KnownBrowser)).all()) == 1
    assert [guess(users, "kyle", "203.0.113.66") for _ in range(6)] == ["wrong"] * 5 + ["refused"]
    # The token from before the change is a stranger's now, and the new one is the user's
    assert guess(users, "kyle", "192.0.2.10", "battery staple", before.browser_token) == "refused"
    assert guess(users, "kyle", "192.0.2.10", "battery staple", browser) == "in"
