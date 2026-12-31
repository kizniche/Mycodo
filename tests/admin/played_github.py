"""A stand-in for what Mycodo asks of GitHub: which commits passed their tests, what's between two, and a source.

The tests use it in the same process. For a real update from one release to another it's run as a program, with a
source that's the next version: ``python tests/admin/played_github.py --source <folder> --port 8790``. The service
is told of it with MYCODO_GITHUB_STAND_IN.
"""

import argparse
import io
import json
import re
import tarfile
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

REPOSITORY = "kizniche/Mycodo"
MIGRATION = "mycodo/db/migrations/versions/0099_later.py"


@dataclass
class Made:
    """A commit of master."""

    name: str
    date: str
    message: str = "A change"
    passed: bool = True
    # What GitHub says of the run of its tests, for one that didn't pass
    run: dict = field(default_factory=lambda: {"status": "in_progress", "conclusion": None})
    # Their names, or all GitHub says of one
    files: tuple[str | dict, ...] = ("mycodo/__init__.py",)


@dataclass
class PlayedGitHub:
    # The oldest first, as they were made
    commits: list[Made] = field(default_factory=list)
    # The files of the source it gives out, by path, or a folder
    source: dict[str, bytes] | Path = field(default_factory=dict)
    port: int = 0
    asked: list[str] = field(default_factory=list)
    # An answer in place of the right one: a status, or "half" for one that breaks off
    instead: int | str | None = None
    # Which addresses that's for: the ones with this in them
    where: str = ""
    # What's in the workflow's run besides
    run: dict = field(default_factory=dict)
    # The archive's folder and comment, when not the commit's
    top: str | None = None
    comment: str | None = None
    # Entries put into the archive besides its files
    extra: tuple[tarfile.TarInfo, ...] = ()

    def __enter__(self):
        played = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *arguments):
                pass

            def do_GET(self):
                played.asked.append(self.path)
                status, body = played.answer(self.path)
                half = False
                if played.instead is not None and played.where in self.path:
                    half = played.instead == "half"
                    status, body = (status, body) if half else (played.instead, b"{}")
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", f"http://127.0.0.1:{played.port}/elsewhere")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[: len(body) // 2] if half else body)

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def __exit__(self, *error):
        self._server.shutdown()
        self._server.server_close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def answer(self, address: str) -> tuple[int, bytes]:
        url = urlsplit(address)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        names = [made.name for made in self.commits]
        if url.path == f"/repos/{REPOSITORY}/actions/workflows/main.yml/runs":
            only_passed = query.get("status") == "success"
            wanted = [
                one
                for one in reversed(self.commits)
                if (one.passed or not only_passed) and query.get("head_sha", one.name) == one.name
            ]
            runs = [self._run(one) for one in wanted[: int(query.get("per_page", 30))]]
            return 200, json.dumps({"workflow_runs": runs}).encode()
        between = re.fullmatch(rf"/repos/{REPOSITORY}/compare/(\w+)\.\.\.(\w+)", url.path)
        if between:
            if not set(between.groups()) <= set(names):
                return 404, b'{"message": "Not Found"}'
            start, end = (names.index(one) for one in between.groups())
            new = self.commits[start + 1 : end + 1]
            page, size = int(query.get("page", 1)), int(query.get("per_page", 250))
            answer = {
                "status": "ahead" if end > start else "behind" if end < start else "identical",
                "total_commits": len(new),
                "commits": [
                    {"sha": one.name, "commit": {"message": one.message}}
                    for one in new[(page - 1) * size : page * size]
                ],
            }
            if page == 1:
                files = [file for one in new for file in one.files][:300]
                answer["files"] = [file if isinstance(file, dict) else {"filename": file} for file in files]
            return 200, json.dumps(answer).encode()
        packed = re.fullmatch(rf"/{REPOSITORY}/tar\.gz/(\w+)", url.path)
        if packed and packed.group(1) in names:
            return 200, self.archive(packed.group(1))
        return 404, b"{}"

    def _run(self, one: Made) -> dict:
        return {
            "head_sha": one.name,
            "head_branch": "master",
            "event": "push",
            **({"status": "completed", "conclusion": "success"} if one.passed else one.run),
            "head_repository": {"full_name": REPOSITORY},
            "head_commit": {"timestamp": one.date, "message": one.message},
        } | self.run

    def archive(self, name: str) -> bytes:
        top = self.top or f"Mycodo-{name}"
        packed = io.BytesIO()
        comment = {"comment": name if self.comment is None else self.comment}
        with tarfile.open(fileobj=packed, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers=comment) as archive:
            files = self.source
            if isinstance(files, Path):
                files = {
                    file.relative_to(files).as_posix(): file.read_bytes()
                    for file in sorted(files.rglob("*"))
                    if file.is_file() and not {".git", ".venv", "node_modules"} & set(file.relative_to(files).parts)
                }
            for path, content in files.items():
                entry = tarfile.TarInfo(f"{top}/{path}")
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content))
            for entry in self.extra:
                archive.addfile(entry)
        return packed.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="the folder it gives out as the next version")
    parser.add_argument("--runs", required=True, help="the commit that runs now")
    parser.add_argument("--next", required=True, help="the commit it says is newer")
    parser.add_argument("--port", type=int, default=8790)
    given = parser.parse_args()
    commits = [
        Made(given.runs, "2020-01-01T00:00:00Z"),
        Made(given.next, "2099-01-01T00:00:00Z", "Merge pull request #1 from someone/branch\n\nThe next version"),
    ]
    with PlayedGitHub(commits, given.source, given.port) as played:
        print(played.url, flush=True)
        threading.Event().wait()


if __name__ == "__main__":
    main()
