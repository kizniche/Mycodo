"""Libraries that are made for a test, as an index has them, so that uv installs without a network."""

import contextlib
import functools
import http.server
import io
import tarfile
import threading
import zipfile

BACKEND = '''
"""What builds this library when it's installed: anyone's code, run by uv."""
import os, subprocess, zipfile

TRIES = {tries!r}


def _tried(line):
    try:
        exec(line)
        return "done"
    except Exception as error:
        return type(error).__name__


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    found = {{line: _tried(line) for line in TRIES}}
    text = f"UID = {{os.getresuid()!r}}\\nTRIED = {{found!r}}\\n"
    files = {{
        "{module}.py": text,
        "{about}/METADATA": "Metadata-Version: 2.1\\nName: {name}\\nVersion: {version}\\n",
        "{about}/WHEEL": "Wheel-Version: 1.0\\nGenerator: a test\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n",
    }}
    files["{about}/RECORD"] = "".join(f"{{one}},,\\n" for one in (*files, "{about}/RECORD"))
    with zipfile.ZipFile(os.path.join(wheel_directory, "{module}-{version}-py3-none-any.whl"), "w") as packed:
        for path, written in files.items():
            packed.writestr(path, written)
    return "{module}-{version}-py3-none-any.whl"
'''


def wheel(folder, name, version, *needs, text="", also=None):
    """A library that's ready to install, with one module in it.

    :param also: more files it brings, by their names
    """
    module = name.replace("-", "_")
    about = f"{module}-{version}.dist-info"
    files = {
        f"{module}.py": text or f"VERSION = {version!r}\n",
        **(also or {}),
        f"{about}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        + "".join(f"Requires-Dist: {one}\n" for one in needs),
        f"{about}/WHEEL": "Wheel-Version: 1.0\nGenerator: a test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    files[f"{about}/RECORD"] = "".join(f"{one},,\n" for one in (*files, f"{about}/RECORD"))
    folder.mkdir(exist_ok=True)
    with zipfile.ZipFile(folder / f"{module}-{version}-py3-none-any.whl", "w") as packed:
        for path, written in files.items():
            packed.writestr(path, written)


def source(folder, name, version, tries=()):
    """A library that's built when it's installed, by code of its own that needs nothing else. Its module says
    which user built it (``UID``), and what came of each line it tried then (``TRIED``)."""
    module = name.replace("-", "_")
    inside = f"{module}-{version}"
    files = {
        "pyproject.toml": '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n\n'
        f'[project]\nname = "{name}"\nversion = "{version}"\n',
        "PKG-INFO": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        "backend.py": BACKEND.format(
            tries=list(tries), module=module, name=name, version=version, about=f"{inside}.dist-info"
        ),
    }
    folder.mkdir(exist_ok=True)
    with tarfile.open(folder / f"{inside}.tar.gz", "w:gz") as packed:
        for path, written in files.items():
            entry = tarfile.TarInfo(f"{inside}/{path}")
            entry.size = len(written.encode())
            packed.addfile(entry, io.BytesIO(written.encode()))


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *given):
        pass


@contextlib.contextmanager
def served(folder):
    """A folder of libraries at an address on this computer, for a service that can't see the folder. Gives
    the address."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()
