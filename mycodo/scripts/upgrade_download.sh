#!/bin/bash
# Downloads the version of Mycodo to upgrade to

exec 2>&1

UPGRADE_TYPE=$1
UPGRADE_MAJ_VERSION=$2

if [ "$EUID" -ne 0 ] ; then
  printf "Must be run as root.\n"
  exit 1
fi

INSTALL_DIRECTORY=$( cd "$( dirname "${BASH_SOURCE[0]}" )/../../.." && pwd -P )
cd "${INSTALL_DIRECTORY}" || return

runDownloadMycodo() {
  INSTALL_DIRECTORY=$( cd -P /var/mycodo-root/.. && pwd -P )
  echo '1' > "${INSTALL_DIRECTORY}"/Mycodo/.upgrade

  function error_found {
    echo '2' > "${INSTALL_DIRECTORY}"/Mycodo/.upgrade
    printf "\n\n"
    printf "#### ERROR ####\n"
    printf "There was an error detected during the upgrade. Please review the log at /var/log/mycodo/mycodoupgrade.log"
    exit 1
  }
  
  CURRENT_VERSION=$("${INSTALL_DIRECTORY}"/Mycodo/env/bin/python3 "${INSTALL_DIRECTORY}"/Mycodo/mycodo/utils/github_release_info.py -c 2>&1)

  RELEASE_WIPE=false

  if [ "$UPGRADE_TYPE" == "upgrade-release-major" ] || [ "$UPGRADE_TYPE" == "upgrade-release-wipe" ] ; then

    if [ -n "$UPGRADE_MAJ_VERSION" ]; then

      UPDATE_VERSION=$("${INSTALL_DIRECTORY}"/Mycodo/env/bin/python3 "${INSTALL_DIRECTORY}"/Mycodo/mycodo/utils/github_release_info.py -m "$UPGRADE_MAJ_VERSION" -v 2>&1)
      UPDATE_URL=$("${INSTALL_DIRECTORY}"/Mycodo/env/bin/python3 "${INSTALL_DIRECTORY}"/Mycodo/mycodo/utils/github_release_info.py -m "$UPGRADE_MAJ_VERSION" 2>&1)

      if [ "${CURRENT_VERSION}" == "${UPDATE_VERSION}" ] ; then
        printf "\n\nUnable to upgrade. You currently have the latest release installed.\n"
        error_found
      else
        printf "\n\nInstalled version: %s\n" "${CURRENT_VERSION}"
        printf "Latest version: %s\n" "${UPDATE_VERSION}"
      fi

      if [ "$UPGRADE_TYPE" == "upgrade-release-wipe" ] ; then
        RELEASE_WIPE=true
      fi

    fi

  elif [ "$UPGRADE_TYPE" == "force-upgrade-master" ]; then

    # If this script is executed with the 'force-upgrade-master' argument,
    # an upgrade will be performed with the latest git commit from the repo's
    # development branch (UPGRADE_BRANCH in config.py) instead of the release
    # version: master until 8.20.0, then 8.x, since master becomes Mycodo 9

    UPGRADE_BRANCH=$("${INSTALL_DIRECTORY}"/Mycodo/env/bin/python3 "${INSTALL_DIRECTORY}"/Mycodo/mycodo/utils/github_release_info.py -b 2>&1)
    if ! [[ "${UPGRADE_BRANCH}" =~ ^[A-Za-z0-9._-]+$ ]] ; then
      printf "\n\nUnable to upgrade. Could not read the branch to upgrade from: %s\n" "${UPGRADE_BRANCH}"
      error_found
    fi

    UPDATE_VERSION="${UPGRADE_BRANCH}"
    printf "\n\nUpgrade script executed with the 'force-upgrade-master' argument. Upgrading from github repo branch %s.\n" "${UPGRADE_BRANCH}"
    UPDATE_URL="https://github.com/kizniche/Mycodo/archive/${UPGRADE_BRANCH}.tar.gz"

  fi

  # On the filesystem of /opt, not /tmp (in RAM on some systems, cleared at boot): moving the
  # new version into place is then a rename, and the free-space check covers it
  MYCODO_NEW_TMP_DIR="${INSTALL_DIRECTORY}/Mycodo-upgrade"
  TARBALL_FILE="mycodo-${UPDATE_VERSION}"

  if [ "${UPDATE_URL}" == "None" ] ; then
    printf "\nUnable to upgrade. The URL for a tar.gz archive of the latest release was not able to be obtained.\n"
    error_found
  fi

  printf "\n#### Beginning Upgrade: Stage 1 of 3 ####\n\n"
  TIMER_START_stage_one=$SECONDS

  printf "Downloading latest Mycodo version %s to %s/%s.tar.gz..." "${UPDATE_VERSION}" "${INSTALL_DIRECTORY}" "${TARBALL_FILE}"
  if ! wget --quiet --tries=5 --timeout=60 -O "${INSTALL_DIRECTORY}"/"${TARBALL_FILE}".tar.gz "${UPDATE_URL}" ; then
    printf "Failed: Error while trying to wget new version.\n"
    printf "File requested: %s -> %s/%s.tar.gz\n" "${UPDATE_URL}" "${INSTALL_DIRECTORY}" "${TARBALL_FILE}"
    error_found
  fi
  printf "Done.\n"

  printf "Checking the downloaded file..."
  if ! gzip -t "${INSTALL_DIRECTORY}"/"${TARBALL_FILE}".tar.gz || ! tar -tzf "${INSTALL_DIRECTORY}"/"${TARBALL_FILE}".tar.gz > /dev/null ; then
    printf "Failed: The download is incomplete or damaged. Nothing was changed. Try the upgrade again.\n"
    rm -f "${INSTALL_DIRECTORY}"/"${TARBALL_FILE}".tar.gz
    error_found
  fi
  printf "Done.\n"

  if [ -d "${MYCODO_NEW_TMP_DIR}" ] ; then
    printf "The tmp directory %s already exists. Removing..." "${MYCODO_NEW_TMP_DIR}"
    if ! rm -rf "${MYCODO_NEW_TMP_DIR}" ; then
      printf "Failed: Error while trying to delete tmp directory %s.\n" "${MYCODO_NEW_TMP_DIR}"
      error_found
    fi
    printf "Done.\n"
  fi

  printf "Creating %s..." "${MYCODO_NEW_TMP_DIR}"
  if ! mkdir "${MYCODO_NEW_TMP_DIR}" ; then
    printf "Failed: Error while trying to create %s.\n" "${MYCODO_NEW_TMP_DIR}"
    error_found
  fi
  printf "Done.\n"

  printf "Extracting %s/%s.tar.gz to %s..." "${INSTALL_DIRECTORY}" "${TARBALL_FILE}" "${MYCODO_NEW_TMP_DIR}"
  if ! tar xzf "${INSTALL_DIRECTORY}"/"${TARBALL_FILE}".tar.gz -C "${MYCODO_NEW_TMP_DIR}" --strip-components=1 ; then
    printf "Failed: Error while trying to extract files from %s/%s.tar.gz to %s.\n" "${INSTALL_DIRECTORY}" "${TARBALL_FILE}" "${MYCODO_NEW_TMP_DIR}"
    error_found
  else
    if [ "$UPGRADE_TYPE" == "force-upgrade-master" ]; then
      # GitHub stores the commit in the archive's pax header. Empty if not found.
      python3 -I -c 'import re, sys, tarfile
commit = tarfile.open(sys.argv[1]).pax_headers.get("comment", "")
print(commit if re.fullmatch("[0-9a-f]{40}", commit) else "")' \
        "${INSTALL_DIRECTORY}"/"${TARBALL_FILE}".tar.gz > "${MYCODO_NEW_TMP_DIR}"/.master 2>/dev/null
      touch "${MYCODO_NEW_TMP_DIR}"/.master
    fi
  fi
  printf "Done.\n"

  printf "Removing %s/%s.tar.gz..." "${INSTALL_DIRECTORY}" "${TARBALL_FILE}"
  if ! rm -rf "${INSTALL_DIRECTORY}"/"${TARBALL_FILE}".tar.gz ; then
    printf "Failed: Error while removing %s/%s.tar.gz.\n" "${INSTALL_DIRECTORY}" "${TARBALL_FILE}"
  fi
  printf "Done.\n"

  printf "\n#### Completed Upgrade Stage 1 of 3 in %s seconds ####\n" "$((SECONDS - TIMER_START_stage_one))"

  exec /bin/bash "${MYCODO_NEW_TMP_DIR}"/mycodo/scripts/upgrade_install.sh $RELEASE_WIPE
}

runDownloadMycodo "$UPGRADE_TYPE" "$UPGRADE_MAJ_VERSION"
