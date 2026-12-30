"""Users: who may use Mycodo, their passwords and their logins.

Every rule about accounts is here once. A password is stored only as an Argon2 hash. A login is a
random token in the browser's cookie, stored only as its hash, so it can be ended from the
server: logging out, "log out everywhere", and changing a password all do.
"""

import contextlib
import hashlib
import ipaddress
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Final

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from mycodo.db import ApiKey, Dashboard, Database, KnownBrowser, Login, Role, User
from mycodo.db.base import utcnow
from mycodo.services.devices import NotAllowed, NotFound, ServiceError

# How long a login lasts after it was last used
LOGIN_LIFETIME = timedelta(days=30)
# A login's "last used" is written at most this often, not with every page
SEEN_EVERY = timedelta(minutes=1)
# Wrong passwords allowed within the time below: from one browser the user is known in, and otherwise
# from one place whatever the names, and for one name from everywhere taken together (see UserService.log_in)
TRIES, TRIES_WITHIN = 5, 300.0
# The browsers a user has logged in from that are remembered, the newest first
BROWSERS_KEPT = 20
# What an API key starts with, so one is recognised for what it is where it turns up
API_KEY_PREFIX = "mycodo_"
API_KEYS_PER_USER = 50
API_KEY_NAME_MAX = 100
_BROWSER_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
PASSWORD_MIN, PASSWORD_MAX = 8, 1024
# A user's name is at most this long: a longer one isn't looked for, or kept by the count of tries
NAME_MAX = 64
# Passwords hashed at the same time. Each takes tens of megabytes for a moment, which is what makes
# guessing costly: without a limit, many logins at once would take all the memory a Raspberry Pi has.
HASHES_AT_ONCE = 2
# Seconds a login waits for its turn before it's told to come back, and how many wait at most:
# each one that waits holds one of the threads the pages are served from
HASH_WAIT = 10.0
HASHES_WAITING = 4
THEMES = ("light", "dark")
DENSITIES = ("compact", "comfortable")
MENU_PLACES = ("side", "top")
# What can open after a login beside a dashboard: the page with every device
OVERVIEW = "overview"
_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{1,63}")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class WrongLogin(ServiceError):
    """The username or the password isn't right. Which of the two isn't said to whoever tried."""

    def __init__(self, known_name: bool = False) -> None:
        super().__init__("The username or the password isn't right")
        # For the log only: a name that isn't a user's may be a password typed into the wrong field
        self.known_name = known_name


class TooBusy(ServiceError):
    """More passwords are being checked than Mycodo checks at once, and this one waited long enough."""

    def __init__(self) -> None:
        super().__init__("Mycodo is busy checking other logins. Try again in a moment")


class TooManyTries(ServiceError):
    """Too many wrong passwords: try again after ``seconds``."""

    def __init__(self, seconds: float) -> None:
        minutes = max(1, round(seconds / 60))
        super().__init__(f"Too many wrong passwords. Try again in {minutes} minute{'' if minutes == 1 else 's'}")
        self.seconds = seconds


@dataclass(frozen=True)
class RoleInfo:
    id: str
    name: str
    # Set for a built-in role: admin, editor, monitor, guest, kiosk
    key: str | None
    permissions: frozenset[str]


@dataclass(frozen=True)
class UserInfo:
    id: str
    name: str
    email: str | None
    role: RoleInfo
    language: str | None
    theme: str | None
    density: str | None
    menu_place: str | None
    # What opens after a login: a dashboard's ID, "overview", or None for the first dashboard
    landing_page: str | None
    created_at: datetime

    def may(self, permission: str) -> bool:
        return str(permission) in self.role.permissions


@dataclass(frozen=True)
class LoginInfo:
    id: str
    user: UserInfo
    csrf_token: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    user_agent: str | None
    address: str | None
    # Its time was moved forward by this request: the browser's cookie has to last as long
    renewed: bool = False
    # After a right password: the token the browser keeps to be known by the next time it logs in
    browser_token: str | None = None


@dataclass(frozen=True)
class ApiKeyInfo:
    """A key for the API, without the key: that's only known when it's made."""

    id: str
    name: str
    created_at: datetime
    last_used_at: datetime | None


class _Unset(Enum):
    UNSET = "unset"


UNSET: Final = _Unset.UNSET


class _Tries:
    """Tries at a password, by name and by address, kept in memory: enough to slow guessing down.

    A try is counted when it starts, before the password is checked, so many at the same moment
    count like many in a row. A key is only kept while it has tries that still count.
    """

    # With more keys than this, the ones whose tries have all run out are cleared away
    _SWEEP_ABOVE = 256

    def __init__(self, allowed: int, within: float) -> None:
        self._allowed, self._within = allowed, within
        self._tries: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def start(self, keys: list[str]) -> float:
        """Count a try for these keys. Returns 0, or the seconds to wait when one of them has had
        its tries: then nothing is counted."""
        with self._lock:
            now = time.monotonic()
            wait = 0.0
            for key in keys:
                tries = self._recent(key, now)
                if tries is not None and len(tries) >= self._allowed:
                    wait = max(wait, tries[0] + self._within - now)
            if wait > 0:
                return wait
            for key in keys:
                self._tries.setdefault(key, deque()).append(now)
            if len(self._tries) > self._SWEEP_ABOVE:
                for key in list(self._tries):
                    self._recent(key, now)
            return 0.0

    def right(self, cleared: list[str], forgiven: list[str]) -> None:
        """The password was right: the count of ``cleared`` starts again, and this try isn't held
        against ``forgiven``."""
        with self._lock:
            for key in cleared:
                self._tries.pop(key, None)
            for key in forgiven:
                tries = self._tries.get(key)
                if tries:
                    tries.pop()
                    if not tries:
                        del self._tries[key]

    def _recent(self, key: str, now: float) -> deque[float] | None:
        """The tries of a key that still count, or None when it has none: then it isn't kept."""
        tries = self._tries.get(key)
        if tries is None:
            return None
        while tries and tries[0] + self._within <= now:
            tries.popleft()
        if not tries:
            del self._tries[key]
            return None
        return tries


class UserService:
    def __init__(
        self,
        database: Database,
        hasher: PasswordHasher | None = None,
        login_lifetime: timedelta = LOGIN_LIFETIME,
    ) -> None:
        """
        :param hasher: how passwords are hashed. The tests give a quick one.
        """
        self._database = database
        self._hasher = hasher or PasswordHasher()
        self._lifetime = login_lifetime
        self._tries = _Tries(TRIES, TRIES_WITHIN)
        self._hashing = threading.BoundedSemaphore(HASHES_AT_ONCE)
        self._waiting, self._waiting_lock = 0, threading.Lock()
        # Checked against when a name isn't known, so a wrong name takes as long as a wrong password
        self._no_user = self._hasher.hash(secrets.token_urlsafe(16))

    # Users

    def has_users(self) -> bool:
        with self._database.read() as session:
            return bool(session.scalar(select(func.count()).select_from(User)))

    def create_first_admin(self, name: str, password: str, email: str | None = None) -> UserInfo:
        """The first user of a new installation, who gets the Admin role. Refused once there is a user."""
        taken = NotAllowed("There is a user already: log in, and add more users in the settings")
        if self.has_users():
            # Said before the password is hashed, which costs
            raise taken
        hashed = self._hashed(password)
        with self._database.write() as session:
            # Counted inside the write: two browsers on the first page don't both get an Admin
            if session.scalar(select(func.count()).select_from(User)):
                raise taken
            admin = session.scalars(select(Role).where(Role.key == "admin")).one()
            return self._add(session, name, hashed, admin, email)

    def add(self, name: str, password: str, role_id: str, email: str | None = None) -> UserInfo:
        hashed = self._hashed(password)
        with self._database.write() as session:
            role = session.get(Role, role_id)
            if role is None:
                raise NotFound("There's no such role")
            return self._add(session, name, hashed, role, email)

    def get(self, user_id: str) -> UserInfo:
        with self._database.read() as session:
            return _user_info(self._user(session, user_id))

    def all(self) -> list[UserInfo]:
        with self._database.read() as session:
            return [_user_info(user) for user in session.scalars(select(User).order_by(User.name))]

    def roles(self) -> list[RoleInfo]:
        with self._database.read() as session:
            return [_role_info(role) for role in session.scalars(select(Role).order_by(Role.name))]

    def update(
        self,
        user_id: str,
        *,
        name: str | _Unset = UNSET,
        email: str | None | _Unset = UNSET,
        role_id: str | _Unset = UNSET,
        language: str | None | _Unset = UNSET,
        theme: str | None | _Unset = UNSET,
        density: str | None | _Unset = UNSET,
        menu_place: str | None | _Unset = UNSET,
        landing_page: str | None | _Unset = UNSET,
    ) -> UserInfo:
        """Change what's given and leave the rest.

        :param landing_page: what opens after a login: a dashboard's ID, "overview", or None for the first dashboard
        """
        with self._database.write() as session:
            user = self._user(session, user_id)
            if not isinstance(name, _Unset):
                user.name = self._free_name(session, name, user)
            if not isinstance(email, _Unset):
                user.email = self._free_email(session, email, user)
            if not isinstance(role_id, _Unset) and role_id != user.role_id:
                role = session.get(Role, role_id)
                if role is None:
                    raise NotFound("There's no such role")
                if user.role.key == "admin" and self._admins(session) == 1:
                    raise NotAllowed("This is the only Admin: give another user the Admin role first")
                user.role = role
            if not isinstance(language, _Unset):
                user.language = language or None
            if not isinstance(theme, _Unset):
                if theme is not None and theme not in THEMES:
                    raise ServiceError(f"The theme is one of {', '.join(THEMES)}")
                user.theme = theme
            if not isinstance(density, _Unset):
                if density is not None and density not in DENSITIES:
                    raise ServiceError(f"The density is one of {', '.join(DENSITIES)}")
                user.density = density
            if not isinstance(menu_place, _Unset):
                if menu_place is not None and menu_place not in MENU_PLACES:
                    raise ServiceError(f"The menu's place is one of {', '.join(MENU_PLACES)}")
                user.menu_place = menu_place
            if not isinstance(landing_page, _Unset):
                if landing_page not in (None, OVERVIEW) and session.get(Dashboard, landing_page) is None:
                    raise NotFound("There's no such dashboard")
                user.landing_page = landing_page
            session.flush()
            return _user_info(user)

    def set_password(self, user_id: str, password: str, keep_login: str | None = None) -> None:
        """Give a user a new password. Every login of theirs ends, except the one whose token is given."""
        hashed = self._hashed(password)
        with self._database.write() as session:
            user = self._user(session, user_id)
            user.password_hash = hashed
            # Whoever had the old password may have logged in from a browser of their own: none counts as
            # the user's until the new password was typed in it
            session.execute(delete(KnownBrowser).where(KnownBrowser.user_id == user.id))
            # And may have made a key for the API: those go too
            session.execute(delete(ApiKey).where(ApiKey.user_id == user.id))
            self._end_logins(session, user.id, keep_login)

    def change_password(self, user_id: str, current: str, new: str, keep_login: str | None = None) -> str:
        """A user gives themselves a new password, with the one they have. As set_password() otherwise:
        their other logins end, and their API keys and known browsers go.

        Returns a token for the browser it was changed in to keep: the right password was just typed
        there, so that browser is one the user is known in, as after a login.

        Raises WrongLogin when the current password isn't right, and TooManyTries after several of those.
        """
        _check_password(new)
        counted = [f"change:{user_id}"]
        wait = self._tries.start(counted)
        if wait > 0:
            raise TooManyTries(wait)
        with self._database.read() as session:
            hashed = self._user(session, user_id).password_hash
        if len(current) > PASSWORD_MAX or not self._right(hashed, current):
            raise WrongLogin(known_name=True)
        self._tries.right(cleared=counted, forgiven=[])
        self.set_password(user_id, new, keep_login=keep_login)
        browser = secrets.token_urlsafe(32)
        with self._database.write() as session:
            self._remember_browser(session, user_id, browser, utcnow())
        return browser

    # Keys for the API

    def add_api_key(self, user_id: str, name: str) -> tuple[str, ApiKeyInfo]:
        """Make a key for the API that acts as this user. Returns the key, which is shown this once:
        only its hash is stored."""
        name = name.strip()
        if not name:
            raise ServiceError("A key needs a name, to tell it from the others")
        if len(name) > API_KEY_NAME_MAX:
            raise ServiceError(f"A key's name has at most {API_KEY_NAME_MAX} characters")
        key = API_KEY_PREFIX + secrets.token_urlsafe(32)
        with self._database.write() as session:
            user = self._user(session, user_id)
            existing = session.scalars(select(ApiKey).where(ApiKey.user_id == user.id)).all()
            if any(one.name == name for one in existing):
                raise ServiceError(f"You have a key called {name} already")
            if len(existing) >= API_KEYS_PER_USER:
                raise ServiceError(f"A user has at most {API_KEYS_PER_USER} keys: delete one that isn't used")
            made = ApiKey(user=user, name=name, key_hash=_hash(key))
            session.add(made)
            session.flush()
            return key, _api_key_info(made)

    def api_keys(self, user_id: str) -> list[ApiKeyInfo]:
        with self._database.read() as session:
            listed = select(ApiKey).where(ApiKey.user_id == user_id).order_by(ApiKey.created_at, ApiKey.name)
            return [_api_key_info(one) for one in session.scalars(listed)]

    def delete_api_key(self, user_id: str, key_id: str) -> None:
        with self._database.write() as session:
            found = session.get(ApiKey, key_id)
            if found is None or found.user_id != user_id:
                raise NotFound("There's no such key")
            session.delete(found)

    def api_key_user(self, key: str | None) -> UserInfo | None:
        """The user a key for the API acts as, or None when it isn't one."""
        if not key or not key.startswith(API_KEY_PREFIX) or len(key) > 200:
            return None
        now = utcnow()
        with self._database.read() as session:
            found = session.scalars(select(ApiKey).where(ApiKey.key_hash == _hash(key))).one_or_none()
            if found is None:
                return None
            user = _user_info(found.user)
            key_id, used = found.id, found.last_used_at
        if used is None or now - used >= SEEN_EVERY:
            # When it was last used, written at most once a minute and not with every request
            with self._database.write() as session:
                kept = session.get(ApiKey, key_id)
                if kept is not None:
                    kept.last_used_at = now
        return user

    def delete(self, user_id: str) -> None:
        with self._database.write() as session:
            user = self._user(session, user_id)
            if user.role.key == "admin" and self._admins(session) == 1:
                raise NotAllowed("This is the only Admin, and Mycodo needs one")
            session.delete(user)

    # Logins

    def log_in(
        self,
        name: str,
        password: str,
        user_agent: str | None = None,
        address: str | None = None,
        browser: str | None = None,
    ) -> tuple[str, LoginInfo]:
        """Check a name and password. Returns the token for the browser's cookie, and the login.

        Raises WrongLogin, TooManyTries, or TooBusy when more passwords are being checked than Mycodo
        checks at once.

        :param browser: the token the browser kept from an earlier login, if it sent one. The login
            that's returned has the one to keep from now on.

        A browser the user has logged in from with the right password is known: its tries are counted
        for itself alone. Every other try is a stranger's, and wrong passwords are counted two ways,
        either of which refuses more tries for a while:

        - **By place:** the address a try comes from (for IPv6, its network), whatever the names tried.
        - **By name:** all strangers' tries for one name taken together, wherever they come from. So a
          name can't be guessed at faster by coming from many addresses.

        Strangers can so stop each other, and never a browser the user is known in: nobody else can
        keep a user out there, and nobody gets more guesses at a name than its strangers' count.
        """
        name = name.strip().lower()
        place = _place(address)
        by_place = [f"place:{place}"] if place is not None else []
        if len(name) > NAME_MAX:
            # A name longer than a name can be is nobody's: a try from its place, and the name isn't kept
            wait = self._tries.start(by_place)
            if wait > 0:
                raise TooManyTries(wait)
            raise WrongLogin
        if browser is not None and not _BROWSER_TOKEN.fullmatch(browser):
            browser = None
        with self._database.read() as session:
            user = session.scalars(select(User).where(User.name == name)).one_or_none()
            hashed = user.password_hash if user is not None else self._no_user
            known = (
                user is not None
                and browser is not None
                and session.get(KnownBrowser, (user.id, _hash(browser))) is not None
            )
        counted = [f"browser:{_hash(browser or '')[:24]}|{name}"] if known else [*by_place, f"strangers:{name}"]
        # Counted before the password is checked: many tries at the same moment count like many in a row
        wait = self._tries.start(counted)
        if wait > 0:
            raise TooManyTries(wait)
        # A password longer than any that can be set isn't hashed: it can't be right, and hashing costs
        right = len(password) <= PASSWORD_MAX and self._right(hashed, password)
        if user is None or not right:
            raise WrongLogin(known_name=user is not None)
        # The count for the name, or for the browser, starts again; a place isn't held to a right password
        self._tries.right(cleared=[key for key in counted if key not in by_place], forgiven=by_place)
        # Hashed with settings from an older version: brought up to date while the password is at hand
        newer = self._hashed(password, check=False) if self._hasher.check_needs_rehash(hashed) else None
        token = secrets.token_urlsafe(32)
        # The browser is known from now on. By the token it sent when that is this user's already, and
        # by a new one otherwise: a token someone else put into the browser, or has a copy of, isn't
        # made the user's by the user logging in with it.
        browser = browser if known and browser else secrets.token_urlsafe(32)
        now = utcnow()
        with self._database.write() as session:
            user = self._user(session, user.id)
            if newer is not None and user.password_hash == hashed:
                user.password_hash = newer
            self._remember_browser(session, user.id, browser, now)
            session.execute(delete(Login).where(Login.expires_at <= now))
            login = Login(
                user=user,
                token_hash=_hash(token),
                csrf_token=secrets.token_urlsafe(32),
                created_at=now,
                last_seen_at=now,
                expires_at=now + self._lifetime,
                user_agent=(user_agent or "")[:300] or None,
                address=address,
            )
            session.add(login)
            session.flush()
            return token, replace(_login_info(login), browser_token=browser)

    def login(self, token: str | None) -> LoginInfo | None:
        """The login a cookie's token belongs to, or None when there is none or it has run out."""
        if not token:
            return None
        now = utcnow()
        with self._database.read() as session:
            login = session.scalars(select(Login).where(Login.token_hash == _hash(token))).one_or_none()
            if login is None or login.expires_at <= now:
                return None
            info = _login_info(login)
        if now - info.last_seen_at >= SEEN_EVERY:
            with self._database.write() as session:
                found = session.get(Login, info.id)
                if found is not None:
                    # Used again: it lasts its full time from now
                    found.last_seen_at, found.expires_at = now, now + self._lifetime
                    info = replace(info, last_seen_at=now, expires_at=now + self._lifetime, renewed=True)
        return info

    def log_out(self, token: str | None) -> None:
        if token:
            with self._database.write() as session:
                session.execute(delete(Login).where(Login.token_hash == _hash(token)))

    def log_out_everywhere(self, user_id: str, keep_login: str | None = None) -> None:
        """End every login of a user, except the one whose token is given."""
        with self._database.write() as session:
            self._end_logins(session, user_id, keep_login)

    def logins(self, user_id: str) -> list[LoginInfo]:
        now = utcnow()
        with self._database.read() as session:
            current = select(Login).where(Login.user_id == user_id, Login.expires_at > now)
            found = session.scalars(current.order_by(Login.last_seen_at.desc()))
            return [_login_info(login) for login in found]

    # Inside

    def _add(self, session: Session, name: str, hashed: str, role: Role, email: str | None) -> UserInfo:
        user = User(
            name=self._free_name(session, name, None),
            email=self._free_email(session, email, None),
            password_hash=hashed,
            role=role,
        )
        session.add(user)
        session.flush()
        return _user_info(user)

    @staticmethod
    def _remember_browser(session: Session, user_id: str, token: str, now: datetime) -> None:
        """The user logged in from this browser with the right password: it's one of theirs, the newest."""
        known = session.get(KnownBrowser, (user_id, _hash(token)))
        if known is None:
            session.add(KnownBrowser(user_id=user_id, token_hash=_hash(token), last_login_at=now))
        else:
            known.last_login_at = now
        session.flush()
        kept = select(KnownBrowser).where(KnownBrowser.user_id == user_id).order_by(KnownBrowser.last_login_at.desc())
        for forgotten in session.scalars(kept.offset(BROWSERS_KEPT)).all():
            session.delete(forgotten)

    @staticmethod
    def _user(session: Session, user_id: str) -> User:
        user = session.get(User, user_id)
        if user is None:
            raise NotFound("There's no such user")
        return user

    @staticmethod
    def _admins(session: Session) -> int:
        return session.scalar(select(func.count()).select_from(User).join(Role).where(Role.key == "admin")) or 0

    @staticmethod
    def _free_name(session: Session, name: str, user: User | None) -> str:
        name = name.strip().lower()
        if not _NAME.fullmatch(name):
            raise ServiceError("A username is 2 to 64 letters, digits, dots, hyphens or underscores")
        taken = session.scalars(select(User).where(User.name == name)).one_or_none()
        if taken is not None and taken is not user:
            raise ServiceError(f"There is a user called {name} already")
        return name

    @staticmethod
    def _free_email(session: Session, email: str | None, user: User | None) -> str | None:
        email = (email or "").strip().lower() or None
        if email is None:
            return None
        if not _EMAIL.fullmatch(email) or len(email) > 254:
            raise ServiceError("That isn't an email address")
        taken = session.scalars(select(User).where(User.email == email)).one_or_none()
        if taken is not None and taken is not user:
            raise ServiceError("Another user has that email address")
        return email

    @staticmethod
    def _end_logins(session: Session, user_id: str, keep_login: str | None) -> None:
        ended = delete(Login).where(Login.user_id == user_id)
        if keep_login:
            ended = ended.where(Login.token_hash != _hash(keep_login))
        session.execute(ended)

    def _right(self, hashed: str, password: str) -> bool:
        with self._a_few_at_once():
            try:
                return self._hasher.verify(hashed, password)
            except (VerificationError, InvalidHashError):
                return False

    def _hashed(self, password: str, check: bool = True) -> str:
        """A password's hash, to store. Made before the database is written to, not while it's held.

        :param check: False for a password that is a user's already, whatever the rules for a new one are now
        """
        if check:
            _check_password(password)
        with self._a_few_at_once():
            return self._hasher.hash(password)

    @contextlib.contextmanager
    def _a_few_at_once(self) -> Iterator[None]:
        with self._waiting_lock:
            if self._waiting >= HASHES_WAITING:
                # Enough are waiting already: told at once, and not held
                raise TooBusy
            self._waiting += 1
        try:
            got = self._hashing.acquire(timeout=HASH_WAIT)
        finally:
            with self._waiting_lock:
                self._waiting -= 1
        if not got:
            raise TooBusy
        try:
            yield
        finally:
            self._hashing.release()


def _place(address: str | None) -> str | None:
    """Where a try comes from, for counting strangers' tries.

    An IPv4 address is one place. An IPv6 address is its network of 2^64 addresses: that many
    belong to one household, or one machine, which could otherwise come from a new one every try.
    """
    if not address:
        return None
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        # Not an address (a name a proxy passed on, say): taken as it is
        return address[:64]
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network((int(parsed) >> 64 << 64, 64)))
    return str(parsed)


def _check_password(password: str) -> None:
    if len(password) < PASSWORD_MIN:
        raise ServiceError(f"A password has at least {PASSWORD_MIN} characters")
    if len(password) > PASSWORD_MAX:
        raise ServiceError(f"A password has at most {PASSWORD_MAX} characters")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _api_key_info(key: ApiKey) -> ApiKeyInfo:
    return ApiKeyInfo(key.id, key.name, key.created_at, key.last_used_at)


def _role_info(role: Role) -> RoleInfo:
    return RoleInfo(role.id, role.name, role.key, frozenset(row.permission for row in role.permissions))


def _user_info(user: User) -> UserInfo:
    return UserInfo(
        id=user.id,
        name=user.name,
        email=user.email,
        role=_role_info(user.role),
        language=user.language,
        theme=user.theme,
        density=user.density,
        menu_place=user.menu_place,
        landing_page=user.landing_page,
        created_at=user.created_at,
    )


def _login_info(login: Login) -> LoginInfo:
    return LoginInfo(
        id=login.id,
        user=_user_info(login.user),
        csrf_token=login.csrf_token,
        created_at=login.created_at,
        last_seen_at=login.last_seen_at,
        expires_at=login.expires_at,
        user_agent=login.user_agent,
        address=login.address,
    )
