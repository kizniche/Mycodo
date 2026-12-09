#!/bin/bash
#
#  dependencies.sh - Commands to install dependencies
#

exec 2>&1

if [ "$EUID" -ne 0 ] ; then
  printf "Must be run as root.\n"
  exit 1
fi

INSTALL_DIRECTORY=$( cd "$( dirname "${BASH_SOURCE[0]}" )/../../" && pwd -P )
INSTALL_CMD="/bin/bash ${INSTALL_DIRECTORY}/mycodo/scripts/upgrade_commands.sh"
cd "${INSTALL_DIRECTORY}" || return

printf "\n#### Installing/updating %s (%s)\n" "${2}" "${1}"

case "${1}" in
    'apt')
        apt install -y "${2}"
    ;;
    'pip-pypi')
        if [ ! -e "${INSTALL_DIRECTORY}"/env/bin/python3 ]; then
            printf "\n## Error: Virtualenv doesn't exist. Creating...\n"
            /bin/bash "${INSTALL_DIRECTORY}"/mycodo/scripts/upgrade_commands.sh setup-virtualenv
        fi
        # Mycodo's own package versions, so a module's dependencies can't replace
        # them (a module that pins one of them itself still gets its version)
        CORE_CONSTRAINTS=$(mktemp --suffix=.txt)
        "${INSTALL_DIRECTORY}"/env/bin/python -m mycodo.utils.pip_constraints "${2}" > "${CORE_CONSTRAINTS}"

        if [[ "${2}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*(\[[^]]*\])?$ ]] && [ -f "${INSTALL_DIRECTORY}"/install/constraints.txt ]; then
            # A package name only: install the version in install/constraints.txt
            "${INSTALL_DIRECTORY}"/env/bin/python -m pip install --retries 5 --timeout 60 --upgrade -c "${INSTALL_DIRECTORY}"/install/constraints.txt -c "${CORE_CONSTRAINTS}" "${2}"
        else
            # A pinned version, URL or path (e.g. from a custom module): install it as given
            "${INSTALL_DIRECTORY}"/env/bin/python -m pip install --retries 5 --timeout 60 --upgrade -c "${CORE_CONSTRAINTS}" "${2}"
        fi
        rm -f "${CORE_CONSTRAINTS}"
    ;;
    'internal')
        case "${2}" in
            'pigpio')
                ${INSTALL_CMD} install-pigpiod
            ;;
            'bcm2835')
                ${INSTALL_CMD} install-bcm2835
            ;;
            *)
                printf "\nUnrecognized internal dependency: %s" "${2}"
            ;;
        esac
        ;;
    *)
        printf "\nUnrecognized dependency: %s" "${1}"
    ;;
esac
