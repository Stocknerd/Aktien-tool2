#!/usr/bin/env bash
# Canonical wrapper for scheduled market data updates (strict exit codes, no git pull, no auto-deploy).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${APP_ROOT}"

MODE="${1:-prices}"
EXTRA_ARGS=("${@:2}")

if [[ -x "${APP_ROOT}/venv/bin/python" ]]; then
  PY="${APP_ROOT}/venv/bin/python"
elif [[ -x "${APP_ROOT}/.venv/bin/python" ]]; then
  PY="${APP_ROOT}/.venv/bin/python"
else
  echo "[ERROR] No virtualenv Python found in ${APP_ROOT}/venv or .venv" >&2
  exit 1
fi

LOG_DIR="${APP_ROOT}/logs"
mkdir -p "${LOG_DIR}"
LOG_FILE="${LOG_DIR}/data_update_${MODE}.log"

# Cap log file size (~5 MiB)
if [[ -f "${LOG_FILE}" ]] && [[ "$(wc -c < "${LOG_FILE}")" -gt 5242880 ]]; then
  tail -n 2000 "${LOG_FILE}" > "${LOG_FILE}.tmp" && mv "${LOG_FILE}.tmp" "${LOG_FILE}"
fi

echo "[$(date -u +"%Y-%m-%dT%H:%M:%SZ")] START mode=${MODE}" >> "${LOG_FILE}"
exec "${PY}" "${APP_ROOT}/update_market_data.py" --mode "${MODE}" "${EXTRA_ARGS[@]}" >> "${LOG_FILE}" 2>&1
