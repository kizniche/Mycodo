#!/bin/bash
#
# Extracts Mycodo's translatable texts into messages.pot
#
# The .po files for each language are updated from messages.pot by Weblate
# (https://translate.kylegabriel.com), which sends them back as a pull
# request. Updating them here as well makes Weblate's changes conflict.
#
# Requires: pybabel in virtualenv
#

INSTALL_DIRECTORY=$( cd "$( dirname "${BASH_SOURCE[0]}" )/../../" && pwd -P )
CURRENT_VERSION=$("${INSTALL_DIRECTORY}"/env/bin/python3 "${INSTALL_DIRECTORY}"/mycodo/utils/github_release_info.py -c 2>&1)

INFO_ARGS=(
  --project "Mycodo"
  --version "${CURRENT_VERSION}"
  --copyright "Kyle T. Gabriel"
  --msgid-bugs-address "mycodo@kylegabriel.com"
)

cd "${INSTALL_DIRECTORY}"/mycodo || return

printf "\n#### Extracting translatable texts\n"

"${INSTALL_DIRECTORY}"/env/bin/pybabel extract "${INFO_ARGS[@]}" -s -F babel.cfg -k lazy_gettext -o mycodo_flask/translations/messages.pot .
