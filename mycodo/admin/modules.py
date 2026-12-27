"""The service that runs the code Mycodo didn't bring: its two systemd units (see mycodo.isolation.host), its
user, and the user IDs its processes run as."""

from mycodo.admin.system import (
    CACHE,
    CURRENT,
    DATA,
    ETC,
    MODULES_FIRST_ID,
    MODULES_IDS,
    MODULES_SOCKET,
    MODULES_SOCKET_UNIT,
    MODULES_STATE,
    MODULES_UNIT,
    MODULES_USER,
    RUN,
    USER,
    AdminError,
    System,
)

# Changing users, ending their processes and giving folders away. Each copy gives all of them up first.
RIGHTS = "CAP_SETUID CAP_SETGID CAP_KILL CAP_CHOWN"
# IDs that mean "nobody" and "none" to the kernel: never a module's
NOBODY = (65534, 65535)

_SERVICE = f"""\
[Unit]
Description=Mycodo modules (runs users' own code, each apart from everything else)
Documentation=https://kizniche.github.io/Mycodo/
# However often it fails, it's started again when the daemon asks: the daemon waits longer each time
StartLimitIntervalSec=0
# Not ended, or kept from starting, by a shutdown of the system: the daemon needs it to set the users'
# Outputs to what they stop as, and is itself stopped by the shutdown. What's left of it ends with the system.
# It's ordered after nothing a shutdown stops, either: systemd starts nothing before what it's ordered after
# has stopped, and that's after the daemon has. So no After=sysinit.target here, and no StateDirectory=, which
# orders after systemd-remount-fs.service. It's only ever started by the daemon, which is ordered itself.
DefaultDependencies=no

[Service]
User={MODULES_USER}
Group={MODULES_USER}
ExecStart={CURRENT}/venv/bin/mycodo-modules
%FIRST_ID%# A folder for each device, which only that device's user ID can open. The installer makes it.
Environment=STATE_DIRECTORY={MODULES_STATE}
ReadWritePaths={MODULES_STATE}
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
# Its own, in memory, and small: a module that writes there can't fill the system's disk. The number of files
# has a limit too: without one it's hundreds of thousands, whatever the size, and each takes memory that no
# limit counts.
TemporaryFileSystem=/tmp:size=32M,nr_inodes=8k,mode=1777 /var/tmp:size=32M,nr_inodes=8k,mode=1777
TemporaryFileSystem=/dev/shm:size=32M,nr_inodes=8k,mode=1777
"""

# The daemon connects to it, and only the daemon may
_SOCKET = f"""\
[Unit]
Description=Mycodo modules (the socket the daemon connects to)
Documentation=https://kizniche.github.io/Mycodo/
# There until the system is off, as its service is
DefaultDependencies=no
After=sysinit.target
Before=sockets.target

[Socket]
ListenSequentialPacket={MODULES_SOCKET}
SocketUser={USER}
SocketMode=0600
RemoveOnStop=yes

[Install]
WantedBy=sockets.target
"""


def units(first_id: int = MODULES_FIRST_ID) -> dict[str, str]:
    """The text of the service's two unit files, by their names.

    :param first_id: the first of the user IDs its processes run as, when not the usual one
    """
    own = "" if first_id == MODULES_FIRST_ID else f"Environment=MYCODO_FIRST_ID={first_id}\n"
    return {MODULES_UNIT: _SERVICE.replace("%FIRST_ID%", own), MODULES_SOCKET_UNIT: _SOCKET}


def check_ids(system: System, first_id: int) -> None:
    """Raises AdminError when a user or group of the system has one of the IDs that modules' processes run
    as: such a process could read and end what's theirs."""
    last = first_id + MODULES_IDS - 1
    how = (
        "Choose others with --modules-first-id: the first of a range of "
        f"{MODULES_IDS} IDs that nothing on this system uses."
    )
    if any(first_id <= nobody <= last for nobody in NOBODY):
        raise AdminError(f"The user IDs {first_id} to {last} can't be the modules': {NOBODY[0]} is nobody's. {how}")
    taken = system.ids_taken(first_id, MODULES_IDS)
    if taken:
        more = f", and {len(taken) - 3} more" if len(taken) > 3 else ""
        raise AdminError(
            f"Users' modules run as the user IDs {first_id} to {last}, each as its own, and this system has "
            f"some of them in use: {', '.join(taken[:3])}{more}. {how}"
        )
