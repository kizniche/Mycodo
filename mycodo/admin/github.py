"""What an update asks GitHub: the newest version of Mycodo that passed its tests, what's new in it, and its source.

Until Mycodo 9 is released, a version is a commit of master for which GitHub ran all of Mycodo's tests, and they
passed. Nothing here needs an account: GitHub answers 60 such questions an hour.

What GitHub answers is trusted as far as its certificate goes. The commit's name is checked against the one that was
asked for wherever it comes back.
"""

import contextlib
import io
import json
import re
import tarfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from mycodo import __version__
from mycodo.admin.system import AdminError

REPOSITORY = "kizniche/Mycodo"
API = "https://api.github.com"
ARCHIVES = "https://codeload.github.com"
BRANCH = "master"
# The workflow whose run says whether a commit passed
TESTS = "main.yml"
TIMEOUT = 30.0
# Bytes an answer and a source may have: many times what they do
ANSWER_MOST, SOURCE_MOST = 32 * 1024 * 1024, 100 * 1024 * 1024
# Files GitHub lists for a comparison. With this many there may be more.
FILES_MOST = 300
# Pages of 100 commits that are read for what's new: with more, the newest ones
PAGES_MOST = 5
# The newest runs of the tests that are looked at for one that passed, and for what's newer than that
RUNS = 20
COMMIT = re.compile(r"[0-9a-f]{40}")
# A file that changes the settings database
_MIGRATION = re.compile(r"mycodo/db/migrations/versions/[^/]+\.py")
_OPTIONS_VERSION = re.compile(r"^[-+].*\boptions_version\b", re.MULTILINE)
_MERGED = re.compile(r"Merge pull request #(\d+) from \S+\s*\n\s*(.+)")
_SQUASHED = re.compile(r"(.+) \(#(\d+)\)")


class GitHubError(AdminError):
    """GitHub couldn't be asked, or answered with something else."""


@dataclass(frozen=True)
class Commit:
    name: str
    # When it was made, as GitHub writes it
    date: str


@dataclass(frozen=True)
class Beyond:
    """A commit of master that comes after the newest one that passed its tests: that one doesn't have it."""

    name: str
    # The pull request it merged, if it's one, and what it's called
    number: int | None
    title: str
    # "running", "failed", or "stopped": its tests ended without an answer
    why: str


@dataclass(frozen=True)
class Difference:
    # "ahead" (there's something new), "identical", "behind", "diverged", or "unknown" when GitHub doesn't know
    # the commit that runs
    status: str
    # The pull requests that are new, the newest first: their number and title
    titles: tuple[tuple[int, str], ...] = ()
    commits: int = 0
    # There are so many that older ones aren't among the titles
    cut: bool = False
    # Whether the settings are changed for it: "yes", "no" or "maybe"
    settings: str = "maybe"


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """An answer from somewhere else than where it was asked for isn't one."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class GitHub:
    """:param stand_in: another address to ask in place of GitHub's, for Mycodo's own tests"""

    def __init__(self, stand_in: str | None = None) -> None:
        self._api, self._archives = (stand_in, stand_in) if stand_in else (API, ARCHIVES)
        self._opener = urllib.request.build_opener(_NoRedirects)

    def newest(self) -> tuple[Commit | None, tuple[Beyond, ...]]:
        """The newest commit of master that passed its tests, or None when there's none. And those that are newer and
        didn't, or haven't yet, the newest first."""
        beyond: list[Beyond] = []
        for run in self._runs(f"&per_page={RUNS}"):
            commit = _master(run)
            if commit is not None and run.get("conclusion") == "success":
                return commit, tuple(beyond)
            if commit is not None:
                beyond.append(_beyond(commit, run))
        # None among the newest: the last one that did is further back, or one of these passed since they were asked for
        newest = self._passed("")
        names = [one.name for one in beyond]
        if newest is not None and newest.name in names:
            beyond = beyond[: names.index(newest.name)]
        return newest, tuple(beyond)

    def passed(self, name: str) -> Commit | None:
        """A commit, when it's one of master's that passed its tests."""
        if not COMMIT.fullmatch(name):
            return None
        found = self._passed(f"&head_sha={name}")
        return found if found is not None and found.name == name else None

    def _passed(self, which: str) -> Commit | None:
        for run in self._runs(f"&status=success&per_page=1{which}"):
            commit = _master(run)
            if commit is not None and run.get("conclusion") == "success":
                return commit
        return None

    def _runs(self, which: str) -> list[dict[str, Any]]:
        """Runs of the tests for commits of master, the newest first."""
        address = f"/repos/{REPOSITORY}/actions/workflows/{TESTS}/runs?branch={BRANCH}&event=push{which}"
        return self._list(self._ask(address), "workflow_runs")

    def difference(self, runs: str | None, to: str) -> Difference:
        """What's new in a commit against the one that runs."""
        if runs is None or not COMMIT.fullmatch(runs):
            return Difference("unknown")
        if runs == to:
            return Difference("identical", settings="no")
        address = f"/repos/{REPOSITORY}/compare/{runs}...{to}?per_page=100&page="
        try:
            answer = self._ask(f"{address}1")
        except _NotThere:
            # Made by somebody on their own computer
            return Difference("unknown")
        commits = self._list(answer, "commits")
        status, total = str(answer.get("status")), int(answer.get("total_commits") or 0)
        settings = _settings_changed(self._list(answer, "files"))
        # GitHub gives the oldest first
        last = -(-total // 100)
        cut = last > PAGES_MOST
        if cut:
            commits = []
        for page in range(last - PAGES_MOST + 1 if cut else 2, last + 1):
            commits += self._list(self._ask(f"{address}{page}"), "commits")
        return Difference(status, _titles(commits), total, cut, settings)

    def download(self, commit: Commit, to: Path) -> None:
        """Fetch a commit's source into a folder that isn't there yet."""
        packed = self._read(f"{self._archives}/{REPOSITORY}/tar.gz/{commit.name}", SOURCE_MOST)
        try:
            with tarfile.open(fileobj=io.BytesIO(packed), mode="r:gz") as archive:
                unpack(archive, commit.name, to)
        except (tarfile.TarError, EOFError, OSError, ValueError) as error:
            raise GitHubError(f"The source that GitHub sent can't be unpacked: {error}") from None

    def _ask(self, what: str) -> dict[str, Any]:
        try:
            answer = json.loads(self._read(self._api + what, ANSWER_MOST))
        except ValueError:
            answer = None
        if not isinstance(answer, dict):
            raise GitHubError("GitHub answered with something that can't be read")
        return answer

    @staticmethod
    def _list(answer: dict[str, Any], name: str) -> list[dict[str, Any]]:
        found = answer.get(name)
        return [one for one in found if isinstance(one, dict)] if isinstance(found, list) else []

    def _read(self, address: str, most: int) -> bytes:
        asked = urllib.request.Request(  # noqa: S310
            address, headers={"User-Agent": f"Mycodo/{__version__}", "Accept": "application/vnd.github+json"}
        )
        try:
            with self._opener.open(asked, timeout=TIMEOUT) as answer:
                got: bytes = answer.read(most + 1)
                # Without its length read() doesn't say that a connection ended too early
                length = answer.headers.get("Content-Length")
        except urllib.error.HTTPError as error:
            with contextlib.suppress(OSError):
                error.close()
            if error.code == 404:
                raise _NotThere("GitHub doesn't have what was asked for") from None
            if error.code in (403, 429):
                raise GitHubError(
                    "GitHub was asked too often from this network in the last hour. Look again later"
                ) from None
            raise GitHubError(f"GitHub answered with an error ({error.code}). Look again later") from None
        except (OSError, ValueError) as error:
            reason = getattr(error, "reason", None) or error
            raise GitHubError(f"GitHub can't be reached: {reason}") from None
        except Exception as error:
            # http.client's own: a connection that ended in the middle
            raise GitHubError(f"GitHub's answer broke off: {error or type(error).__name__}") from None
        if len(got) > most or length is not None and length.isdigit() and int(length) != len(got):
            raise GitHubError("GitHub's answer broke off, or is far larger than it should be")
        return got


class _NotThere(GitHubError):
    pass


def _master(run: dict[str, Any]) -> Commit | None:
    """The commit of master that a run of the tests was for. None for a run of anything else."""
    try:
        if (
            run["head_branch"] == BRANCH
            and run["event"] == "push"
            # Not one of somebody's copy of the repository
            and run["head_repository"]["full_name"] == REPOSITORY
            and COMMIT.fullmatch(run["head_sha"])
        ):
            date = str(run["head_commit"]["timestamp"])
            datetime.fromisoformat(date)
            return Commit(run["head_sha"], date)
    except (KeyError, TypeError, ValueError):
        pass
    return None


def _beyond(commit: Commit, run: dict[str, Any]) -> Beyond:
    message = str(run["head_commit"].get("message") or "")
    merged = _titles([{"commit": {"message": message}}])
    number, title = merged[0] if merged else (None, message.partition("\n")[0].strip()[:200])
    if run.get("status") != "completed":
        why = "running"
    else:
        why = "failed" if run.get("conclusion") in ("failure", "timed_out", "startup_failure") else "stopped"
    return Beyond(commit.name, number, title, why)


def _settings_changed(files: list[dict[str, Any]]) -> str:
    """Whether the settings are changed for a version, by the files that differ in it: "yes", "no" or "maybe"."""
    if any(_MIGRATION.fullmatch(str(file.get("filename"))) for file in files):
        return "yes"
    if len(files) >= FILES_MOST:
        # There are more than GitHub lists
        return "maybe"
    for file in files:
        if not str(file.get("filename")).startswith("mycodo/builtin/") or file.get("status") == "added":
            continue
        # A module whose options are kept in another way than before: those of its devices are changed, if there are
        # any. A large change comes without its lines.
        if file.get("changes") and _OPTIONS_VERSION.search(str(file.get("patch") or "+options_version")):
            return "maybe"
    return "no"


def _titles(commits: list[dict[str, Any]]) -> tuple[tuple[int, str], ...]:
    """The pull requests among commits, which are the oldest first."""
    found: dict[int, str] = {}
    for one in commits:
        message = str((one.get("commit") or {}).get("message") or "")
        merged = _MERGED.match(message)
        squashed = _SQUASHED.fullmatch(message.partition("\n")[0])
        if merged:
            found[int(merged.group(1))] = merged.group(2).strip()[:200]
        elif squashed:
            found[int(squashed.group(2))] = squashed.group(1).strip()[:200]
    return tuple(reversed(found.items()))


def unpack(archive: tarfile.TarFile, name: str, to: Path) -> None:
    """Unpack a commit's source: its files and folders, and nothing that would be anywhere else.

    Every one is in a folder named after the commit, and the archive says in its comment which commit it is.
    """
    top = f"{REPOSITORY.rpartition('/')[2]}-{name}"
    if archive.pax_headers.get("comment") not in (None, name):
        raise ValueError("it's of another commit")
    left = SOURCE_MOST
    to.mkdir(parents=True)
    for member in archive:
        path = PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] != top:
            raise ValueError(f"{member.name} isn't in its folder")
        target = to.joinpath(*path.parts[1:])
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        opened = archive.extractfile(member) if member.isreg() else None
        if opened is None:
            raise ValueError(f"{member.name} is neither a file nor a folder")
        left -= member.size
        if left < 0:
            raise ValueError("it's far larger than it should be")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as written:
            written.write(opened.read())
        target.chmod(0o755 if member.mode & 0o100 else 0o644)
