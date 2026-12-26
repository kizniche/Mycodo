"""The service that runs the code Mycodo didn't bring: its two systemd units (see mycodo.isolation.host)."""

from mycodo.admin.system import CACHE, CURRENT, DATA, ETC, RUN, USER
from mycodo.isolation.service import SOCKET as MODULES_SOCKET

MODULES_UNIT, MODULES_SOCKET_UNIT = "mycodo-modules.service", "mycodo-modules.socket"
# Its user, which can't read or change anything of Mycodo's
MODULES_USER = "mycodo-modules"
# Changing users, ending their processes and giving folders away. Each copy gives all of them up first.
RIGHTS = "CAP_SETUID CAP_SETGID CAP_KILL CAP_CHOWN"

MODULES_SERVICE = f"""\
[Unit]
Description=Mycodo modules (runs users' own code, each apart from everything else)
Documentation=https://kizniche.github.io/Mycodo/
# However often it fails, it's started again when the daemon asks: the daemon waits longer each time
StartLimitIntervalSec=0

[Service]
User={MODULES_USER}
Group={MODULES_USER}
ExecStart={CURRENT}/venv/bin/mycodo-modules
# A folder for each device, which only that device's user ID can open
StateDirectory=mycodo-modules
StateDirectoryMode=0711
UMask=0077
AmbientCapabilities={RIGHTS}
CapabilityBoundingSet={RIGHTS}
# It makes a group for each of its copies, to end one with everything it started
Delegate=pids cpu
KillMode=control-group
# All of it at once: a module that doesn't listen to being asked would go on without the daemon
KillSignal=SIGKILL
SuccessExitStatus=SIGKILL
# Less of the processor than the daemon and the web server when there isn't enough for all
CPUWeight=50
# If the memory runs out, a module goes before Mycodo does, and only that one
OOMScoreAdjust=300
OOMPolicy=continue
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
# Each sees its own processes only
ProtectProc=invisible
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectKernelTunables=yes
ProtectClock=yes
ProtectHostname=yes
LockPersonality=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
# System V's shared memory, semaphores and queues: no limit counts them, and they'd stay after the module
PrivateIPC=yes
SystemCallFilter=~shmget semget msgget
SystemCallErrorNumber=EPERM
InaccessiblePaths=-{ETC} -{DATA} -{RUN} -{CACHE} -/var/backups/mycodo
# Its own, in memory, and small: a module that writes there can't fill the system's disk
TemporaryFileSystem=/tmp:size=32M,mode=1777 /var/tmp:size=32M,mode=1777 /dev/shm:size=32M,mode=1777
"""

# The daemon connects to it, and only the daemon may
MODULES_SOCKET_TEXT = f"""\
[Unit]
Description=Mycodo modules (the socket the daemon connects to)
Documentation=https://kizniche.github.io/Mycodo/

[Socket]
ListenSequentialPacket={MODULES_SOCKET}
SocketUser={USER}
SocketMode=0600
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
"""
