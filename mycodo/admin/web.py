"""The web interface's place on the system: its service, and its site in nginx.

The web server (the mycodo-web service) listens on a Unix socket and nothing else. systemd makes
that socket (mycodo-web.socket), for the mycodo user and the group nginx runs in, and hands it
to the web server: nobody else on the system reaches it, so every request comes through nginx,
and a request that arrives while the web server restarts waits for it. nginx is in
front of it: it holds the ports, does HTTPS with a certificate, and passes requests on. Mycodo
has a site file of its own in nginx and never touches another site's, so it sits beside
whatever else nginx serves.
"""

import contextlib
import hashlib
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

from mycodo.admin.system import (
    CACHE,
    CERTIFICATE,
    CERTIFICATE_KEY,
    CURRENT,
    DAEMON_UNIT,
    DATA,
    MYCODO_8,
    NGINX,
    NGINX_DEFAULT_OFF,
    USER,
    WEB_SOCKET,
    WEB_SOCKET_UNIT,
    WEB_UNIT,
    AdminError,
    System,
)

Say = Callable[[str], None]

# Tried in this order when nothing says which ports to use: a pair is taken when both are free
PORTS = ((80, 443), (8080, 8443))
SITE = "mycodo"
# The site nginx is installed with on Debian: a page that says "Welcome to nginx", and the one that
# answers on port 80 for every name until it's turned off
DEFAULT_SITE = "/etc/nginx/sites-available/default"
# The group nginx runs in where its own settings don't say
NGINX_GROUP = "www-data"
# Seconds nginx gets to serve the site after it's told to
SITE_TIMEOUT = 15.0
CERTIFICATE_DAYS = 3650

WEB_SERVICE = f"""\
[Unit]
Description=Mycodo web interface
Documentation=https://kizniche.github.io/Mycodo/
After=network.target {DAEMON_UNIT} {WEB_SOCKET_UNIT}
# Its socket: stopped with it, so nothing starts the web server in the middle of an install
Requires={WEB_SOCKET_UNIT}

[Service]
User={USER}
Group={USER}
ExecStart={CURRENT}/venv/bin/mycodo-web
Environment=HOME={DATA} XDG_CACHE_HOME={CACHE}
Restart=on-failure
RestartSec=5
# The settings database is in it
StateDirectory=mycodo
StateDirectoryMode=0750
CacheDirectory=mycodo
UMask=0027
# More than it needs by a wide margin. Where the system counts memory by service, the web server
# is the one that's stopped and started again past this, not the daemon or InfluxDB. Raspberry Pi
# OS doesn't count it unless that's turned on (cgroup_enable=memory), and then this does nothing.
MemoryMax=512M
# The web server can't become root, and can't write outside its own folders
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
LockPersonality=yes

[Install]
WantedBy=multi-user.target
"""

# The socket nginx connects to. Only the mycodo user and nginx's group may.
WEB_SOCKET_TEXT = f"""\
[Unit]
Description=Mycodo web interface (the socket nginx connects to)
Documentation=https://kizniche.github.io/Mycodo/

[Socket]
ListenStream={WEB_SOCKET}
SocketUser={USER}
SocketGroup=%GROUP%
SocketMode=0660
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
"""

# What a reverse proxy needs to pass the web interface on. Mycodo's own site has it, and it's
# printed for someone who puts it in a site of their own.
LOCATION = f"""\
    location / {{
        proxy_pass http://unix:{WEB_SOCKET};
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        # Set, not added to: the address Mycodo sees is the one nginx saw
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";
        # The script that draws the graphs is a third as large then. Not the stream of what's new.
        gzip on;
        gzip_min_length 1000;
        gzip_types text/css text/javascript application/json;
    }}
"""


def units(system: System) -> dict[str, str]:
    """The web server's two units for this system: its socket, for nginx's group, and its service."""
    group = nginx_group(system)
    if not system.group_exists(group):
        # No nginx here: the mycodo user only, until there is one and Mycodo is installed again
        group = USER
    return {WEB_SOCKET_UNIT: WEB_SOCKET_TEXT.replace("%GROUP%", group), WEB_UNIT: WEB_SERVICE}


def nginx_group(system: System) -> str:
    """The group nginx's workers run in: from its settings' ``user`` line, or Debian's."""
    try:
        text = (system.path(NGINX) / "nginx.conf").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return NGINX_GROUP
    found = re.search(r"^\s*user\s+([\w.-]+)(?:\s+([\w.-]+))?\s*;", text, re.MULTILINE)
    if found is None:
        return NGINX_GROUP
    # Without a group, nginx takes the group that's called as the user is
    return found.group(2) or found.group(1)


def choose_ports(
    system: System, given: tuple[int | None, int | None], saved: tuple[int | None, int | None], say: Say
) -> tuple[int, int]:
    """The ports for http and https: what's asked for, else what was used before, else the web's own.

    80 and 443, unless Mycodo 8 is installed here, which has them: then 8080 and 8443. The same
    when another program holds one of them. A port nginx itself holds is one Mycodo's site can
    be on too: nginx serves several sites from one port.
    """
    for port in given:
        if port is not None and not 0 < port < 65536:
            raise AdminError(f"{port} isn't a port: ports are 1 to 65535")
    chosen = [given[0] or saved[0], given[1] or saved[1]]
    needed = [index for index, port in enumerate(chosen) if port is None]
    usual, others = PORTS
    pair, why = usual, ""
    if needed and system.path(MYCODO_8).exists():
        pair, why = others, f"Mycodo 8 is installed here and has ports {usual[0]} and {usual[1]}"
    elif needed:
        held = [(usual[index], _held_by_another(system, usual[index])) for index in needed]
        busy = [f"port {port} is taken by {who}" for port, who in held if who]
        if busy:
            pair, why = others, " and ".join(busy).capitalize()
    if pair is others and any(_held_by_another(system, others[index]) for index in needed):
        raise AdminError(
            f"The ports {usual[0]}/{usual[1]} and {others[0]}/{others[1]} are taken on this system. "
            "Say which the web interface gets with --http-port and --https-port"
        )
    for index in needed:
        chosen[index] = pair[index]
    http, https = chosen
    assert http is not None and https is not None
    if why:
        say(f"{why}: the web interface gets {http} (http) and {https} (https). Others: --http-port and --https-port")
    if http == https:
        raise AdminError(f"http and https can't both be on port {http}")
    return http, https


def _held_by_another(system: System, port: int) -> str | None:
    """The program that holds a port, when it isn't nginx: that one Mycodo's site can't share it with."""
    who = system.port_holder(port)
    return None if who in (None, "nginx") else who


def site_text(system: System, http: int, https: int) -> str:
    # A system with IPv6 turned off has no address for nginx to listen on, and nginx refuses the file
    ipv6 = system.path("/proc/net/if_inet6").exists()
    to_https = "https://$host$request_uri" if https == 443 else f"https://$host:{https}$request_uri"
    listen_http = f"    listen {http};\n" + (f"    listen [::]:{http};\n" if ipv6 else "")
    # HTTP/2: a page that shows live values keeps a connection open, and over HTTP/1.1 a browser
    # allows a site six. How it's turned on depends on how new nginx is.
    way = _http2(system)
    on_listen = " http2" if way == "listen" else ""
    listen_https = f"    listen {https} ssl{on_listen};\n" + (
        f"    listen [::]:{https} ssl{on_listen};\n" if ipv6 else ""
    )
    if way == "directive":
        listen_https += "    http2 on;\n"
    return f"""\
# Mycodo's web interface. Written by mycodo-admin install, which writes it again every time:
# what's changed here is lost.
# - The ports: [web] in /etc/mycodo/mycodo.toml, then install again.
# - The certificate: put your own at the two paths below. The files that are there are kept.

server {{
{listen_http}    server_name _;
    return 301 {to_https};
}}

server {{
{listen_https}    server_name _;
    ssl_certificate {CERTIFICATE};
    ssl_certificate_key {CERTIFICATE_KEY};
    ssl_protocols TLSv1.2 TLSv1.3;

{LOCATION}}}
"""


def _http2(system: System) -> str:
    """How this nginx turns HTTP/2 on: "directive" (http2 on;), "listen" (on the listen line), or "" when it can't.

    nginx 1.25.1 and newer want the directive and warn about the other way. Older ones only know the listen line.
    """
    said = system.run(["nginx", "-V"], check=False)
    about = said.err + said.out
    if "http_v2_module" not in about:
        # Built without it, or nginx doesn't say: the site works without, a few tabs at a time
        return ""
    version = re.search(r"nginx/(\d+)\.(\d+)\.(\d+)", about)
    if version and tuple(int(part) for part in version.groups()) >= (1, 25, 1):
        return "directive"
    return "listen"


def site_files(system: System) -> tuple[Path, Path | None]:
    """Where Mycodo's site goes in this nginx: the file, and the link that turns it on where nginx has those."""
    nginx = system.path(NGINX)
    if (nginx / "sites-enabled").is_dir():
        return nginx / "sites-available" / SITE, nginx / "sites-enabled" / SITE
    if (nginx / "conf.d").is_dir():
        return nginx / "conf.d" / f"{SITE}.conf", None
    raise AdminError(
        f"{NGINX} has no sites-enabled and no conf.d folder, so Mycodo doesn't know where its site goes. "
        "Install with --no-nginx-site and put the web interface in a site of your own"
    )


def certificate(system: System, say: Say) -> None:
    """A certificate for HTTPS, signed by itself. One that's there, the user's own included, is kept."""
    cert, key = system.path(CERTIFICATE), system.path(CERTIFICATE_KEY)
    if cert.exists() and key.exists():
        return
    if system.which("openssl") is None:
        raise AdminError(
            "openssl makes the web interface's certificate, and it isn't installed. Install it "
            f"(sudo apt install openssl), or put a certificate at {CERTIFICATE} and its key at {CERTIFICATE_KEY}"
        )
    say("Making a certificate for the web interface (signed by itself: a browser asks before it trusts it)")
    cert.parent.mkdir(parents=True, exist_ok=True)
    system.own(cert.parent, "root", "root", 0o755)
    host = system.hostname()
    if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?", host):
        host = "mycodo"
    try:
        system.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
             "-sha256", "-days", str(CERTIFICATE_DAYS), "-subj", f"/CN={host}",
             "-addext", f"subjectAltName=DNS:{host},DNS:{host}.local,DNS:localhost,IP:127.0.0.1",
             "-keyout", key, "-out", cert]
        )  # fmt: skip
        system.own(key, "root", "root", 0o600)
        system.own(cert, "root", "root", 0o644)
    except BaseException:
        # Half a pair would be kept as the user's own the next time
        for file in (cert, key):
            file.unlink(missing_ok=True)
        raise


def set_up_site(system: System, http: int, https: int, check: bool, say: Say, default_off: bool = False) -> None:
    """Put Mycodo's site into nginx and have nginx take it up.

    A site nginx refuses, or that doesn't answer afterwards, is taken out again: nginx is left
    serving what it served before.

    On port 80, the site nginx was installed with would answer in place of Mycodo's. With ``default_off``
    it's turned off, when it's still as Debian installed it. One that someone changed is theirs, and is left.

    :param check: ask the web interface through nginx afterwards. Not when it isn't started.
    """
    certificate(system, say)
    file, link = site_files(system)
    text = site_text(system, http, https)
    before = file.read_text(encoding="utf-8") if file.exists() else None
    linked = link is None or link.is_symlink()
    active = system.run(["systemctl", "is-active", "--quiet", "nginx"], check=False).ok
    at_boot = system.run(["systemctl", "is-enabled", "--quiet", "nginx"], check=False).ok
    unchanged = stock_default_site(system) if http == 80 else None
    stock = unchanged if default_off else None
    # Mycodo isn't on port 80 (any more): the site that was turned off for it there is on again
    back = http != 80 and _default_site_on_again(system)
    if back:
        say("Turning the site nginx was installed with on again: Mycodo isn't on port 80")
    if before == text and linked and active and stock is None and not back:
        if check:
            _answers(system, https, say)
        return
    say(f"Writing nginx's site for the web interface: {_shown(system, file)}")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    if link is not None and not link.is_symlink():
        link.unlink(missing_ok=True)
        link.symlink_to(f"/{file.relative_to(system.root).as_posix()}")
    if stock is not None:
        say(
            'Turning off the site nginx was installed with (its "Welcome to nginx" page), so port 80 goes to '
            f"Mycodo. Its file stays: {DEFAULT_SITE}"
        )
        stock.unlink()
        system.path(NGINX_DEFAULT_OFF).write_text("Turned off by mycodo-admin install.\n", encoding="utf-8")
    elif http == 80 and unchanged is None and _has_default_site(system):
        say(
            "nginx has a default site of its own on port 80, which isn't the one it was installed with, so it's "
            "left as it is: it may answer there in place of Mycodo. Mycodo is on https."
        )
    told = False
    try:
        tested = system.run(["nginx", "-t"], check=False)
        if not tested.ok:
            raise AdminError(f"nginx refuses its settings with Mycodo's site in them:\n{tested.err.strip()}")
        told = True
        if active:
            system.run(["systemctl", "reload", "nginx"])
        else:
            say("nginx wasn't running: starting it, now and at every boot")
            system.run(["systemctl", "enable", "--now", "--quiet", "nginx"])
        if check:
            _answers(system, https, say)
    except BaseException:
        _take_out(system, file, link, before, linked)
        if stock is not None:
            _default_site_on_again(system)
        if told and active:
            # It has the site that's gone again: back to what it served before
            system.run(["systemctl", "reload", "nginx"], check=False)
        elif told:
            # It was started for this site only: stopped again, and at boot as it was
            system.run(["systemctl", "stop", "nginx"], check=False)
            if not at_boot:
                system.run(["systemctl", "disable", "--quiet", "nginx"], check=False)
        raise


def _answers(system: System, https: int, say: Say) -> None:
    until = time.monotonic() + SITE_TIMEOUT
    while not system.web_answers(https):
        if time.monotonic() >= until:
            raise AdminError(
                f"nginx has Mycodo's site, but https://127.0.0.1:{https}/ isn't answered by Mycodo. "
                f"Something else may hold port {https} (give another with --https-port), or nginx can't "
                "reach the web server. See /var/log/nginx/error.log, and: sudo nginx -T"
            )
        time.sleep(0.5)


def _take_out(system: System, file: Path, link: Path | None, before: str | None, linked: bool) -> None:
    with contextlib.suppress(OSError):
        if before is None:
            file.unlink(missing_ok=True)
        else:
            file.write_text(before, encoding="utf-8")
        if link is not None and not linked:
            link.unlink(missing_ok=True)


def _has_default_site(system: System) -> bool:
    link = system.path(NGINX) / "sites-enabled" / "default"
    return link.is_symlink() or link.exists()


def stock_default_site(system: System) -> Path | None:
    """The link that turns on the site nginx was installed with, when that site is still exactly the
    file its package installed. None for one that was changed, or that isn't Debian's."""
    link = system.path(NGINX) / "sites-enabled" / "default"
    file = system.path(DEFAULT_SITE)
    if not link.is_symlink() or not file.is_file():
        return None
    if os.readlink(link) not in (DEFAULT_SITE, "../sites-available/default"):
        # A link to something else (Mycodo 8 puts its own site there)
        return None
    if system.which("dpkg-query") is None:
        return None
    # The package knows what it installed: each of its settings files with its checksum
    listed = system.run(["dpkg-query", "-W", "-f=${Conffiles}\\n", "nginx-common", "nginx"], check=False).out
    installed = re.search(rf"^\s*{re.escape(DEFAULT_SITE)}\s+([0-9a-f]{{32}})\b", listed, re.MULTILINE)
    if installed is None:
        return None
    try:
        # Not for security: it's the checksum the package keeps
        now = hashlib.md5(file.read_bytes(), usedforsecurity=False).hexdigest()
    except OSError:
        return None
    return link if now == installed.group(1) else None


def _default_site_on_again(system: System) -> bool:
    """Turn the site nginx was installed with on again, when it was Mycodo that turned it off."""
    marker = system.path(NGINX_DEFAULT_OFF)
    if not marker.exists():
        return False
    link = system.path(NGINX) / "sites-enabled" / "default"
    with contextlib.suppress(OSError):
        if not link.is_symlink() and not link.exists() and system.path(DEFAULT_SITE).is_file():
            link.symlink_to(DEFAULT_SITE)
        marker.unlink()
        return True
    return False


def remove_site(system: System, say: Say) -> None:
    """Take Mycodo's site out of nginx, when it's there."""
    nginx = system.path(NGINX)
    found = False
    for file in (nginx / "sites-enabled" / SITE, nginx / "sites-available" / SITE, nginx / "conf.d" / f"{SITE}.conf"):
        if file.is_symlink() or file.exists():
            file.unlink()
            found = True
    if _default_site_on_again(system):
        say("Turning the site nginx was installed with on again")
        found = True
    if found:
        say("Removing nginx's site for the web interface")
        if system.run(["systemctl", "is-active", "--quiet", "nginx"], check=False).ok:
            system.run(["systemctl", "reload", "nginx"], check=False)


def address(system: System, https: int) -> str:
    """Where a browser finds the web interface."""
    return f"https://{system.hostname()}" + ("" if https == 443 else f":{https}") + "/"


def _shown(system: System, file: Path) -> str:
    return "/" + file.relative_to(system.root).as_posix()


def own_proxy_help() -> str:
    """What someone with a reverse proxy of their own puts in it."""
    return (
        "The web interface isn't put into nginx. In a site of your own, inside its server block:\n\n"
        f"{LOCATION}\n"
        "Turn HTTP/2 on in that site if you can (http2 on; or http2 on its listen line): a page that shows\n"
        "live values keeps a connection open, and without HTTP/2 a browser allows a site six.\n\n"
        f"The web server's socket is {WEB_SOCKET}. It can be opened by the {USER} user and by the group nginx "
        f"runs in (SocketGroup in {WEB_SOCKET_UNIT}): a web server that isn't nginx has to run in one of them."
    )
