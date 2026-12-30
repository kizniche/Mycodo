"""Giving Mycodo its own place in InfluxDB: a bucket, and a token that reaches only that bucket.

Three ways in, depending on the InfluxDB that's found:

- **New, never set up:** Mycodo sets it up. The token that can do everything is kept in a file
  only root can read, for backups later.
- **Already set up, and a token is given** that may create buckets and tokens: it's used for that.
- **Already set up, no token:** InfluxDB's own recovery command makes one. InfluxDB has to be
  stopped for a moment for it, so this is only done when asked for.

In each case the daemon gets a token that reads and writes Mycodo's bucket and nothing else.
"""

import json
import re
import secrets
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mycodo.admin.system import AdminError, System

ORG = "mycodo"
# Mycodo 8's bucket is called mycodo_db, so the two don't meet in an InfluxDB they share
BUCKET = "mycodo"
SERVICE = "influxdb"
SETTINGS = "/etc/influxdb/config.toml"
DEFAULT_BOLT = "/var/lib/influxdb/influxd.bolt"
TIMEOUT = 20.0

_TOKEN = re.compile(r"^[A-Za-z0-9_\-]{40,}={0,2}$")


@dataclass(frozen=True)
class Access:
    """What the daemon needs to reach its bucket."""

    url: str
    org: str
    bucket: str
    token: str
    # The token that can do everything, when Mycodo set this InfluxDB up itself
    operator_token: str | None = None


def call(method: str, url: str, token: str | None = None, body: Any = None) -> tuple[int, Any]:
    """One request to InfluxDB's API. Returns the status and the answer, read as JSON when it is."""
    request = urllib.request.Request(url, method=method)  # noqa: S310
    if token:
        request.add_header("Authorization", f"Token {token}")
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, data, timeout=TIMEOUT) as response:  # noqa: S310
            status, text = response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        status, text = error.code, error.read().decode("utf-8", "replace")
    except (OSError, ValueError) as error:
        raise AdminError(f"InfluxDB doesn't answer at {_base(url)}: {getattr(error, 'reason', error)}") from None
    try:
        return status, json.loads(text) if text.strip() else None
    except ValueError:
        return status, text


def _base(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def _ask(method: str, url: str, token: str | None, body: Any, doing: str) -> Any:
    status, answer = call(method, url, token, body)
    if status >= 400:
        said = answer.get("message", answer) if isinstance(answer, dict) else answer
        if status in (401, 403):
            raise AdminError(f"InfluxDB refused {doing}: the token isn't allowed to ({said})")
        raise AdminError(f"InfluxDB refused {doing}: {said}")
    return answer


def reachable(url: str) -> bool:
    try:
        status, _ = call("GET", f"{url}/health")
    except AdminError:
        return False
    return status == 200


def wait_until_reachable(url: str, seconds: float = 90.0) -> None:
    until = time.monotonic() + seconds
    while not reachable(url):
        if time.monotonic() > until:
            raise AdminError(f"InfluxDB didn't answer at {url} within {seconds:g} seconds of being started")
        time.sleep(1)


def never_set_up(url: str) -> bool:
    status, answer = call("GET", f"{url}/api/v2/setup")
    if status == 404:
        raise AdminError(f"What answers at {url} isn't InfluxDB 2, which Mycodo 9 needs (InfluxDB 1 answers like this)")
    if status >= 400 or not isinstance(answer, dict):
        raise AdminError(f"InfluxDB at {url} didn't say whether it's set up (it answered {status})")
    return bool(answer.get("allowed"))


def first_setup(url: str) -> Access:
    """Set up an InfluxDB that has no user yet, with Mycodo's org and bucket."""
    answer = _ask(
        "POST",
        f"{url}/api/v2/setup",
        None,
        # The password isn't kept: the operator token does everything the password could
        {"username": "mycodo", "password": secrets.token_urlsafe(24), "org": ORG, "bucket": BUCKET},
        "to be set up",
    )
    operator = str(answer["auth"]["token"])
    token = _bucket_token(url, operator, str(answer["org"]["id"]), str(answer["bucket"]["id"]))
    return Access(url, ORG, BUCKET, token, operator_token=operator)


def access_with(url: str, operator: str, org: str = ORG) -> Access:
    """Mycodo's bucket and its token in an InfluxDB that's set up already, made with a token that may."""
    found = _ask("GET", f"{url}/api/v2/orgs?{urllib.parse.urlencode({'org': org})}", operator, None, "listing its orgs")
    orgs = [one for one in (found or {}).get("orgs", []) if one.get("name") == org]
    if orgs:
        org_id = str(orgs[0]["id"])
    else:
        org_id = str(_ask("POST", f"{url}/api/v2/orgs", operator, {"name": org}, f"making the org {org}")["id"])
    listed = _ask(
        "GET",
        f"{url}/api/v2/buckets?{urllib.parse.urlencode({'orgID': org_id, 'limit': 100})}",
        operator,
        None,
        "listing its buckets",
    )
    buckets = {str(one["name"]): str(one["id"]) for one in (listed or {}).get("buckets", [])}
    # The bucket called mycodo is Mycodo's, also one from an install before this one
    if BUCKET in buckets:
        bucket_id = buckets[BUCKET]
    else:
        made = _ask(
            "POST",
            f"{url}/api/v2/buckets",
            operator,
            {"orgID": org_id, "name": BUCKET, "description": "Mycodo 9 measurements", "retentionRules": []},
            f"making the bucket {BUCKET}",
        )
        bucket_id = str(made["id"])
    return Access(url, org, BUCKET, _bucket_token(url, operator, org_id, bucket_id))


def _bucket_token(url: str, operator: str, org_id: str, bucket_id: str) -> str:
    resource = {"type": "buckets", "id": bucket_id, "orgID": org_id}
    made = _ask(
        "POST",
        f"{url}/api/v2/authorizations",
        operator,
        {
            "orgID": org_id,
            "description": "Mycodo 9: reads and writes its bucket",
            "permissions": [{"action": "read", "resource": resource}, {"action": "write", "resource": resource}],
        },
        "making a token for Mycodo's bucket",
    )
    return str(made["token"])


def delete_token(url: str, operator: str, token_id: str) -> None:
    _ask("DELETE", f"{url}/api/v2/authorizations/{token_id}", operator, None, "deleting the token made for the setup")


def recover(system: System, url: str) -> tuple[str, str]:
    """Make a token that can do everything, with InfluxDB's recovery command. Returns its ID and the token.

    The command works on InfluxDB's files, which InfluxDB keeps locked while it runs: it's
    stopped for the moment this takes and started again, whatever happens in between.
    """
    influxd = system.which("influxd")
    if influxd is None:
        raise AdminError(
            "InfluxDB's recovery needs the influxd program on this system, and it isn't here. "
            "Give a token with --influxdb-token-file instead"
        )
    bolt = _bolt_file(system)
    if not bolt.exists():
        raise AdminError(f"InfluxDB's file {bolt} isn't there. Give a token with --influxdb-token-file instead")
    # As the user InfluxDB runs as, so its files stay its own
    owner = system.owner(bolt)
    system.run(["systemctl", "stop", SERVICE])
    try:
        users = _rows(system.run([influxd, "recovery", "user", "list", "--bolt-path", bolt], user=owner).out)
        orgs = _rows(system.run([influxd, "recovery", "org", "list", "--bolt-path", bolt], user=owner).out)
        if not users or not orgs:
            raise AdminError("InfluxDB has no user or no org to make a token for")
        names = [row[-1] for row in orgs]
        org = ORG if ORG in names else names[0]
        listed = system.run([influxd, "recovery", "auth", "list", "--bolt-path", bolt], user=owner, secret=True)
        before = {row[0] for row in _rows(listed.out)}
        made = system.run(
            [
                influxd,
                "recovery",
                "auth",
                "create-operator",
                "--bolt-path",
                bolt,
                "--org",
                org,
                "--username",
                users[0][-1],
            ],
            user=owner,
            secret=True,
        )
    finally:
        system.run(["systemctl", "start", SERVICE])
        wait_until_reachable(url)
    # The command lists every token. The new one is the one that wasn't there before: taking
    # the last would be someone's own token, on a system whose clock once ran ahead.
    new = [row for row in _rows(made.out) if row[0] not in before]
    tokens = [field for row in new for field in row if _TOKEN.match(field)]
    if len(new) != 1 or len(tokens) != 1:
        raise AdminError("InfluxDB's recovery command didn't give a new token")
    return new[0][0], tokens[0]


def _bolt_file(system: System) -> Path:
    settings = system.path(SETTINGS)
    try:
        with settings.open("rb") as opened:
            return system.path(str(tomllib.load(opened).get("bolt-path", DEFAULT_BOLT)))
    except (OSError, tomllib.TOMLDecodeError):
        return system.path(DEFAULT_BOLT)


def _rows(table: str) -> list[list[str]]:
    """The rows of a table the recovery commands print: tab-separated, after a heading and log lines."""
    rows = []
    for line in table.splitlines():
        fields = [field.strip() for field in line.split("\t") if field.strip()]
        if len(fields) >= 2 and re.fullmatch(r"[0-9a-f]{16}", fields[0]):
            rows.append(fields)
    return rows
