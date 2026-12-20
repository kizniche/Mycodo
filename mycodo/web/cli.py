"""The mycodo-web command: what the mycodo-web service runs."""

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

import uvicorn
from sqlalchemy.exc import SQLAlchemyError

from mycodo import __version__
from mycodo.config import ConfigError, load
from mycodo.web.app import create_app

logger = logging.getLogger("mycodo.web")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mycodo-web", description="Serves Mycodo's web interface.")
    parser.add_argument("--version", action="version", version=f"Mycodo {__version__}")
    parser.add_argument("--config", type=Path, help="the settings file (default: /etc/mycodo/mycodo.toml)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("alembic").setLevel(logging.WARNING)
    try:
        config = load(args.config)
        app = create_app(config)
        socket = config.web_socket
        socket.parent.mkdir(parents=True, exist_ok=True)
    except ConfigError as error:
        logger.error("%s", error)
        return 1
    except (OSError, SQLAlchemyError) as error:
        logger.error("The web server couldn't start: %s", error)
        return 1
    # nginx is in front and is the only one that connects: the address and scheme it passes on
    # are the browser's
    uvicorn.run(
        app, uds=str(socket), log_config=None, access_log=False, proxy_headers=True, forwarded_allow_ips="*"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
