#!/bin/bash
# Refuse to upgrade: this version is Mycodo 9, a new install, not an upgrade.
#
# Mycodo 8.19 and older run this file from the version they downloaded, before changing
# anything: they download the master branch when upgrading to the development version
# (8.20 and later download 8.x). This changes nothing but the upgrade status, so the web
# interface shows the error and points to this log. Mycodo 9 doesn't upgrade with this file.
#
# Keep this file in every Mycodo 9 release: once 9.0.0 is out, 8.19 and older also run it
# when they upgrade to it as a new major version.

exec 2>&1

ROOT_LINK="/var/mycodo-root"

refuse_upgrade() {
  local current this version
  current=$( cd -P "${ROOT_LINK}" 2>/dev/null && pwd -P )
  this=$( cd "$( dirname "${BASH_SOURCE[0]}" )/../.." && pwd -P )

  if [ "${current}" == "${this}" ] ; then
    printf "Cannot perform upgrade to the Mycodo instance already installed. Halting upgrade.\n"
    exit 1
  fi

  version=$(sed -n "s/^MYCODO_VERSION = '\([^']*\)'.*/\1/p" "${current}/mycodo/config.py" 2>/dev/null)

  printf "\n#### Mycodo 9 is a new install, not an upgrade ####\n\n"
  printf "The downloaded version is Mycodo 9 (the master branch on GitHub is now Mycodo 9).\n"
  printf "It can't be installed over Mycodo 8 or older.\n"
  printf "Nothing was changed: Mycodo%s is still installed and running.\n\n" "${version:+ ${version}}"
  printf "To upgrade to the newest Mycodo 8 release instead:\n"
  printf "  1. If FORCE_UPGRADE_MASTER = True in %s/mycodo/config.py, set it to False.\n" "${current:-/opt/Mycodo}"
  printf "  2. Delete %s/.upgrade (the Upgrade page shows an error until then).\n" "${current:-/opt/Mycodo}"
  printf "  3. Run: sudo service mycodoflask restart\n"
  printf "  4. Upgrade from the Upgrade page.\n"

  # Upgrade status read by the web interface: 0 = idle, 1 = running, 2 = error
  if [ -n "${current}" ] && [ -d "${current}" ] ; then
    echo 2 > "${current}/.upgrade"
  fi

  # 8.20 and later download to Mycodo-upgrade next to the install, which isn't cleared at boot
  if [ "$(basename "${this}")" == "Mycodo-upgrade" ] ; then
    rm -rf "${this}"
  fi

  exit 1
}

# Refuse, unless the tests source this file
if [ "${BASH_SOURCE[0]}" == "${0}" ]; then
  refuse_upgrade
fi
