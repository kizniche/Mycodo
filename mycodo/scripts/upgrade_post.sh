#!/bin/bash
#
#  upgrade_post.sh - Commands to execute after a Mycodo upgrade
#
#  Each step is checked. If a critical step fails, the upgrade stops and this
#  script exits with an error, so upgrade_install.sh can restore the previous
#  version. If an optional step fails, a warning is logged and the upgrade
#  continues.
#

exec 2>&1

if [ "$EUID" -ne 0 ]; then
    printf "Must be run as root\n";
    exit 1
fi

INSTALL_DIRECTORY=$( cd "$( dirname "${BASH_SOURCE[0]}" )/../../" && pwd -P )
INSTALL_CMD=(/bin/bash "${INSTALL_DIRECTORY}/mycodo/scripts/upgrade_commands.sh")

cd "${INSTALL_DIRECTORY}" || exit 1

rm -f "${INSTALL_DIRECTORY}"/statistics.csv
rm -f "${INSTALL_DIRECTORY}"/statistics.id

# Delete /env if Mycodo symlink target isn't /opt/Mycodo
if [ "$(readlink /var/mycodo-root)" != "/opt/Mycodo" ] ; then
  printf "\n#### Deleting and regenerating virtual environment ####\n\n"
  rm -rf "${INSTALL_DIRECTORY}"/env
fi

TIMINGS=()
WARNINGS=()

print_summary() {
    printf "\nStage 3 execution time summary:\n"
    printf "%s\n" "${TIMINGS[@]}"
    if [ ${#WARNINGS[@]} -gt 0 ]; then
        printf "\nWarning: these optional steps failed: %s\n" "${WARNINGS[*]}"
    fi
}

# run_step <step> <critical|optional>
run_step() {
    local step=$1
    local importance=$2
    local start=$SECONDS

    "${INSTALL_CMD[@]}" "${step}"
    local status=$?

    TIMINGS+=("$(printf "%-30s %s s" "${step}:" "$((SECONDS - start))")")

    if [ ${status} -ne 0 ]; then
        if [ "${importance}" == "critical" ]; then
            printf "\n#### Error: upgrade step '%s' failed (exit code %s). Stopping the upgrade.\n" "${step}" "${status}"
            print_summary
            exit 1
        fi
        printf "\n#### Warning: upgrade step '%s' failed (exit code %s). Continuing the upgrade.\n" "${step}" "${status}"
        WARNINGS+=("${step}")
    fi
}

run_step initialize critical
run_step update-apt optional
run_step update-packages optional
run_step web-server-update critical
run_step update-logrotate optional
run_step setup-virtualenv critical
run_step update-pip3 critical
run_step update-pip3-packages critical

# Upgrade database
run_step update-alembic critical
run_step update-alembic-post critical

# Must upgrade database before attempting to access DB with the following script
DB_INFO=$( "${INSTALL_DIRECTORY}"/env/bin/python "${INSTALL_DIRECTORY}"/mycodo/scripts/measurement_db.py -i )
INFLUXDB_INSTALLED=$( jq -r  '.influxdb_installed' <<< "${DB_INFO}" )
INFLUXDB_VERSION=$( jq -r  '.influxdb_version' <<< "${DB_INFO}" )

if [ "$INFLUXDB_INSTALLED" == "true" ] && [[ ${INFLUXDB_VERSION} == 1* ]]; then
    run_step update-influxdb-1 optional
elif [ "$INFLUXDB_INSTALLED" == "true" ] && [[ ${INFLUXDB_VERSION} == 2* ]]; then
    run_step update-influxdb-2 optional
fi

# A module library that fails to install shouldn't fail the upgrade
run_step update-dependencies optional
run_step update-mycodo-startup-script critical
run_step compile-translations critical
run_step generate-widget-html critical
run_step update-permissions optional
run_step restart-daemon critical
run_step web-server-restart critical
run_step web-server-connect critical

print_summary
exit 0
