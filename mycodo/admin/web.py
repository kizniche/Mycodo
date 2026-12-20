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


def set_up_site(system: System, http: int, https: int, check: bool, say: Say) -> None:
    """Put Mycodo's site into nginx and have nginx take it up.

    A site nginx refuses, or that doesn't answer afterwards, is taken out again: nginx is left
    serving what it served before.

    :param check: ask the web interface through nginx afterwards. Not when it isn't started.
    """
    certificate(system, say)
    file, link = site_files(system)
    text = site_text(system, http, https)
    before = file.read_text(encoding="utf-8") if file.exists() else None
    linked = link is None or link.is_symlink()
    active = system.run(["systemctl", "is-active", "--quiet", "nginx"], check=False).ok
    at_boot = system.run(["systemctl", "is-enabled", "--quiet", "nginx"], check=False).ok
    if before == text and linked and active:
        if check:
            _answers(system, https, say)
        return
    say(f"Writing nginx's site for the web interface: {_shown(system, file)}")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    if link is not None and not link.is_symlink():
        link.unlink(missing_ok=True)
        link.symlink_to(f"/{file.relative_to(system.root).as_posix()}")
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


def remove_site(system: System, say: Say) -> None:
    """Take Mycodo's site out of nginx, when it's there."""
    nginx = system.path(NGINX)
    found = False
    for file in (nginx / "sites-enabled" / SITE, nginx / "sites-available" / SITE, nginx / "conf.d" / f"{SITE}.conf"):
        if file.is_symlink() or file.exists():
            file.unlink()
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
