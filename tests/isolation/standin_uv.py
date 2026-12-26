"""A stand-in for uv, for tests that are about the service and not about uv: it takes the words the service
gives uv, and writes what uv would, at once and without a network.

A library's name says what it does: ``nothing-fits`` has no version that fits, ``breaks`` can't be installed,
``sleeps`` takes its version in seconds to install, ``with-pth`` has a file that's run when it's found.
"""

import os
import sys
import time
from pathlib import Path


def main(words):
    if words[:2] == ["pip", "compile"]:
        return compile_(words)
    if words[0] == "venv":
        return venv(Path(words[1]))
    if words[:2] == ["pip", "sync"]:
        return sync(words)
    print(f"The stand-in doesn't know {words}")
    return 2


def option(words, name):
    return words[words.index(name) + 1]


def compile_(words):
    kept = dict(line.split("==") for line in Path(option(words, "--constraints")).read_text().split())
    pins = []
    for line in Path(words[2]).read_text().split():
        name = line.split("=")[0].rstrip("<>~!")
        if name == "nothing-fits":
            print("No solution found when resolving dependencies:\n  nothing-fits has no version that fits")
            return 1
        exact = line.split("==")[1] if "==" in line else "1.0"
        if name in kept and "==" in line and kept[name] != exact:
            print(f"No solution found when resolving dependencies:\n  {name}=={exact} and {name}=={kept[name]}")
            return 1
        pins.append(f"{name}=={kept.get(name, exact)}")
    Path(option(words, "--output-file")).write_text("# by the stand-in\n" + "".join(f"{pin}\n" for pin in pins))
    return 0


def venv(folder):
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    (folder / "bin").mkdir(parents=True)
    (folder / "bin/python").symlink_to(getattr(sys, "_base_executable", sys.executable))
    (folder / "pyvenv.cfg").write_text(f"home = {Path(getattr(sys, '_base_executable', sys.executable)).parent}\n")
    (folder / "lib" / version / "site-packages").mkdir(parents=True)
    return 0


def sync(words):
    python = Path(option(words, "--python"))
    packages = next((python.parents[1] / "lib").glob("python*")) / "site-packages"
    # As uv does: what it fetched stays where it works, and is no part of the environment
    (Path(os.environ["UV_CACHE_DIR"]) / "fetched").mkdir(parents=True)
    (Path(os.environ["UV_CACHE_DIR"]) / "fetched/closed").mkdir(mode=0o000)
    for pin in Path(words[2]).read_text().split():
        name, version = pin.split("==")
        if name == "breaks":
            print("error: Failed to build `breaks`\n" + "a line that the compiler said\n" * 2000 + "the last line")
            return 1
        if name == "sleeps":
            time.sleep(float(version))
        module = name.replace("-", "_")
        (packages / f"{module}.py").write_text(f"VERSION = {version!r}\n")
        if name == "with-pth":
            (packages / "with_pth.pth").write_text("import sys; print('found by a .pth file')\n")
        if name == "has-a-program":
            program = python.parent / "has-a-program"
            program.write_text("#!/bin/sh\necho run\n")
            # One that would run as whoever owns it, and a folder that's closed
            program.chmod(0o4755)
            (packages / "closed").mkdir()
            (packages / "closed/inside.py").write_text("")
            (packages / "closed").chmod(0o000)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
