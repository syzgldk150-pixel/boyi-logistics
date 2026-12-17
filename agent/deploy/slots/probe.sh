#!/usr/bin/env bash
set -Eeuo pipefail
code=$1 sha=$2 port=$3
[[ "$sha" =~ ^[a-f0-9]{40}$ && "$code" == "/home/boyce/releases/$sha" ]]
[[ "$port" == 9001 || "$port" == 9002 ]]
set -- "$code" "$sha" shared 0 0
source "$code/agent/deploy/remote_release.sh"
check_service_identity_smoke "$code" "$port"
