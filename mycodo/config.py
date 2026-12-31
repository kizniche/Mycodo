"""Where a Mycodo installation keeps things: read from /etc/mycodo/mycodo.toml.

``SETTINGS`` has what the file can hold, with what each setting is for and what it is when it's left out. The
manual's page about the file is made from it (tools/manual_reference.py).

The file holds the InfluxDB token, so only root and the mycodo user can read it.
"""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_FILE = Path("/etc/mycodo/mycodo.toml")
# Set to use another file, as the tests and a development setup do
ENVIRONMENT_VARIABLE = "MYCODO_CONFIG"


@dataclass(frozen=True)
class Setting:
    """One setting of the file: the field of Config it's for, and what the manual says about it."""

    field: str
    about: str


SETTINGS: dict[str, dict[str, Setting]] = {
    "paths": {
        "data": Setting("data_dir", "The folder with the settings database, your own modules (in `custom`) "
                        "and Blueprints (in `blueprints`), and measurements that couldn't be written to InfluxDB yet."),
        "run": Setting("run_dir", "The folder with the socket that the web interface reaches the daemon through."),
        "cache": Setting("cache_dir", "What Mycodo can make again by itself. It can be emptied."),
    },
    "influxdb": {
        "url": Setting("influxdb_url", "Where InfluxDB is."),
        "org": Setting("influxdb_org", "The organization in InfluxDB."),
        "bucket": Setting("influxdb_bucket", "The bucket that measurements are stored in."),
        "token": Setting("influxdb_token", "What Mycodo shows InfluxDB to be let in. The installer makes one that's "
                         "good for this bucket only."),
    },
    "web": {
        "http_port": Setting("web_http_port", "The port for http. It only sends a browser on to https."),
        "https_port": Setting("web_https_port", "The port the web interface is at."),
        "nginx_site": Setting("web_nginx_site", "`false` when you put the web interface into a site of your own in "
                              "nginx: Mycodo then leaves nginx alone."),
        "keep_nginx_default": Setting("web_keep_nginx_default", "`true` when you chose to keep the site that nginx "
                                      "came with on port 80. The installer doesn't ask again."),
    },
    "hardware": {
        "board": Setting("board", "The board whose pins this computer has, for one that isn't recognized right, or "
                         "`none`. Left out, Mycodo recognizes it by itself."),
    },
    "modules": {
        "first_id": Setting("modules_first_id", "The first of the 6000 user IDs that your own modules run as, each "
                            "device's as its own. The installer looks whether they're free."),
    },
}  # fmt: skip
# The settings that are numbers, and the ones that are true or false. Every other one is text.
_PORTS = {"http_port", "https_port"}
# The least and the highest that the first of the users' modules' user IDs can be: above the system's own, and
# with room for the 6000 that follow
FIRST_ID_LEAST, FIRST_ID_MOST = 1000, 2_000_000_000
_SWITCHES = {"nginx_site", "keep_nginx_default"}


class ConfigError(Exception):
    """The settings file can't be used, with what to change."""


@dataclass(frozen=True)
class Config:
    data_dir: Path = Path("/var/lib/mycodo")
    run_dir: Path = Path("/run/mycodo")
    # What can be made again
    cache_dir: Path = Path("/var/cache/mycodo")
    influxdb_url: str = "http://127.0.0.1:8086"
    influxdb_org: str = "mycodo"
    influxdb_bucket: str = "mycodo"
    influxdb_token: str = ""
    # The ports nginx serves the web interface on
    web_http_port: int = 80
    web_https_port: int = 443
    # False where the web interface is in a site of the user's own: Mycodo leaves nginx alone
    web_nginx_site: bool = True
    # True where the user chose to keep the site nginx was installed with on port 80: the installer
    # doesn't ask again
    web_keep_nginx_default: bool = False
    # The board whose pins this system has, when not the one it's recognized as
    board: str | None = None
    # The first of the user IDs that users' modules run as (see mycodo.isolation.host)
    modules_first_id: int = 70000

    @property
    def database(self) -> Path:
        return self.data_dir / "mycodo.db"

    @property
    def custom_modules(self) -> Path:
        return self.data_dir / "custom"

    @property
    def blueprints(self) -> Path:
        """The user's own Blueprints, a file each. The web server reads and writes them."""
        return self.data_dir / "blueprints"

    @property
    def kept_modules(self) -> Path:
        """What was read of the users' module files: the daemon writes it, and the web server reads it."""
        return self.cache_dir / "modules.json"

    @property
    def pending_measurements(self) -> Path:
        """Measurements not written to InfluxDB yet, kept through a restart."""
        return self.data_dir / "pending-measurements.jsonl"

    @property
    def daemon_socket(self) -> Path:
        return self.run_dir / "daemon.sock"

    @property
    def web_socket(self) -> Path:
        """Where the web server listens for nginx. In a folder of its own beside the daemon's:
        nginx has to reach this socket, and has no business with the daemon's."""
        return self.run_dir.with_name(self.run_dir.name + "-web") / "web.sock"


def is_first_id(value: object) -> bool:
    """Whether a value can be the first of the user IDs that users' modules run as."""
    return isinstance(value, int) and not isinstance(value, bool) and FIRST_ID_LEAST <= value <= FIRST_ID_MOST


def load(path: Path | None = None) -> Config:
    """The settings from ``path``, the file named by MYCODO_CONFIG, or /etc/mycodo/mycodo.toml.

    Without a file, every setting has its default. A file that's given and missing is an error,
    and so is a setting the file has that Mycodo doesn't know: a misspelled one would be ignored
    otherwise.
    """
    given = path or (Path(os.environ[ENVIRONMENT_VARIABLE]) if os.environ.get(ENVIRONMENT_VARIABLE) else None)
    file = given or DEFAULT_FILE
    if not file.exists():
        if given is not None:
            raise ConfigError(f"{file} doesn't exist")
        return Config()
    try:
        with file.open("rb") as opened:
            data = tomllib.load(opened)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"{file} can't be read: {error}") from None
    for section, values in data.items():
        if section not in SETTINGS:
            raise ConfigError(f"{file}: unknown section [{section}]. The sections: {', '.join(sorted(SETTINGS))}")
        if not isinstance(values, dict):
            raise ConfigError(f"{file}: {section} is a section: write [{section}] on a line, and its settings under it")
        for key, value in values.items():
            if key not in SETTINGS[section]:
                known = ", ".join(sorted(SETTINGS[section]))
                raise ConfigError(f"{file}: unknown setting {key} in [{section}]. Its settings: {known}")
            if key in _PORTS:
                if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 65536:
                    raise ConfigError(f"{file}: {key} in [{section}] is a port number, such as {key} = 8443")
            elif key == "first_id":
                if not is_first_id(value):
                    raise ConfigError(
                        f"{file}: first_id in [modules] is a user ID from {FIRST_ID_LEAST} to {FIRST_ID_MOST}, "
                        "such as first_id = 70000"
                    )
            elif key in _SWITCHES:
                if not isinstance(value, bool):
                    raise ConfigError(f"{file}: {key} in [{section}] is true or false, such as {key} = false")
            elif not isinstance(value, str) or not value:
                raise ConfigError(f'{file}: {key} in [{section}] is text, such as {key} = "..."')
    given_values: dict[str, Any] = {
        SETTINGS[section][key].field: Path(value) if section == "paths" else value
        for section, values in data.items()
        for key, value in values.items()
    }
    return Config(**given_values)
