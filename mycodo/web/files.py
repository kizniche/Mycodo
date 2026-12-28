"""The files the pages load: the stylesheet, the scripts and the icon."""

import hashlib
import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs

from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

# At the address with its mark a file never changes, so a browser needn't ask for it again
KEPT = "public, max-age=31536000, immutable"


@lru_cache(maxsize=64)
def _mark(path: str, changed: int, size: int) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


class OwnFiles(StaticFiles):
    """Mycodo's own files, each at an address that says what's in it.

    A browser that kept a file goes on using it for as long as the address is the same. With the
    version in it, two installs of one version had one address, and the pages of the second were shown
    with the stylesheet of the first.
    """

    def __init__(self, directory: Path, at: str) -> None:
        super().__init__(directory=directory)
        self._at = at

    def address(self, name: str) -> str:
        return f"{self._at}/{name}?v={self._mark_of(name)}"

    def _mark_of(self, name: str) -> str | None:
        path, found = self.lookup_path(name)
        return _mark(path, found.st_mtime_ns, found.st_size) if found else None

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        asked = parse_qs(scope.get("query_string", b"").decode("latin-1")).get("v", [""])[0]
        same = asked != "" and asked == self._mark_of(os.path.normpath(path))
        # Any other address (one from a page made before an update, say) is asked about every time
        response.headers["Cache-Control"] = KEPT if same else "no-cache"
        return response
