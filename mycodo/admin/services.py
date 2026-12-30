"""The unit files of the two services that look after the installation itself: the one that updates Mycodo, and the
one that undoes an update that was cut off."""

from mycodo.admin.system import (
    ADMIN_CACHE,
    CURRENT,
    DAEMON_UNIT,
    MODULES_SOCKET_UNIT,
    NOTE,
    RECOVER_UNIT,
    UNDOER,
    UPDATE_SOCKET,
    UPDATE_SOCKET_UNIT,
    UPDATE_UNIT,
    USER,
    WEB_SOCKET_UNIT,
    WEB_UNIT,
)

RECOVER_SERVICE = f"""\
[Unit]
Description=Mycodo: undo an update that was cut off
Documentation=https://kizniche.github.io/Mycodo/
# Before anything of Mycodo's starts, its sockets too. Those are there before the usual services are, so it's
# ordered by itself.
DefaultDependencies=no
After=sysinit.target
Before={MODULES_SOCKET_UNIT} {DAEMON_UNIT} {WEB_SOCKET_UNIT} {WEB_UNIT} {UPDATE_SOCKET_UNIT} shutdown.target
Conflicts=shutdown.target
ConditionPathExists={NOTE}

[Service]
Type=oneshot
# The newer one of the two releases: the older one may not know how
ExecStart={UNDOER}/venv/bin/mycodo-admin recover --at-boot
TimeoutStartSec=300

[Install]
WantedBy=multi-user.target
"""

UPDATE_SERVICE = f"""\
[Unit]
Description=Mycodo updates (looks for a newer version, and installs it when an Admin asks for it)
Documentation=https://kizniche.github.io/Mycodo/
After=network.target {RECOVER_UNIT}

[Service]
# As root: it installs. What it can be asked is in mycodo.admin.update, and it's nothing but to look, to update to
# a commit that it checks itself, and to go back. It ends by itself when nobody asks anything.
ExecStart={CURRENT}/venv/bin/mycodo-admin update --serve
# When this service was killed in the middle of an update, the newer one of the two releases undoes that first: the
# one that runs now may not know how, or not have this service at all
ExecStartPre=-/bin/sh -c 'test ! -e {NOTE} || exec {UNDOER}/venv/bin/mycodo-admin recover'
TimeoutStartSec=300
Restart=on-failure
RestartSec=5
# The install that it runs is told to stop by it, and gets the time to put the release before back
KillMode=mixed
TimeoutStopSec=300
Environment=HOME={ADMIN_CACHE}
# What it changes is Mycodo's own, wherever that is on the system, and nobody's files
ProtectHome=yes
PrivateTmp=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectClock=yes
LockPersonality=yes
"""

# Only the mycodo user may ask, which the web server runs as
UPDATE_SOCKET_TEXT = f"""\
[Unit]
Description=Mycodo updates (the socket the web interface asks on)
Documentation=https://kizniche.github.io/Mycodo/

[Socket]
ListenStream={UPDATE_SOCKET}
SocketUser={USER}
SocketGroup={USER}
SocketMode=0600
DirectoryMode=0755
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
"""

UNITS_TEXTS = {
    RECOVER_UNIT: RECOVER_SERVICE,
    UPDATE_UNIT: UPDATE_SERVICE,
    UPDATE_SOCKET_UNIT: UPDATE_SOCKET_TEXT,
}
