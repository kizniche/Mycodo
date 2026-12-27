"""The libraries users' modules need: environments of their own, apart from Mycodo's.

An environment is a Python virtual environment that uv builds from a list of exact versions. A copy of the
service builds it, with a user ID that nothing else ever has: what a library does while it's installed (a
``setup.py`` is anyone's code) has nothing else in reach, and no module can change a library that another
one loads. Once built it's sealed, readable by all and written by none, and never changed again: a change
is another environment beside it.

Nothing but Python's own library is used here. It runs in copies, and the daemon uses its checks.
"""

import contextlib
import csv
import filecmp
import importlib.metadata
import os
import py_compile
import re
import shutil
import site
import socket
import stat
import subprocess
import sys
from collections import Counter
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
_SYSTEM_PACKAGE = re.compile(r"[a-z0-9][a-z0-9+.-]{1,99}")
# Where Debian lists the files of each of its packages
DPKG_INFO = Path("/var/lib/dpkg/info")
# And where it says what each needs
DPKG_STATUS = Path("/var/lib/dpkg/status")


class SealError(Exception):
    """What was built can't be made an environment that modules run with. ``code`` is what the copy that
    looked ends with, which is all the service gets of it: see SEAL_REFUSALS."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


# What the service says for each, to whoever asked for the libraries
SEAL_REFUSALS = {
    3: "one of the libraries left a link that leads out of where they're installed",
    4: "one of the libraries left something that's neither a file nor a folder",
    5: "one of the libraries left a file that belongs to someone else",
    6: "a file of a library that other modules have already isn't what it was: another library changed it",
}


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


def _leave_mycodos() -> None:
    """Take Mycodo's own environment out of what a module's programs are told.

    As a service nothing names it. Started by hand from an activated environment, ``VIRTUAL_ENV`` is Mycodo's
    and its programs are the first on ``PATH``: a ``python`` the module starts by name would be Mycodo's then.
    """
    os.environ.pop("VIRTUAL_ENV", None)
    if sys.prefix == sys.base_prefix:
        return
    mycodos = {os.path.join(sys.prefix, "bin"), os.path.realpath(os.path.join(sys.prefix, "bin"))}
    path = os.environ.get("PATH", os.defpath).split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join(one for one in path if one.rstrip("/") not in mycodos)


def use(environment: Path | None) -> None:
    """In a copy that has become its module's user: put the module's libraries on the path, after Python's
    own and Mycodo's code, and Debian's after them.

    Not before: a library can have a file that's run when it's found (``.pth``), and that's the module's
    code like any other. A program the module starts with ``sys.executable``, or by a name on ``PATH``, gets
    the same libraries, and never Mycodo's.

    Raises LibraryError when the environment isn't for this Python.
    """
    _leave_mycodos()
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


def seal(folder: Path, before: Path | None = None) -> None:
    """In a copy with the environment's ID, when nothing else runs with it any more: remove what the build
    worked with, look at what's there, and let everyone read the environment and nobody write it.

    What's there is the environment's own files and folders, and links that stay inside it. A link that leads
    out of it would be written by whoever can write where it leads, and run by every module that has the
    environment. Only the links to Python itself lead out. A file that would run as its owner (setuid) is none
    after this.

    :param before: the environment (its ``venv``) that this one takes the place of. What a library has there,
        it has here when it's here in the same version: another library can't have changed it.

    Raises SealError.
    """
    from mycodo.isolation.fence import empty

    work, venv = folder / "work", folder / "venv"
    if work.exists():
        empty(work)
        work.rmdir()
    inside_of, mine, python = os.path.realpath(venv), os.getuid(), os.path.realpath(base_python())
    programs = os.path.join(inside_of, "bin")
    os.chmod(venv, 0o555)
    for inside, folders, files in os.walk(venv):
        for name in (*folders, *files):
            path = os.path.join(inside, name)
            found = os.lstat(path)
            if stat.S_ISLNK(found.st_mode):
                leads_to = os.path.realpath(path)
                is_python = os.path.realpath(inside) == programs and leads_to == python
                if not is_python and os.path.commonpath([inside_of, leads_to]) != inside_of:
                    raise SealError(3, f"{path} is a link to {os.readlink(path)}")
            elif not (stat.S_ISDIR(found.st_mode) or stat.S_ISREG(found.st_mode)):
                raise SealError(4, f"{path} is neither a file nor a folder")
            elif found.st_uid != mine:
                raise SealError(5, f"{path} belongs to the user {found.st_uid}")
            elif stat.S_ISDIR(found.st_mode):
                # A folder is opened before it's walked into: one that's closed would hide what's in it
                os.chmod(path, 0o555)
            else:
                os.chmod(path, 0o555 if found.st_mode & 0o111 else 0o444)
    if before is not None:
        _as_before(site_packages(before), site_packages(venv))
    os.chmod(folder, 0o555)


def _as_before(old: Path, new: Path) -> None:
    """Every file of a library that's in both in the same version is the same in both. Raises SealError.

    Which files a library has is read from what the old one says of itself (its RECORD), which nobody could
    change since it was made ready.

    Two libraries can bring the same file. Whose is there in the end is the order the installer wrote them
    in, and uv writes several at once, so it isn't the same each time. Where both are in both environments
    in the same versions, the file is taken from the old one: what modules ran with is what they go on with.
    Any other difference is another library's doing, or a change that nobody asked for.
    """
    if not old.is_dir():
        return
    # As they are, also where the folder they're in is reached by a link (/var/lib on another disk): what's
    # in each is told from what leads out of it by where it really is
    old, new = old.resolve(), new.resolve()
    listed: dict[str, list[str]] = {}
    for about in sorted(old.glob("*.dist-info")):
        if not (new / about.name).is_dir():
            # Not here any more, or in another version
            continue
        try:
            with (about / "RECORD").open(newline="", encoding="utf-8", errors="replace") as record:
                listed[about.name] = sorted({os.path.normpath(row[0]) for row in csv.reader(record) if row})
        except OSError:
            continue
    brought = Counter(name for names in listed.values() for name in names)
    for library, names in listed.items():
        for name in names:
            was = old / name
            # Not what Python or the installer writes beside it, which says where and when
            if name.endswith(".pyc") or was.parent == old / library or not was.is_file() or was.is_symlink():
                continue
            if old not in was.resolve().parents:
                continue
            now = new / name
            try:
                is_file = now.is_file() and not now.is_symlink()
                same = is_file and filecmp.cmp(was, now, shallow=False)
            except OSError:
                is_file = same = False
            if same:
                continue
            if is_file and brought[name] > 1 and new in now.resolve().parents:
                _take(was, now)
                continue
            raise SealError(6, f"{now} of {library.removesuffix('.dist-info')} isn't as it is in {old}")


def _take(was: Path, now: Path) -> None:
    """Have a file with the content it had in the environment before, in a folder that's closed already.
    Compiled where the installer compiled the others: nobody can write there later, and every start of a
    module would compile it anew."""
    folder = now.parent
    rights = stat.S_IMODE(os.lstat(now).st_mode)
    os.chmod(folder, 0o755)
    try:
        # Beside it and then in its place: what it was can be one file with something else of the installer's
        beside = folder / f".{now.name}.as-before"
        shutil.copyfile(was, beside)
        os.chmod(beside, rights)
        os.replace(beside, now)
        compiled = folder / "__pycache__"
        if now.suffix == ".py" and compiled.is_dir() and not compiled.is_symlink():
            # What was compiled of the other one isn't this
            os.chmod(compiled, 0o755)
            try:
                for stale in compiled.glob(f"{now.stem}.*.pyc"):
                    stale.unlink()
                with contextlib.suppress(OSError, NotImplementedError):
                    # Read, not run. One that can't be compiled is left as it is, as by the installer.
                    written = py_compile.compile(str(now), quiet=2)
                    if written is not None:
                        os.chmod(written, 0o444)
            finally:
                os.chmod(compiled, 0o555)
    finally:
        os.chmod(folder, 0o555)


def system_package(name: Any) -> str:
    """The name of a package of the system's (an apt package), as it's kept. Raises LibraryError."""
    if not isinstance(name, str) or _SYSTEM_PACKAGE.fullmatch(name.strip()) is None:
        raise LibraryError(f"{str(name)[:100]!r} isn't the name of a package of the system's")
    return name.strip()


def proxy(value: Any) -> str:
    """The address of a proxy that libraries are fetched through, as it's kept. Raises LibraryError, which
    doesn't repeat the address: it can have a password in it."""
    if not isinstance(value, str) or len(value) > 2000 or any(ord(letter) <= 32 for letter in value.strip()):
        raise LibraryError("That isn't the address of a proxy")
    if not value.strip().startswith(("http://", "https://", "socks5://", "socks5h://")):
        raise LibraryError("The address of a proxy starts with http://, https://, socks5:// or socks5h://")
    return value.strip()


def system_pins(
    folder: Path | None, packages: Sequence[str], info: Path = DPKG_INFO, status: Path = DPKG_STATUS
) -> list[str]:
    """The versions the system has, each as ``name==version``, of the libraries that some of its packages are
    and of what those need: for a module that uses such a package, which was made for these versions.

    :param folder: where the system has its libraries for Python
    :param packages: packages of the system's, such as python3-picamera2
    :param info: where the system lists the files of each package
    :param status: where the system says what each package needs

    What a package needs is what the system says it does, and what the library itself says: Debian takes the
    second out of many. Where it can't be told which libraries a package is, every version the system has is
    returned.
    """
    if folder is None or not folder.is_dir() or not packages:
        return []
    found: dict[str, list[tuple[str, Any]]] = {}
    for one in importlib.metadata.distributions(path=[str(folder)]):
        # One that doesn't say what it is, or in which version, keeps nothing
        with contextlib.suppress(Exception):
            name, version = one.metadata["Name"], one.metadata["Version"]
            if isinstance(name, str) and isinstance(version, str) and version[:1].isdigit():
                found.setdefault(library_name(name), []).append((pin(f"{name}=={version}"), one))
    # One version of each: a system has one
    have = {name: both[0] for name, both in found.items() if len(both) == 1}
    look: list[str] = []
    for package in packages:
        its = _libraries_of(system_package(package), folder, info) & set(have)
        if not its:
            return sorted(kept for kept, _ in have.values())
        look += sorted(its)
    # What the system says they need, of its packages for Python, and those in turn
    needed, seen, ahead = _packages_needed(status), set(packages), list(packages)
    while ahead:
        for package in sorted(needed.get(ahead.pop(), ())):
            if package not in seen:
                seen.add(package)
                ahead.append(package)
                look += sorted(_libraries_of(package, folder, info) & set(have))
    wanted: set[str] = set()
    while look:
        name = look.pop()
        if name in wanted:
            continue
        wanted.add(name)
        with contextlib.suppress(Exception):
            for requires in have[name][1].requires or ():
                named = re.match(_NAME, requires.strip())
                # Not what it only needs for something extra, which the system needn't have
                if named is not None and "extra" not in requires.partition(";")[2] and library_name(named[0]) in have:
                    look.append(library_name(named[0]))
    return sorted(have[name][0] for name in wanted)


def _libraries_of(package: str, folder: Path, info: Path) -> set[str]:
    """The libraries for Python that a package of the system's has in a folder, by the names the index has."""
    names = set()
    for listing in (info / f"{package}.list", *sorted(info.glob(f"{package}:*.list"))):
        try:
            lines = listing.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            path = Path(line.strip())
            if path.parent == folder and path.suffix in (".dist-info", ".egg-info"):
                names.add(library_name(path.name.removesuffix(path.suffix).split("-")[0]))
    # By its own name, as most are called, where the system doesn't say
    return names or {library_name(package.removeprefix("python3-"))}


def _packages_needed(status: Path) -> dict[str, set[str]]:
    """The packages for Python that each installed package of the system's needs, as the system says."""
    needed: dict[str, set[str]] = {}
    try:
        lines = status.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return needed
    package = ""
    for line in lines:
        if line.startswith("Package:"):
            package = line.partition(":")[2].strip()
        elif not line.strip():
            package = ""
        elif package and line.startswith(("Depends:", "Pre-Depends:")):
            # Each is a name, with versions in brackets and an architecture after a colon, or one of several
            for one in re.split(r"[,|]", line.partition(":")[2]):
                name = one.strip().split(" ")[0].split(":")[0]
                if name.startswith("python3-") and _SYSTEM_PACKAGE.fullmatch(name):
                    needed.setdefault(package, set()).add(name)
    return needed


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
    packages = message.get("system") or ()
    if not isinstance(packages, Sequence) or isinstance(packages, str) or len(packages) > REQUIREMENTS_MOST:
        raise LibraryError("The system's packages are a list")
    packages = [system_package(one) for one in packages]
    if packages:
        # What Debian's libraries were made for. Where another version is kept for other modules, nothing fits,
        # and that's right: this module can't have both
        kept = sorted({*kept, *system_pins(system_packages(), packages)})
    (work / "requirements.in").write_text("".join(f"{one}\n" for one in needed), encoding="ascii")
    (work / "constraints.txt").write_text("".join(f"{one}\n" for one in kept), encoding="ascii")
    failed = _uv(
        uv, work,
        ["pip", "compile", "requirements.in", "--constraints", "constraints.txt", "--output-file", "pins.txt",
         "--no-header", "--no-annotate", "--quiet", "--python", base_python(), *_index(message.get("index", {}))],
        _network(message.get("index", {})),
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
            _network(message.get("index", {})),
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


def _network(index: Mapping[str, Any]) -> dict[str, str]:
    """How uv reaches where libraries are, when that isn't directly: as the system's settings say."""
    environment = {}
    if index.get("proxy"):
        address = proxy(index["proxy"])
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            environment[name] = environment[name.lower()] = address
    if index.get("system_certificates"):
        # The certificates the system trusts, and not the ones uv brings. Under the name uv had for it before, too.
        environment["UV_SYSTEM_CERTS"] = environment["UV_NATIVE_TLS"] = "1"
    return environment


def _uv(uv: Path, work: Path, arguments: list[str], network: Mapping[str, str] | None = None) -> str | None:
    """Run uv. Returns None when it worked, else what it said: of much, the beginning and the end.

    :param network: what it's told about reaching the network
    """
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
    for kept in ("LANG", "LC_ALL", "TZ"):
        if kept in os.environ:
            environment[kept] = os.environ[kept]
    environment.update(network or {})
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
