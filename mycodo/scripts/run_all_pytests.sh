#!/bin/bash
#
# Runs all pytests
#

INSTALL_DIRECTORY=$( cd "$( dirname "${BASH_SOURCE[0]}" )/../../" && pwd -P )

cd "${INSTALL_DIRECTORY}"/mycodo || return

# -n auto runs tests in parallel, one worker per CPU core. Tests marked with
# xdist_group stay on one worker (--dist loadgroup).
"${INSTALL_DIRECTORY}"/env/bin/pytest -n auto --dist loadgroup --durations=15 tests/software_tests

rm "${INSTALL_DIRECTORY}"/databases/flask_secret_key
rm -r "${INSTALL_DIRECTORY}"/mycodo/.pytest_cache
