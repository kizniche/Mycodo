#!/bin/bash
# Upgrade from a previous release to this current release.
# Run by upgrade_download.sh from the newly downloaded release (stages 2 and 3 of 3).
#
# If stage 3 fails, the previous version is restored from the backup made in
# stage 2, and the upgrade status is set to error so the web interface shows it.

exec 2>&1

RELEASE_WIPE=$1

MIN_PYTHON_VERSION="3.11"
INSTALL_PATH="/opt/Mycodo"
STATUS_FILE="${INSTALL_PATH}/.upgrade"
BACKUP_PATH="/var/Mycodo-backups"
FREE_SPACE_MARGIN_MB=200
# The web interface ports file (same as upgrade_commands.sh)
NGINX_PORTS_FILE="${MYCODO_NGINX_PORTS_FILE:-/etc/nginx/mycodoflask_ports.conf}"

if [ "$EUID" -ne 0 ] ; then
  printf "Must be run as root.\n"
  exit 1
fi

# An upgrade started from the web interface runs inside the web server's service,
# and systemd would stop it when stage 3 restarts that service. Continue in a
# service of its own, which writes the same upgrade logs.
if [ -z "${MYCODO_UPGRADE_DETACHED}" ] && grep -q "mycodoflask.service" /proc/self/cgroup 2>/dev/null && command -v systemd-run > /dev/null 2>&1 ; then
  if systemctl is-active --quiet mycodo-upgrade ; then
    printf "Another upgrade is already running. Halting this one.\n"
    exit 1
  fi
  printf "Continuing the upgrade in the mycodo-upgrade service.\n"
  if systemd-run --unit=mycodo-upgrade --collect --quiet \
      --setenv=MYCODO_UPGRADE_DETACHED=1 \
      /bin/bash -c '/bin/bash "$0" "$@" 2>&1 | ts "[%Y-%m-%d %H:%M:%S]" | tee -a /var/log/mycodo/mycodoupgrade.log /tmp/mycodoupgrade.log > /dev/null' \
      "$(readlink -f "${BASH_SOURCE[0]}")" "$@" ; then
    exit 0
  fi
  printf "Could not start the mycodo-upgrade service. Continuing here.\n"
fi

# Upgrade status read by the web interface: 0 = idle, 1 = running, 2 = error
set_status() {
  if [ -d "${INSTALL_PATH}" ]; then
    echo "$1" > "${STATUS_FILE}"
  fi
}

# Data folders that go from the previous version to the new one (camera images, usage reports)
DATA_PATHS=(output_usage_reports cameras)

# Move the data folders from one install to another, never over an existing one. Both
# installs are on persistent storage. The download folder isn't: it's in /tmp, which is
# cleared at boot (or kept in RAM), so the data never goes there.
move_data() {
  local from="$1" to="$2" each_path
  for each_path in "${DATA_PATHS[@]}" ; do
    if [ ! -e "${from}/${each_path}" ] ; then
      continue
    elif [ -e "${to}/${each_path}" ] ; then
      printf "Not moving %s: %s already has one. It's still in %s.\n" "${each_path}" "${to}" "${from}"
    else
      printf "Moving %s to %s..." "${each_path}" "${to}"
      if mv "${from}/${each_path}" "${to}/" ; then
        printf "Done.\n"
      else
        printf "Failed: It's still in %s.\n" "${from}"
      fi
    fi
  done
}

# Templates the web interface generates for each install: the page layout and the parts of the
# dashboard widgets. A release doesn't have them. The web interface that's running keeps
# rendering pages until stage 3 restarts it, from the new version's files once those are in
# place, so it needs them there. Stage 3 and that restart generate them again.
GENERATED_TEMPLATES=(layout.html user_templates)
copy_generated_templates() {
  local from="$1/mycodo/mycodo_flask/templates" to="$2/mycodo/mycodo_flask/templates" each
  for each in "${GENERATED_TEMPLATES[@]}"; do
    if [ ! -e "${from}/${each}" ] ; then
      continue
    fi
    printf "Copying the web interface's %s..." "${each}"
    if cp -a "${from}/${each}" "${to}/" ; then
      printf "Done.\n"
    else
      printf "Failed: Pages may show an error until the upgrade finishes.\n"
    fi
  done
}

# Stage the new version on the filesystem of /opt. Versions before 8.20 download it to /tmp,
# which can be in RAM (Trixie) and is cleared at boot: the virtualenv copy could fill it,
# and moving the new version into place would be a slow copy instead of a rename, after
# the current version was already moved to the backup folder.
stage_on_opt() {
  if [ "$(basename "${THIS_MYCODO_DIRECTORY}")" == "Mycodo-upgrade" ] ; then
    STAGING_ON_OPT="${THIS_MYCODO_DIRECTORY}"  # downloaded there (8.20 and later)
    return
  fi
  if [ "$(stat -c %d "${THIS_MYCODO_DIRECTORY}")" == "$(stat -c %d "${CURRENT_MYCODO_INSTALL_DIRECTORY}")" ] ; then
    return  # already on the same filesystem: moving it into place is a rename
  fi
  local staging="${CURRENT_MYCODO_INSTALL_DIRECTORY}/Mycodo-upgrade"
  rm -rf "${staging}"
  printf "Moving the downloaded version from %s to %s..." "${THIS_MYCODO_DIRECTORY}" "${staging}"
  if ! mv "${THIS_MYCODO_DIRECTORY}" "${staging}" ; then
    printf "Failed: Error while trying to move it.\n"
    rm -rf "${staging}"
    error_found
  fi
  printf "Done.\n"
  THIS_MYCODO_DIRECTORY="${staging}"
  STAGING_ON_OPT="${staging}"
}

error_found() {
  set_status 2
  # The new version wasn't installed: remove its staging folder on /opt, which isn't cleared at boot
  if [ -n "${STAGING_ON_OPT}" ] && [ -d "${STAGING_ON_OPT}" ] ; then
    rm -rf "${STAGING_ON_OPT}"
  fi
  # The upgrade stopped the daemon, and the previous version is still installed: start it again
  if [ -n "${DAEMON_STOPPED}" ] ; then
    printf "\nStarting the Mycodo daemon again..."
    if service mycodo start ; then
      printf "Done.\n"
    else
      printf "Failed: Restart it with [Gear Icon] -> Restart Backend.\n"
    fi
  fi
  printf "\n\n"
  printf "#### ERROR ####\n"
  printf "There was an error detected during the upgrade. Please review the log at /var/log/mycodo/mycodoupgrade.log\n"
  exit 1
}

# Put the previous version back after a failed stage 3
rollback() {
  printf "\n#### Upgrade failed. Restoring Mycodo %s ####\n\n" "${CURRENT_VERSION}"

  service mycodo stop
  service mycodoflask stop

  FAILED_DIR="${BACKUP_PATH}/Mycodo-failed-upgrade-${NOW}-${THIS_VERSION}"
  printf "Moving the failed upgrade from %s to %s..." "${INSTALL_PATH}" "${FAILED_DIR}"
  if ! mv "${INSTALL_PATH}" "${FAILED_DIR}" ; then
    printf "Failed: Could not move the failed upgrade. The previous version is still in %s.\n" "${BACKUP_DIR}"
    error_found
  fi
  printf "Done.\n"

  printf "Restoring the previous version from %s to %s..." "${BACKUP_DIR}" "${INSTALL_PATH}"
  if ! mv "${BACKUP_DIR}" "${INSTALL_PATH}" ; then
    printf "Failed: Could not restore the previous version from %s.\n" "${BACKUP_DIR}"
    error_found
  fi
  printf "Done.\n"
  move_data "${FAILED_DIR}" "${INSTALL_PATH}"

  # The previous version doesn't use a ports file this upgrade created
  if [ -n "${NGINX_PORTS_CREATED}" ] ; then
    rm -f "${NGINX_PORTS_FILE}"
  fi

  # Put the service files and web server configuration back to the previous version's
  RESTORE_CMD=(/bin/bash "${INSTALL_PATH}/mycodo/scripts/upgrade_commands.sh")
  "${RESTORE_CMD[@]}" update-mycodo-startup-script
  "${RESTORE_CMD[@]}" web-server-update
  "${RESTORE_CMD[@]}" restart-daemon
  "${RESTORE_CMD[@]}" web-server-restart

  printf "\n#### Mycodo %s was restored. The failed upgrade was kept in %s ####\n" "${CURRENT_VERSION}" "${FAILED_DIR}"
  printf "Note: apt packages updated during the upgrade were not rolled back.\n"
  error_found
}

runSelfUpgrade() {
  printf "\n#### Beginning Upgrade Stage 2 of 3 ####\n\n"
  TIMER_START_stage_two=$SECONDS

  printf "RELEASE_WIPE = %s\n" "$RELEASE_WIPE"

  CURRENT_MYCODO_DIRECTORY=$( cd -P /var/mycodo-root && pwd -P )
  CURRENT_MYCODO_INSTALL_DIRECTORY=$( cd -P /var/mycodo-root/.. && pwd -P )
  THIS_MYCODO_DIRECTORY=$( cd "$( dirname "${BASH_SOURCE[0]}" )/../.." && pwd -P )
  NOW=$(date +"%Y-%m-%d_%H-%M-%S")

  if [ "$CURRENT_MYCODO_DIRECTORY" == "$THIS_MYCODO_DIRECTORY" ] ; then
    printf "Cannot perform upgrade to the Mycodo instance already installed. Halting upgrade.\n"
    exit 1
  fi

  # Downloaded to /opt/Mycodo-upgrade (8.20 and later): a failed pre-upgrade check removes it too
  if [ "$(basename "${THIS_MYCODO_DIRECTORY}")" == "Mycodo-upgrade" ] ; then
    STAGING_ON_OPT="${THIS_MYCODO_DIRECTORY}"
  fi

  if [ -d "${CURRENT_MYCODO_DIRECTORY}" ] ; then
    printf "Found currently-installed version of Mycodo. Checking version...\n"
    CURRENT_VERSION=$("${CURRENT_MYCODO_INSTALL_DIRECTORY}"/Mycodo/env/bin/python3 "${CURRENT_MYCODO_INSTALL_DIRECTORY}"/Mycodo/mycodo/utils/github_release_info.py -c 2>&1)
    MAJOR=$(echo "$CURRENT_VERSION" | cut -d. -f1)
    MINOR=$(echo "$CURRENT_VERSION" | cut -d. -f2)
    REVISION=$(echo "$CURRENT_VERSION" | cut -d. -f3)
    if [ -z "$MAJOR" ] || [ -z "$MINOR" ] || [ -z "$REVISION" ] ; then
      printf "Could not determine Mycodo version\n"
      exit 1
    else
      printf "Mycodo version found installed: %s.%s.%s\n" "${MAJOR}" "${MINOR}" "${REVISION}"
    fi
  else
    printf "Could not find a current version of Mycodo installed. Check the symlink /var/mycodo-root that is supposed to point to the install directory"
    exit 1
  fi

  THIS_VERSION=$("${CURRENT_MYCODO_DIRECTORY}"/env/bin/python3 "${THIS_MYCODO_DIRECTORY}"/mycodo/utils/github_release_info.py -c 2>&1)

  ################################
  # Begin tests prior to upgrade #
  ################################

  printf "\n#### Beginning pre-upgrade checks ####\n\n"

  printf "Checking Python version...\n"
  if hash python3 2>/dev/null; then
    if ! python3 "${CURRENT_MYCODO_DIRECTORY}"/mycodo/scripts/upgrade_check.py --min_python_version "${MIN_PYTHON_VERSION}"; then
      printf "Error: Mycodo %s requires Python %s or newer, and this system has %s.\n" \
        "${THIS_VERSION}" "${MIN_PYTHON_VERSION}" "$(python3 --version 2>&1)"
      printf "Nothing was changed. Stay on your current version, or upgrade the operating system to one with Python %s or newer.\n" "${MIN_PYTHON_VERSION}"
      error_found
    else
      printf "Python >= %s found. Continuing with the upgrade.\n" "${MIN_PYTHON_VERSION}"
    fi
  else
    printf "\nError: python3 binary required in PATH to proceed with the upgrade.\n"
    error_found
  fi

  # The previous version's virtualenv is copied (not moved), so the backup stays runnable
  printf "Checking free disk space...\n"
  ENV_SIZE_MB=$(du -sm "${CURRENT_MYCODO_DIRECTORY}"/env 2>/dev/null | cut -f1)
  NEW_SIZE_MB=$(du -sm "${THIS_MYCODO_DIRECTORY}" 2>/dev/null | cut -f1)
  NEEDED_MB=$(( ${ENV_SIZE_MB:-0} + ${NEW_SIZE_MB:-0} + FREE_SPACE_MARGIN_MB ))
  FREE_MB=$(df -Pm "${CURRENT_MYCODO_INSTALL_DIRECTORY}" | awk 'NR==2 {print $4}')
  if [ -z "${FREE_MB}" ] || [ "${FREE_MB}" -lt "${NEEDED_MB}" ] ; then
    printf "Error: The upgrade needs about %s MB of free disk space, but only %s MB is available.\n" "${NEEDED_MB}" "${FREE_MB}"
    printf "Nothing was changed. Free up space (for example by deleting old backups in %s) and try again.\n" "${BACKUP_PATH}"
    error_found
  fi
  printf "%s MB free, about %s MB needed. Continuing with the upgrade.\n" "${FREE_MB}" "${NEEDED_MB}"

  stage_on_opt

  # If upgrading from version 7, upgrade without wiping database
  if [[ "$MAJOR" == 7 ]] && [[ "$RELEASE_WIPE" = true ]]; then
    printf "Your system was found to have Python >= 3.6 installed. Proceeding with upgrade without wiping database.\n"
    RELEASE_WIPE=false
  fi

  printf "All pre-upgrade checks passed. Proceeding with upgrade.\n\n"

  ##############################
  # End tests prior to upgrade #
  ##############################

  printf "Upgrading Mycodo to version %s\n\n" "$THIS_VERSION"

  # Download first: if a download fails, nothing has been changed or stopped yet
  if ! /bin/bash "${THIS_MYCODO_DIRECTORY}"/mycodo/scripts/upgrade_commands.sh fetch-upgrade-files "${CURRENT_MYCODO_DIRECTORY}"/env/bin/python ; then
    printf "\nNothing was changed: Mycodo %s is still installed and running. Check the network connection and try the upgrade again.\n" "${CURRENT_VERSION}"
    error_found
  fi

  printf "Stopping the Mycodo daemon..."
  if ! service mycodo stop ; then
    printf "Error: Unable to stop the daemon. Continuing anyway...\n"
  fi
  printf "Done.\n"
  # Until the new version is moved in, error_found starts the daemon again
  DAEMON_STOPPED=1

  if [ -d "${CURRENT_MYCODO_DIRECTORY}"/env ] ; then
    printf "Copying env directory..."
    if ! cp -a "${CURRENT_MYCODO_DIRECTORY}"/env "${THIS_MYCODO_DIRECTORY}" ; then
      printf "Failed: Error while trying to copy env directory.\n"
      error_found
    fi
    printf "Done.\n"
  fi

  printf "Copying databases..."
  if ! /bin/bash "${THIS_MYCODO_DIRECTORY}"/mycodo/scripts/upgrade_commands.sh copy-databases "${CURRENT_MYCODO_DIRECTORY}"/databases "${THIS_MYCODO_DIRECTORY}"/databases ; then
    printf "Failed: Error while trying to copy databases."
    error_found
  fi
  printf "Done.\n"

  if [ -f "${CURRENT_MYCODO_DIRECTORY}"/mycodo/config_override.py ] ; then
    printf "Copying config_override.py..."
    if ! cp "${CURRENT_MYCODO_DIRECTORY}"/mycodo/config_override.py "${THIS_MYCODO_DIRECTORY}"/mycodo/ ; then
      printf "Failed: Error while trying to copy config_override.py."
    fi
    printf "Done.\n"
  fi

  printf "Copying flask_secret_key..."
  if ! cp "${CURRENT_MYCODO_DIRECTORY}"/databases/flask_secret_key "${THIS_MYCODO_DIRECTORY}"/databases ; then
    printf "Failed: Error while trying to copy flask_secret_key."
  fi
  printf "Done.\n"

  if [ -d "${CURRENT_MYCODO_DIRECTORY}"/mycodo/mycodo_flask/ssl_certs ] ; then
    printf "Copying SSL certificates..."
    if ! cp -R "${CURRENT_MYCODO_DIRECTORY}"/mycodo/mycodo_flask/ssl_certs "${THIS_MYCODO_DIRECTORY}"/mycodo/mycodo_flask/ssl_certs ; then
      printf "Failed: Error while trying to copy SSL certificates."
      error_found
    fi
    printf "Done.\n"
  fi

  # TODO: Remove in next major release
  if [ -d "${CURRENT_MYCODO_DIRECTORY}"/mycodo/controllers/custom_controllers ] ; then
    copy_py_files mycodo/controllers/custom_controllers mycodo/functions/custom_functions
  fi

  # User module and code directories: copy the .py files
  for each_dir in \
      mycodo/functions/custom_functions \
      mycodo/actions/custom_actions \
      mycodo/inputs/custom_inputs \
      mycodo/outputs/custom_outputs \
      mycodo/widgets/custom_widgets \
      mycodo/user_python_code ; do
    if [ -d "${CURRENT_MYCODO_DIRECTORY}/${each_dir}" ] ; then
      copy_py_files "${each_dir}" "${each_dir}"
    fi
  done

  # User file directories: copy the whole directory
  for each_dir in \
      mycodo/note_attachments \
      mycodo/mycodo_flask/static/js/user_js \
      mycodo/mycodo_flask/static/css/user_css \
      mycodo/mycodo_flask/static/fonts/user_fonts \
      mycodo/user_scripts ; do
    if [ -d "${CURRENT_MYCODO_DIRECTORY}/${each_dir}" ] ; then
      printf "Copying %s..." "${each_dir}"
      if ! cp -r "${CURRENT_MYCODO_DIRECTORY}/${each_dir}" "${THIS_MYCODO_DIRECTORY}/$(dirname "${each_dir}")/" ; then
        printf "Failed: Error while trying to copy %s\n" "${each_dir}"
        error_found
      fi
      printf "Done.\n"
    fi
  done

  # Login sessions, so users stay logged in when the web server restarts
  if [ -d "${CURRENT_MYCODO_DIRECTORY}"/mycodo/flask_session ] ; then
    printf "Copying login sessions..."
    if ! cp -a "${CURRENT_MYCODO_DIRECTORY}"/mycodo/flask_session "${THIS_MYCODO_DIRECTORY}"/mycodo/ ; then
      printf "Failed: Users will need to log in again.\n"
    fi
    printf "Done.\n"
  fi

  # For the web interface that keeps running until stage 3 restarts it
  copy_generated_templates "${CURRENT_MYCODO_DIRECTORY}" "${THIS_MYCODO_DIRECTORY}"

  # The upgrade status file goes with the new version. The data folders don't go into the
  # download folder: they move from the previous version after the swap (move_data).
  if [ -e "${CURRENT_MYCODO_DIRECTORY}/.upgrade" ] ; then
    printf "Moving .upgrade..."
    if mv "${CURRENT_MYCODO_DIRECTORY}/.upgrade" "${THIS_MYCODO_DIRECTORY}" ; then
      printf "Done.\n"
    else
      printf "Failed: Error while trying to move .upgrade.\n"
    fi
  fi

  if [ ! -d "${BACKUP_PATH}" ] ; then
    mkdir "${BACKUP_PATH}"
  fi

  BACKUP_DIR="${BACKUP_PATH}/Mycodo-backup-${NOW}-${CURRENT_VERSION}"

  printf "Moving current Mycodo install from %s to %s..." "${CURRENT_MYCODO_DIRECTORY}" "${BACKUP_DIR}"
  if ! mv "${CURRENT_MYCODO_DIRECTORY}" "${BACKUP_DIR}" ; then
    printf "Failed: Error while trying to move old Mycodo install from %s to %s.\n" "${CURRENT_MYCODO_DIRECTORY}" "${BACKUP_DIR}"
    error_found
  fi
  printf "Done.\n"

  mkdir -p /opt

  printf "Moving downloaded Mycodo version from %s to %s..." "${THIS_MYCODO_DIRECTORY}" "${INSTALL_PATH}"
  if ! mv "${THIS_MYCODO_DIRECTORY}" "${INSTALL_PATH}" ; then
    printf "Failed: Error while trying to move new Mycodo install from %s to %s. Restoring the previous version.\n" "${THIS_MYCODO_DIRECTORY}" "${INSTALL_PATH}"
    mv "${BACKUP_DIR}" "${CURRENT_MYCODO_DIRECTORY}"
    error_found
  fi
  printf "Done.\n"
  # The new version is installed: if stage 3 fails, rollback restores and restarts the previous one
  DAEMON_STOPPED=
  STAGING_ON_OPT=

  # Camera images and usage reports, from the previous version (now in the backup folder).
  # If a move fails, the folder stays in the backup.
  move_data "${BACKUP_DIR}" "${INSTALL_PATH}"

  # The web interface ports. Before 8.20.1 they were in the nginx config this upgrade
  # replaces, so the previous version's listen lines go into the ports file, which
  # upgrades keep (for example ports changed to leave 80 and 443 to other websites).
  if [ ! -f "${NGINX_PORTS_FILE}" ] ; then
    NGINX_PORTS_CREATED=1
  fi
  /bin/bash "${INSTALL_PATH}"/mycodo/scripts/upgrade_commands.sh web-server-ports "${BACKUP_DIR}"/install/mycodoflask_nginx.conf

  cd "${INSTALL_PATH}" || return

  ############################################
  # Begin tests prior to post-upgrade script #
  ############################################

  if [ "$RELEASE_WIPE" = true ] ; then
    # Instructed to wipe configuration files (database, virtualenv)

    if [ -d "${INSTALL_PATH}"/env ] ; then
      printf "Removing virtualenv at %s/env..." "${INSTALL_PATH}"
      if ! rm -rf "${INSTALL_PATH}"/env ; then
        printf "Failed: Error while trying to delete virtualenv at %s/env.\n" "${INSTALL_PATH}"
      fi
      printf "Done.\n"
    fi

    if [ -f "${INSTALL_PATH}"/databases/mycodo.db ] ; then
      printf "Removing database at %s/databases/mycodo.db..." "${INSTALL_PATH}"
      if ! rm -f "${INSTALL_PATH}"/databases/mycodo.db ; then
        printf "Failed: Error while trying to delete database at %s/databases/mycodo.db.\n" "${INSTALL_PATH}"
      fi
      printf "Done.\n"
    fi

  fi

  printf "\n#### Completed Upgrade Stage 2 of 3 in %s seconds ####\n" "$((SECONDS - TIMER_START_stage_two))"

  ##########################################
  # End tests prior to post-upgrade script #
  ##########################################

  printf "\n#### Beginning Upgrade Stage 3 of 3 ####\n\n"
  TIMER_START_stage_three=$SECONDS

  printf "Running post-upgrade script...\n"
  if ! "${INSTALL_PATH}"/mycodo/scripts/upgrade_post.sh ; then
    printf "Failed: Error while running post-upgrade script.\n"
    rollback
  fi

  printf "\n#### Completed Upgrade Stage 3 of 3 in %s seconds ####\n\n" "$((SECONDS - TIMER_START_stage_three))"

  printf "Upgrade completed. Review the log to ensure no critical errors were encountered\n"
  rm -rf /var/cache/mycodo/upgrade

  set_status 0

  exit 0
}

# Copy the .py files from a directory in the current install to one in the new install
copy_py_files() {
  local source="${CURRENT_MYCODO_DIRECTORY}/$1"
  local destination="${THIS_MYCODO_DIRECTORY}/$2"
  local files=("${source}"/*.py)
  if [ ! -e "${files[0]}" ] ; then
    return
  fi
  printf "Copying %s..." "$1"
  if ! cp "${files[@]}" "${destination}/" ; then
    printf "Failed: Error while trying to copy %s\n" "$1"
    error_found
  fi
  printf "Done.\n"
}

# Run the upgrade, unless the tests source this file for its functions
if [ "${BASH_SOURCE[0]}" == "${0}" ]; then
  runSelfUpgrade
fi
