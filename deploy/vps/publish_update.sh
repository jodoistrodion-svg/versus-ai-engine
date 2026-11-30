#!/usr/bin/env bash
set -euo pipefail

DIST_DIR="${1:-apps/desktop/dist}"
VPS_TARGET="${2:-root@144.31.157.170:/var/www/versus-updates}"

if [[ ! -f "${DIST_DIR}/latest.yml" ]]; then
  echo "ERROR: ${DIST_DIR}/latest.yml not found. Run 'cd apps/desktop && npm run dist:win' first." >&2
  exit 1
fi

shopt -s nullglob
EXE_FILES=("${DIST_DIR}"/*.exe)
BLOCKMAP_FILES=("${DIST_DIR}"/*.exe.blockmap)
shopt -u nullglob

if [[ ${#EXE_FILES[@]} -eq 0 ]]; then
  echo "ERROR: No .exe installer found in ${DIST_DIR}" >&2
  exit 1
fi

if [[ ${#BLOCKMAP_FILES[@]} -eq 0 ]]; then
  echo "ERROR: No .exe.blockmap file found in ${DIST_DIR}" >&2
  exit 1
fi

REMOTE_HOST="${VPS_TARGET%%:*}"
REMOTE_DIR="${VPS_TARGET#*:}"

ssh -o StrictHostKeyChecking=accept-new "${REMOTE_HOST}" "mkdir -p '${REMOTE_DIR}'"
scp -o StrictHostKeyChecking=accept-new "${EXE_FILES[@]}" "${BLOCKMAP_FILES[@]}" "${VPS_TARGET}/"
scp -o StrictHostKeyChecking=accept-new "${DIST_DIR}/latest.yml" "${VPS_TARGET}/latest.yml.tmp"
ssh -o StrictHostKeyChecking=accept-new "${REMOTE_HOST}" "chmod 644 '${REMOTE_DIR}'/* && mv -f '${REMOTE_DIR}/latest.yml.tmp' '${REMOTE_DIR}/latest.yml'"

echo "Published Versus AI update feed to ${VPS_TARGET}:"
ls -lh "${DIST_DIR}/latest.yml" "${EXE_FILES[@]}" "${BLOCKMAP_FILES[@]}"
