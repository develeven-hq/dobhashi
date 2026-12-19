#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-${ROOT_DIR}/.venv/bin/python}"
if [[ ! -x "${PYTHON}" ]]; then
  PYTHON="$(command -v python3)"
fi

MODE="${1:-verify-fast}"

run_fast() {
  echo "[verify-fast] Byte-compiling Python modules..."
  "${PYTHON}" -m py_compile \
    "${ROOT_DIR}/g2p.py" \
    "${ROOT_DIR}/renderer.py" \
    "${ROOT_DIR}/db.py" \
    "${ROOT_DIR}/engine.py" \
    "${ROOT_DIR}/auth.py" \
    "${ROOT_DIR}/ai_nim.py" \
    "${ROOT_DIR}/wiki_demo.py" \
    "${ROOT_DIR}/web_app.py" \
    "${ROOT_DIR}/demo.py" \
    "${ROOT_DIR}"/scripts/*.py
  echo "[verify-fast] Checking living README sync..."
  "${PYTHON}" "${ROOT_DIR}/scripts/sync_readme.py" --check
  echo "[verify-fast] Type-checking and building frontend..."
  (cd "${ROOT_DIR}/frontend" && npx tsc --noEmit && npm run build)
  echo "[verify-fast] Running unit & integration tests..."
  "${PYTHON}" -m unittest discover -s "${ROOT_DIR}/tests" -p "test_*.py" -v
}

run_full() {
  run_fast
  echo "[verify-full] Running CLI built-in test suite..."
  "${PYTHON}" "${ROOT_DIR}/demo.py" --test
}

case "${MODE}" in
  verify-fast)
    run_fast
    ;;
  verify-full)
    run_full
    ;;
  *)
    echo "Usage: $0 {verify-fast|verify-full}" >&2
    exit 2
    ;;
esac
