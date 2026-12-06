#!/bin/bash
# Generates the API offline HTML documentation from the API spec of a running Mycodo
#
# Requires Node.js 20.19 or newer. npx downloads the pinned Redocly CLI.
# Set API_SERV_IP to read the spec from a different Mycodo.
#

API_SERV_IP="${API_SERV_IP:-192.168.0.29}"
REDOCLY_CLI="@redocly/cli@2.80.0"

INSTALL_DIRECTORY=$( cd "$( dirname "${BASH_SOURCE[0]}" )/../../" && pwd -P )

cd "${INSTALL_DIRECTORY}" || exit 1

if ! command -v npx > /dev/null; then
  printf "Cannot find npx. Install Node.js 20.19 or newer.\n"
  exit 1
fi

SPEC_FILE=$(mktemp --suffix=.json)
trap 'rm -f "${SPEC_FILE}"' EXIT

if ! curl -kfsS "https://${API_SERV_IP}/api/swagger.json" -o "${SPEC_FILE}"; then
  printf "Cannot download https://%s/api/swagger.json\n" "${API_SERV_IP}"
  exit 1
fi

if ! npx --yes "${REDOCLY_CLI}" build-docs "${SPEC_FILE}" \
    --output "${INSTALL_DIRECTORY}"/docs/mycodo-api.html \
    --title "Mycodo API documentation"; then
  printf "Failed to generate the API documentation.\n"
  exit 1
fi

cp "${INSTALL_DIRECTORY}"/docs/mycodo-api.html "${INSTALL_DIRECTORY}"/mycodo/mycodo_flask/static/manual/mycodo-api.html
