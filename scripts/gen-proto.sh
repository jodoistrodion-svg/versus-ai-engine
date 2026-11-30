#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROTO_DIR="${REPO_ROOT}/proto"
GO_OUT_DIR="${REPO_ROOT}/gen/go"
TS_OUT_DIR="${REPO_ROOT}/packages/proto-ts/src/gen"
TS_PLUGIN="${REPO_ROOT}/packages/proto-ts/node_modules/.bin/protoc-gen-ts_proto"

mkdir -p "${GO_OUT_DIR}" "${TS_OUT_DIR}"

mapfile -t PROTO_FILES < <(find "${PROTO_DIR}/versus/v1" -name '*.proto' | sort)
if [ "${#PROTO_FILES[@]}" -eq 0 ]; then
  echo "No .proto files found under ${PROTO_DIR}/versus/v1" >&2
  exit 1
fi

protoc -I "${PROTO_DIR}" \
  --go_out="${GO_OUT_DIR}" --go_opt=paths=source_relative \
  --go-grpc_out="${GO_OUT_DIR}" --go-grpc_opt=paths=source_relative \
  "${PROTO_FILES[@]}"

if [ -x "${TS_PLUGIN}" ]; then
  protoc -I "${PROTO_DIR}" \
    --plugin="protoc-gen-ts_proto=${TS_PLUGIN}" \
    --ts_proto_out="${TS_OUT_DIR}" \
    --ts_proto_opt="outputServices=grpc-js,esModuleInterop=true,env=node,useOptionals=messages,forceLong=number" \
    "${PROTO_FILES[@]}"
fi
