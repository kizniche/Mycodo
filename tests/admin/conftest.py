"""A stand-in system and a stand-in InfluxDB for the admin tool's tests."""

import itertools
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from mycodo.admin import install, status, switch
from mycodo.admin.system import Result, System

DAEMON_UNIT, WEB = "mycodo-daemon.service", "mycodo-web.service"
linux = pytest.mark.skipif(sys.platform == "win32", reason="An installation is made of links and Unix sockets")

COMMIT = "616174814" + "0" * 31
DAEMON = {
    "version": "9.0.0.dev0",
    "started_at": "2026-12-19T16:00:00+00:00",
    "devices": {"running": 2},
    "measurements": {"waiting": 0, "store_reachable": True},
}
OPERATOR_PERMISSIONS = "[read:authorizations write:authorizations read:buckets write:buckets read:orgs write:orgs]"


class FakeSystem(System):
    """A System that works in a folder and records the commands it's asked to run."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.commands: list[list[str]] = []
        self.environments: list[dict[str, str]] = []
        self.owned: dict[str, tuple[str, str, int]] = {}
        self.root_user = True
        self.users = {"root": {"root"}}
        self.groups = {"gpio", "i2c", "spi", "dialout", "video", "www-data"}
        self.programs = {"systemctl", "influxd", "nginx", "openssl", "dpkg-query"}
        # The services that run. nginx is installed as Debian installs it: running, with its two folders of sites.
        self.running = {"nginx"}
        for folder in ("sites-available", "sites-enabled"):
            (root / "etc/nginx" / folder).mkdir(parents=True)
        self.host = "growbox"
        self.boot_id = "this-boot"
        self.taken_ports: set[int] = set()
        # Who holds a taken port, when it's known
        self.port_holders: dict[int, str] = {}
        # Whether it's Mycodo that answers on its https port, once its web server runs
        self.served = True
        self.became: str | None = None
        # What whoever runs the command types when asked. None: nobody is there (not a terminal).
        self.typed: list[str] | None = None
        self.asked: list[str] = []
        # The users, groups and ranges that have user IDs the modules' processes would run as
        self.taken_ids: list[str] = []
        # What a command answers, by the words it starts with
        self.answers: dict[str, Result] = {}
        # Called with the words and the environment of each command, for the ones that have to do something
        self.effects = []

    @property
    def active(self) -> bool:
        """Whether the daemon runs."""
        return DAEMON_UNIT in self.running

    @active.setter
    def active(self, runs: bool) -> None:
        (self.running.add if runs else self.running.discard)(DAEMON_UNIT)

    @property
    def runs(self) -> bool:
        """Whether Mycodo runs: its daemon and its web server."""
        return {DAEMON_UNIT, WEB} <= self.running

    def is_root(self) -> bool:
        return self.root_user

    def ask(self, question):
        if self.typed is None:
            return None
        self.asked.append(question)
        return self.typed.pop(0) if self.typed else None

    def hostname(self):
        return self.host

    def port_free(self, port):
        return port not in self.taken_ports

    def port_holder(self, port):
        return self.port_holders.get(port, "another program") if port in self.taken_ports else None

    def web_answers(self, port, timeout=5.0):
        return self.served and {WEB, "nginx"} <= self.running

    def become(self, user):
        self.became = user

    def which(self, program):
        return f"/usr/bin/{program}" if program in self.programs else None

    def run(self, command, *, user=None, env=None, check=True, secret=False):
        from mycodo.admin.system import AdminError

        words = [str(word) for word in command]
        self.commands.append(([f"as:{user}"] if user else []) + words)
        self.environments.append(dict(env or {}))
        for effect in self.effects:
            effect(words, dict(env or {}))
        line = " ".join(words)
        result = Result(0, "", "")
        for start, answer in self.answers.items():
            if line.startswith(start):
                result = answer
        units = {word for word in words[2:] if not word.startswith("-")} if words[0] == "systemctl" else set()
        if (words[:2] == ["systemctl", "start"] or words[:3] == ["systemctl", "enable", "--now"]) and result.ok:
            # The web server needs its socket, so systemd starts that with it, and the daemon wants the
            # one of the users' modules
            self.running |= units | ({"mycodo-web.socket"} if WEB in units else set())
            if DAEMON_UNIT in units and (self.path("/etc/systemd/system") / "mycodo-modules.socket").exists():
                self.running.add("mycodo-modules.socket")
        if words[:2] == ["systemctl", "stop"] or words[:3] == ["systemctl", "disable", "--now"]:
            self.running -= units
        if words[:2] == ["systemctl", "is-active"]:
            runs = units <= self.running
            result = Result(0 if runs else 3, "active" if runs else "inactive", "")
        if words[:2] == ["openssl", "req"] and result.ok:
            Path(words[words.index("-keyout") + 1]).write_text("a key", encoding="utf-8")
            Path(words[words.index("-out") + 1]).write_text("a certificate", encoding="utf-8")
        if words[0] == "useradd":
            self.users[words[-1]] = {words[-1]}
        if words[:2] == ["gpasswd", "--delete"]:
            self.users[words[2]].discard(words[3])
        if words[0] == "usermod":
            self.users[words[-1]] |= set(words[words.index("--groups") + 1].split(","))
        if check and not result.ok:
            shown = " ".join(words[:4]) + (f" (as {user})" if user else "")
            raise AdminError(f"{shown} failed" + ("" if secret else f":\n{result.err}"))
        return result

    def ran(self, start: str) -> list[str]:
        """The commands that were run and start with these words."""
        return [" ".join(words) for words in self.commands if " ".join(words).startswith(start)]

    def ids_taken(self, first, count):
        self.looked_for_ids = (first, count)
        return list(self.taken_ids)

    def user_exists(self, name):
        return name in self.users

    def group_exists(self, name):
        return name in self.groups

    def groups_of(self, user):
        return set(self.users[user])

    def owner(self, path):
        return "influxdb"

    def own(self, path, user, group, mode):
        # One that's still being written is given to its owner before it has its name
        name = path.name.removeprefix(".").removesuffix(".new") if path.name.endswith(".new") else path.name
        self.owned[str(path.with_name(name).relative_to(self.root).as_posix())] = (user, group, mode)
        path.chmod(mode | 0o600)

    def free_space(self, path):
        return 5 * 2**30

    def sync(self):
        # The order matters, not the disk of the computer the tests run on
        self.commands.append(["sync"])
        self.environments.append({})

    def boot(self):
        return self.boot_id


@pytest.fixture
def system(tmp_path):
    return FakeSystem(tmp_path / "system")


@pytest.fixture
def source(tmp_path):
    """A folder that looks like a checkout of Mycodo."""
    folder = tmp_path / "checkout"
    (folder / "mycodo").mkdir(parents=True)
    for name in ("pyproject.toml", "uv.lock", "mycodo/__init__.py"):
        (folder / name).write_text("", encoding="utf-8")
    return folder


@pytest.fixture
def ready(system, source, tmp_path, monkeypatch):
    """A system an install works on: uv builds a release, Python is new enough, and Mycodo answers once it runs."""
    uv = tmp_path / "uv"
    uv.write_text("", encoding="utf-8")

    def build(words, env):
        # An update builds with the uv that's in the release
        if words[1:2] == ["sync"] and (words[0] == str(uv) or words[0].startswith(str(system.path("/opt/mycodo")))):
            venv = Path(env["UV_PROJECT_ENVIRONMENT"])
            (venv / "bin").mkdir(parents=True)
            (venv / "bin/mycodo-daemon").write_text("", encoding="utf-8")
            (venv / "bin/mycodo-web").write_text("", encoding="utf-8")
            (venv / "bin/mycodo-modules").write_text("", encoding="utf-8")
            # uv leaves a lock file anyone can write
            (venv / ".lock").write_text("", encoding="utf-8")
            (venv / ".lock").chmod(0o666)

    system.effects.append(build)
    system.answers["/usr/bin/python3 -c"] = Result(0, "True\n", "")
    system.answers["git -C"] = Result(0, f"{COMMIT} 2026-12-29T20:14:12Z\n", "")
    monkeypatch.setattr(switch, "daemon_status", lambda socket: DAEMON if system.active else None)
    monkeypatch.setattr(status, "daemon_status", lambda socket: DAEMON if system.active else None)
    monkeypatch.setattr(switch, "web_ready", lambda socket: "mycodo-web.service" in system.running)
    monkeypatch.setattr(status, "web_ready", lambda socket: "mycodo-web.service" in system.running)
    monkeypatch.delenv("SUDO_USER", raising=False)
    # Several releases are made in the same second here: each has a name of its own, as with minutes between them
    numbers = itertools.count(1)

    def name(system, commit):
        return f"dev-20261229-{next(numbers):06}" + ("" if commit is None else f"-{commit[:9]}")

    monkeypatch.setattr(install, "_release_name", name)
    return install.Options(source=source, uv=str(uv))


class FakeInfluxDB:
    """Enough of InfluxDB 2's API to be set up, and to hand out buckets and tokens."""

    def __init__(self) -> None:
        self.orgs: dict[str, str] = {}
        self.buckets: dict[str, dict[str, str]] = {}
        # token -> what it is
        self.tokens: dict[str, dict] = {}
        self.requests: list[str] = []
        self.up = True
        # An InfluxDB 1 has no setup to ask about
        self.version_1 = False
        self.refuse_deleting = False
        self._ids = 0
        handler = self._handler()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def new_id(self) -> str:
        self._ids += 1
        return f"{self._ids:016x}"

    def add_operator(self, description="someone's Token") -> tuple[str, str]:
        """A token that can do everything, as its ID and the token."""
        token_id, token = self.new_id(), f"operator{self._ids:02d}" + "A" * 76 + "=="
        self.tokens[token] = {"id": token_id, "description": description, "operator": True}
        return token_id, token

    def set_up_by_someone_else(self, bucket="mycodo_db") -> str:
        """As Mycodo 8 leaves it: the org mycodo and the bucket mycodo_db. Returns the operator token."""
        self.orgs["mycodo"] = self.new_id()
        self.buckets[bucket] = {"id": self.new_id(), "orgID": self.orgs["mycodo"]}
        return self.add_operator()[1]

    def _handler(self):
        database = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *arguments):
                pass

            def answer(self, status, body=None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_one(self, method):
                url = urlsplit(self.path)
                query = {key: values[0] for key, values in parse_qs(url.query).items()}
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                database.requests.append(f"{method} {url.path}")
                if not database.up:
                    return self.answer(503, {"message": "starting"})
                if url.path == "/health":
                    return self.answer(200, {"status": "pass"})
                if url.path == "/api/v2/setup":
                    if database.version_1:
                        return self.answer(404, "404 page not found")
                    if method == "GET":
                        return self.answer(200, {"allowed": not database.orgs})
                    if database.orgs:
                        return self.answer(422, {"message": "onboarding has already been completed"})
                    org_id, bucket_id = database.new_id(), database.new_id()
                    database.orgs[body["org"]] = org_id
                    database.buckets[body["bucket"]] = {"id": bucket_id, "orgID": org_id}
                    _, token = database.add_operator(f"{body['username']}'s Token")
                    return self.answer(
                        201,
                        {
                            "auth": {"token": token},
                            "org": {"id": org_id, "name": body["org"]},
                            "bucket": {"id": bucket_id, "name": body["bucket"]},
                        },
                    )
                token = (self.headers.get("Authorization") or "").removeprefix("Token ")
                if not database.tokens.get(token, {}).get("operator"):
                    return self.answer(401 if token not in database.tokens else 403, {"message": "unauthorized"})
                if url.path == "/api/v2/orgs" and method == "GET":
                    found = [{"id": i, "name": n} for n, i in database.orgs.items() if n == query.get("org", n)]
                    return self.answer(200, {"orgs": found})
                if url.path == "/api/v2/orgs" and method == "POST":
                    database.orgs[body["name"]] = database.new_id()
                    return self.answer(201, {"id": database.orgs[body["name"]], "name": body["name"]})
                if url.path == "/api/v2/buckets" and method == "GET":
                    found = [
                        {"id": bucket["id"], "name": name}
                        for name, bucket in database.buckets.items()
                        if bucket["orgID"] == query["orgID"]
                    ]
                    return self.answer(200, {"buckets": found})
                if url.path == "/api/v2/buckets" and method == "POST":
                    database.buckets[body["name"]] = {"id": database.new_id(), "orgID": body["orgID"]}
                    return self.answer(201, {"id": database.buckets[body["name"]]["id"], "name": body["name"]})
                if url.path == "/api/v2/authorizations" and method == "POST":
                    made = "bucket" + database.new_id() + "B" * 60 + "=="
                    database.tokens[made] = {
                        "id": database.new_id(),
                        "description": body["description"],
                        "permissions": body["permissions"],
                    }
                    return self.answer(201, {"id": database.tokens[made]["id"], "token": made})
                if url.path.startswith("/api/v2/authorizations/") and method == "DELETE":
                    if database.refuse_deleting:
                        return self.answer(500, {"message": "internal error"})
                    wanted = url.path.rsplit("/", 1)[1]
                    for known, about in list(database.tokens.items()):
                        if about["id"] == wanted:
                            del database.tokens[known]
                            return self.answer(204)
                    return self.answer(404, {"message": "authorization not found"})
                return self.answer(404, {"message": "not found"})

            def do_GET(self):
                self.handle_one("GET")

            def do_POST(self):
                self.handle_one("POST")

            def do_DELETE(self):
                self.handle_one("DELETE")

        return Handler

    def recovery_table(self, newest_first=False) -> str:
        """What ``influxd recovery auth list`` and ``create-operator`` print: every operator token.

        The newest is last, unless the system's clock once ran ahead: InfluxDB's IDs follow the clock.
        """
        lines = [
            'ts=2026-12-19T16:08:34.6Z lvl=info msg="Resources opened" log_id=17 system=bolt-kvstore path=/x.bolt',
            "ID\t\t\tUser Name\tUser ID\t\t\tDescription\t\t\tToken\t\t\t\t\tPermissions",
        ]
        for token, about in self.tokens.items():
            if about.get("operator"):
                lines.append(
                    f"{about['id']}\tsomeone\t\t00000000000000aa\t{about['description']}\t{token}\t{OPERATOR_PERMISSIONS}"
                )
        if newest_first:
            lines[2:] = reversed(lines[2:])
        return "\n".join(lines) + "\n"


@pytest.fixture
def influx():
    database = FakeInfluxDB()
    yield database
    database.close()
