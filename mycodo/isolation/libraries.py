"""The libraries users' modules need: environments of their own, apart from Mycodo's.

An environment is a Python virtual environment that uv builds from a list of exact versions. A copy of the
service builds it, with a user ID that nothing else ever has: what a library does while it's installed (a
``setup.py`` is anyone's code) has nothing else in reach, and no module can change a library that another
one loads. Once built it's sealed, readable by all and written by none, and never changed again: a change
is another environment beside it.

Nothing but Python's own library is used here. It runs in copies, and the daemon uses its checks.
"""

import contextlib
import os
import re
import site
import socket
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

from mycodo.isolation import wire

# What Debian installs for its own Python (apt install python3-...): one version for the whole system, and
# last on a module's path
SYSTEM_PACKAGES = Path("/usr/lib/python3/dist-packages")
# Characters of what uv said that are kept, from the end
SAID_MOST = 6000
# Of more than that, so much of the beginning is kept, and the rest is the end
SAID_FIRST, SAID_LEFT_OUT = 1500, b"\n[...]\n"
# Characters of one requirement, and how many there can be
REQUIREMENT_MOST, REQUIREMENTS_MOST = 200, 500

_ENVIRONMENT = re.compile(r"[a-z0-9][a-z0-9-]{0,47}")
_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_VERSION = r"[A-Za-z0-9][A-Za-z0-9.!+_*-]*"
_CLAUSE = rf"(?:~=|===|==|!=|<=|>=|<|>)\s*{_VERSION}"
_REQUIREMENT = re.compile(
    rf"\s*(?P<name>{_NAME})\s*(?:\[(?P<extras>[A-Za-z0-9._,\s-]*)\])?\s*(?P<versions>{_CLAUSE}(?:\s*,\s*{_CLAUSE})*)?\s*"
)
_PIN = re.compile(rf"(?P<name>{_NAME})==(?P<version>[A-Za-z0-9][A-Za-z0-9.!+_-]*)")
_SEPARATORS = re.compile(r"[-_.]+")


class LibraryError(ValueError):
    """What was given isn't a library, a version or an environment."""


def environment_name(name: Any) -> str:
    """An environment's name, checked: it becomes a folder's."""
    if not isinstance(name, str) or not _ENVIRONMENT.fullmatch(name):
        raise LibraryError("That isn't an environment's name")
    return name


def library_name(name: str) -> str:
    """A library's name as the index has it: A_b.c and a-b-c are the same one."""
    return _SEPARATORS.sub("-", name).lower()


def requirement(text: Any) -> str:
    """A library with the versions that will do, as ``name``, ``name>=1.2,<2`` or ``name[extra]==1.2``.

    Nothing else gets to uv: not an address, a path or an option, which would have it fetch from anywhere.
    Returns it written one way. Raises LibraryError.
    """
    if not isinstance(text, str) or len(text) > REQUIREMENT_MOST:
        raise LibraryError(f"A library is a name of at most {REQUIREMENT_MOST} characters")
    found = _REQUIREMENT.fullmatch(text)
    if found is None:
        raise LibraryError(
            f"{text.strip()!r} isn't a library's name with the versions that will do, such as name>=1.2,<2"
        )
    extras = sorted({library_name(extra.strip()) for extra in (found["extras"] or "").split(",") if extra.strip()})
    if not all(re.fullmatch(_NAME, extra) for extra in extras):
        raise LibraryError(f"{text.strip()!r} has an extra that isn't a name")
    versions = ",".join(clause.replace(" ", "") for clause in (found["versions"] or "").split(",") if clause.strip())
    return library_name(found["name"]) + (f"[{','.join(extras)}]" if extras else "") + versions


def name_of(checked: str) -> str:
    """The library a requirement or an exact version is for."""
    found = re.match(_NAME, checked)
    assert found is not None
    return library_name(found[0])


def pin(text: Any) -> str:
    """One library in one exact version, as ``name==1.2.3``. Raises LibraryError."""
    if not isinstance(text, str) or len(text) > REQUIREMENT_MOST or (found := _PIN.fullmatch(text.strip())) is None:
        raise LibraryError(f"{str(text)[:REQUIREMENT_MOST]!r} isn't a library in one exact version")
    return f"{library_name(found['name'])}=={found['version']}"


def needs_of(declaration: Mapping[str, Any]) -> tuple[list[str], bool]:
    """The libraries a module declares, each written one way, and whether it asks for an environment of its
    own. Raises LibraryError for what isn't a library."""
    needs = set()
    for one in declaration.get("dependencies", ()):
        if not isinstance(one, Mapping) or "pip" not in one:
            continue
        versions = one.get("version", "")
        if not isinstance(one["pip"], str) or not isinstance(versions, str):
            raise LibraryError("A library's pip and version are text")
        if versions.strip() and versions.strip()[0] not in "<>=!~":
            raise LibraryError(
                f"The version of {one['pip']} says how it compares, such as >=1.2 or ==1.2.3, not {versions!r}"
            )
        needs.add(requirement(f"{one['pip']}{versions}"))
    return sorted(needs), declaration.get("environment") == "own"


def python_version() -> str:
    """The Python an environment is built for. Another patch release runs it as well."""
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def base_python() -> str:
    """The Python this one's environment was made from: the system's, where Mycodo is installed."""
    return str(getattr(sys, "_base_executable", None) or sys.executable)


def site_packages(environment: Path) -> Path:
    return environment / "lib" / f"python{python_version()}" / "site-packages"


def system_packages() -> Path | None:
    """Debian's packages, when this is Debian's Python."""
    if Path(sys.base_prefix) == SYSTEM_PACKAGES.parents[2] and SYSTEM_PACKAGES.is_dir():
        return SYSTEM_PACKAGES
    return None


def use(environment: Path | None) -> None:
    """In a copy that has become its module's user: put the module's libraries on the path, after Python's
    own and Mycodo's code, and Debian's after them.

    Not before: a library can have a file that's run when it's found (``.pth``), and that's the module's
    code like any other. A program the module starts with ``sys.executable`` gets the same libraries, and
    never Mycodo's.

    Raises LibraryError when the environment isn't for this Python.
    """
    if environment is None:
        sys.executable = base_python()
        if (system := system_packages()) is not None:
            site.addsitedir(str(system))
        return
    packages = site_packages(environment)
    if not packages.is_dir():
        raise LibraryError(f"Its libraries in {environment} aren't for Python {python_version()}, which runs it")
    # Debian's come after, by a .pth file the environment has: see _build()
    site.addsitedir(str(packages))
    sys.executable = str(environment / "bin" / "python")
    sys.prefix = sys.exec_prefix = str(environment)
    os.environ["VIRTUAL_ENV"] = str(environment)
    os.environ["PATH"] = f"{environment / 'bin'}{os.pathsep}{os.environ.get('PATH', os.defpath)}"


def seal(folder: Path) -> None:
    """In a copy with the environment's ID, when nothing else runs with it any more: remove what the build
    worked with, and let everyone read the environment and nobody write it.

    A file that would run as its owner (setuid) is none after this. Links are left: whoever follows one
    reads with their own rights.
    """
    from mycodo.isolation.fence import empty

    work, venv = folder / "work", folder / "venv"
    if work.exists():
        empty(work)
        work.rmdir()
    os.chmod(venv, 0o555)
    for inside, folders, files in os.walk(venv):
        # A folder is opened before it's walked into: one that's closed would hide what's in it
        for name in folders:
            path = os.path.join(inside, name)
            if not os.path.islink(path):
                os.chmod(path, 0o555)
        for name in files:
            path = os.path.join(inside, name)
            if not os.path.islink(path):
                os.chmod(path, 0o555 if os.stat(path, follow_symlinks=False).st_mode & 0o111 else 0o444)
    os.chmod(folder, 0o555)


# The program in a copy that finds versions or builds


def serve(connection: socket.socket, uv: Path | None, work: Path, venv: Path | None) -> NoReturn:
    """Be the process that finds versions, or builds an environment: do the one thing the daemon asks on
    the connection, answer, and end.

    :param work: a folder of its own, for what uv fetches and builds
    :param venv: where the environment is built. None: this one only finds versions.
    """
    wire.keep_only(connection)
    code = 1
    with contextlib.suppress(OSError, wire.WireError):
        message = wire.unpack(_read(connection, wire.length(_read(connection, wire.HEADER.size))))
        try:
            answer = _do(message, uv, work, venv)
        except (LibraryError, KeyError, TypeError, AttributeError, OSError) as error:
            answer = {"failed": str(error) if isinstance(error, LibraryError) else f"{type(error).__name__}: {error}"}
        connection.sendall(wire.pack(answer))
        code = 0
    os._exit(code)


def _read(connection: socket.socket, size: int) -> bytes:
    read = b""
    while len(read) < size:
        more = connection.recv(size - len(read))
        if not more:
            raise OSError("The connection closed")
        read += more
    return read


def _do(message: Mapping[str, Any], uv: Path | None, work: Path, venv: Path | None) -> dict[str, Any]:
    if uv is None or not uv.is_file():
        raise LibraryError("uv, which installs libraries, isn't there in this installation of Mycodo")
    for folder in (work, work / "tmp"):
        folder.mkdir(mode=0o700, exist_ok=True)
    if message.get("do") == "resolve":
        return _resolve(message, uv, work)
    if message.get("do") == "build" and venv is not None:
        return _build(message, uv, work, venv)
    raise LibraryError(f"This process doesn't do {message.get('do')!r}")


def _resolve(message: Mapping[str, Any], uv: Path, work: Path) -> dict[str, Any]:
    """The exact versions that fit what's needed, with those there are already kept as they are."""
    needed = _listed(message["requirements"], requirement)
    kept = _listed(message.get("constraints", ()), pin)
    if not needed:
        return {"pins": []}
    (work / "requirements.in").write_text("".join(f"{one}\n" for one in needed), encoding="ascii")
    (work / "constraints.txt").write_text("".join(f"{one}\n" for one in kept), encoding="ascii")
    failed = _uv(
        uv, work,
        ["pip", "compile", "requirements.in", "--constraints", "constraints.txt", "--output-file", "pins.txt",
         "--no-header", "--no-annotate", "--quiet", "--python", base_python(), *_index(message.get("index", {}))],
    )  # fmt: skip
    if failed is not None:
        return {"failed": failed}
    lines = (work / "pins.txt").read_text(encoding="utf-8", errors="replace").splitlines()
    return {"pins": [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]}


def _build(message: Mapping[str, Any], uv: Path, work: Path, venv: Path) -> dict[str, Any]:
    """An environment with exactly these versions, and nothing else."""
    pins = _listed(message["pins"], pin)
    (work / "pins.txt").write_text("".join(f"{one}\n" for one in pins), encoding="ascii")
    failed = _uv(uv, work, ["venv", str(venv), "--python", base_python(), "--no-project", "--quiet"])
    if failed is None:
        failed = _uv(
            uv, work,
            # Compiled now: nobody can write there afterwards, and every start would compile it anew
            ["pip", "sync", "pins.txt", "--python", str(venv / "bin" / "python"), "--compile-bytecode",
             "--allow-empty-requirements", "--quiet", *_index(message.get("index", {}))],
        )  # fmt: skip
    if failed is not None:
        return {"failed": failed}
    if (system := system_packages()) is not None:
        # Last on the path, in the module's process and in any Python it starts itself
        (site_packages(venv) / "zz_system_packages.pth").write_text(f"{system}\n", encoding="ascii")
    return {"built": True, "python": python_version()}


def _listed(given: Any, checked: Any) -> list[str]:
    if not isinstance(given, Sequence) or isinstance(given, str) or len(given) > REQUIREMENTS_MOST:
        raise LibraryError(f"Libraries are a list of at most {REQUIREMENTS_MOST}")
    return sorted({checked(one) for one in given})


def _index(index: Mapping[str, Any]) -> list[str]:
    """Where libraries are fetched from, when that isn't PyPI: as the system's settings say."""
    arguments = []
    for option, name in (("--default-index", "default"), ("--index", "extra"), ("--find-links", "find_links")):
        values = index.get(name) or []
        for value in [values] if isinstance(values, str) else values:
            if not isinstance(value, str) or not value.strip() or any(ord(letter) < 32 for letter in value):
                raise LibraryError(f"{value!r} isn't an address for libraries")
            # In one piece with its option: nothing in it is read as another option
            arguments.append(f"{option}={value.strip()}")
    if index.get("only_these"):
        arguments.append("--no-index")
    return arguments


def _uv(uv: Path, work: Path, arguments: list[str]) -> str | None:
    """Run uv. Returns None when it worked, else what it said: of much, the beginning and the end."""
    environment = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(work),
        "TMPDIR": str(work / "tmp"),
        "UV_CACHE_DIR": str(work / "cache"),
        # Nobody's settings but these
        "UV_NO_CONFIG": "1",
        # The system's Python, which gets Debian's security updates
        "UV_PYTHON_DOWNLOADS": "never",
        # The environment stands on its own: nothing in it is a link into what's removed afterwards
        "UV_LINK_MODE": "copy",
        "UV_NO_PROGRESS": "1",
        "NO_COLOR": "1",
    }
    for kept in ("LANG", "LC_ALL", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        if kept in os.environ:
            environment[kept] = os.environ[kept]
    # To a file: a compiler can say more than fits in memory
    with (work / "uv.log").open("wb") as said:
        code = subprocess.run(  # noqa: S603
            [str(uv), *arguments], env=environment, cwd=work, stdin=subprocess.DEVNULL, stdout=said,
            stderr=subprocess.STDOUT, check=False,
        ).returncode  # fmt: skip
    if code == 0:
        return None
    with (work / "uv.log").open("rb") as said:
        size = os.fstat(said.fileno()).st_size
        # What failed is said first, and why it did is what a compiler said last
        first = said.read(SAID_FIRST if size > SAID_MOST else SAID_MOST)
        left = b""
        if size > SAID_MOST:
            said.seek(size - (SAID_MOST - SAID_FIRST - len(SAID_LEFT_OUT)))
            left = said.read()
    text = first.decode("utf-8", errors="replace").strip()
    if left:
        text += SAID_LEFT_OUT.decode() + left.decode("utf-8", errors="replace").strip()
    return text or f"uv ended with {code} and said nothing"
