"""Where a Mycodo installation keeps things: read from /etc/mycodo/mycodo.toml.

::

    [paths]
    data = "/var/lib/mycodo"
    run = "/run/mycodo"
    cache = "/var/cache/mycodo"

    [influxdb]
    url = "http://127.0.0.1:8086"
    org = "mycodo"
    bucket = "mycodo"
    token = "..."

    [web]
    http_port = 80
    https_port = 443
    nginx_site = true

    [hardware]
    board = "raspberry_pi_4"

    [modules]
    first_id = 70000

Anything left out has the value shown here, except the board, which is recognized by itself:
naming one (a file of mycodo/boards, or "none") is for a system that isn't recognized right.

``first_id`` is the first of the 6000 user IDs that users' modules run as, each device's as its own. The
installer looks whether they're free, and takes another first one with ``--modules-first-id``.

The file holds the InfluxDB token, so only root and the mycodo user can read it.
"""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_FILE = Path("/etc/mycodo/mycodo.toml")
# Set to use another file, as the tests and a development setup do
ENVIRONMENT_VARIABLE = "MYCODO_CONFIG"

_KEYS = {
    "paths": {"data", "run", "cache"},
    "influxdb": {"url", "org", "bucket", "token"},
    "web": {"http_port", "https_port", "nginx_site", "keep_nginx_default"},
    "hardware": {"board"},
    "modules": {"first_id"},
}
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
        if section not in _KEYS:
            raise ConfigError(f"{file}: unknown section [{section}]. The sections: {', '.join(sorted(_KEYS))}")
        if not isinstance(values, dict):
            raise ConfigError(f"{file}: {section} is a section: write [{section}] on a line, and its settings under it")
        for key, value in values.items():
            if key not in _KEYS[section]:
                known = ", ".join(sorted(_KEYS[section]))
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
    paths, influxdb, web = data.get("paths", {}), data.get("influxdb", {}), data.get("web", {})
    hardware = data.get("hardware", {})
    default = Config()
    return Config(
        data_dir=Path(paths.get("data", default.data_dir)),
        run_dir=Path(paths.get("run", default.run_dir)),
        cache_dir=Path(paths.get("cache", default.cache_dir)),
        influxdb_url=influxdb.get("url", default.influxdb_url),
        influxdb_org=influxdb.get("org", default.influxdb_org),
        influxdb_bucket=influxdb.get("bucket", default.influxdb_bucket),
        influxdb_token=influxdb.get("token", default.influxdb_token),
        web_http_port=web.get("http_port", default.web_http_port),
        web_https_port=web.get("https_port", default.web_https_port),
        web_nginx_site=web.get("nginx_site", default.web_nginx_site),
        web_keep_nginx_default=web.get("keep_nginx_default", default.web_keep_nginx_default),
        board=hardware.get("board"),
        modules_first_id=data.get("modules", {}).get("first_id", default.modules_first_id),
    )
