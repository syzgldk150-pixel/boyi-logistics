#!/usr/bin/env bash
# Use the original argument parser, mutex, path/identity checks and dependency verifier.
set -Eeuo pipefail
umask 077
source "$1/agent/deploy/remote_release.sh"
[[ "$SKIP_RESTART" == 0 && "$SKIP_HEALTH" == 0 && -z "$RECOVER_RELEASE_HOLD_SHA" ]]
case "$BOYI_SLOT_OPERATION" in
  publish) [[ -f "$DEPLOY_ROOT/v3/current.json" ]] ;;
  prepare) [[ "$TARGETS_CSV" == shared && ! -e "$DEPLOY_ROOT/v3/current.json" ]] ;;
  *) exit 2 ;;
esac
release_lap
RELEASE_STAGE=slot_validation
acquire_release_lock
if [[ "$BOYI_SLOT_OPERATION" == publish ]]; then
  [[ "$BOYI_EXPECTED_REGISTRY" =~ ^[a-f0-9]{64}$ ]]
  [[ "$(sha256sum < "$DEPLOY_ROOT/v3/current.json" | cut -d' ' -f1)" == "$BOYI_EXPECTED_REGISTRY" ]]
fi
validate_environment
preflight_service_identity_configuration
if [[ "$AGENT_RELEASE" == 0 ]]; then preflight_staged_release_scope; fi
run_static_preflight
release_lap
RELEASE_STAGE=slot_dependencies
build_release_virtualenvs
# The independent receipt public site still runs from the original tree.
# Never report its source/venv as published by changing a different service.
for entry in "${RECEIPT_SHARE_FILES[@]}"; do
  cmp -s -- "$STAGE_ROOT/$entry" "/home/boyce/$entry" || {
    echo "slot_release=blocked reason=INDEPENDENT_SERVICE_REQUIRES_MAINTENANCE detail=RECEIPT_SOURCE_CHANGED" >&2
    exit 1
  }
done
cd "$STAGE_ROOT"
export PYTHONPATH="$STAGE_ROOT:$STAGE_ROOT/agent" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1
if ! cmp -s -- "$STAGE_ROOT/agent/requirements.lock" /home/boyce/agent/requirements.lock ||
    ! cmp -s -- "$STAGE_ROOT/console/requirements.lock" /home/boyce/console/requirements.lock; then
  # Only installed slots can use a separate, strictly additive slot environment.
  if [[ "$BOYI_SLOT_OPERATION" != publish ]]; then
    echo "slot_release=blocked reason=INDEPENDENT_SERVICE_REQUIRES_MAINTENANCE detail=INITIAL_LOCK_MISMATCH" >&2
    exit 1
  fi
  if ! "${PYTHON_BINS[agent]}" -B -m deploy.slots.receipt_runtime "$RELEASE_VENV" "$NEW_VENV_ID"; then
    echo "slot_release=blocked reason=INDEPENDENT_SERVICE_REQUIRES_MAINTENANCE" >&2
    exit 1
  fi
  echo "slot_receipt_runtime=isolated"
elif ! "${PYTHON_BINS[agent]}" -B -m deploy.slots.receipt_runtime "$RELEASE_VENV" "$NEW_VENV_ID" --read-only; then
  echo "slot_release=blocked reason=INDEPENDENT_SERVICE_REQUIRES_MAINTENANCE" >&2
  exit 1
fi
finish_release_virtualenv
release_lap
RELEASE_STAGE=slot_transaction
"$RELEASE_VENV/bin/python" -B -m deploy.slots.cli "$BOYI_SLOT_OPERATION" \
  --stage "$STAGE_ROOT" --sha "$RELEASE_SHA" --scope "$TARGETS_CSV" \
  --venv "$RELEASE_VENV" --emergency "$EMERGENCY_SCHEDULED_WINDOW_OVERRIDE"
release_lap
