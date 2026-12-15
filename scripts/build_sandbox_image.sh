#!/usr/bin/env bash
set -euo pipefail

TAG="yp-sandbox-py:3.12"
PIP_INDEX_URL="https://pypi.org/simple"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mirror)
      PIP_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"
      shift
      ;;
    --tag)
      TAG="$2"
      shift 2
      ;;
    -h|--help)
      echo "Usage: bash scripts/build_sandbox_image.sh [--mirror] [--tag <image:tag>]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo ">>> Building Y-Point pre-built Python sandbox image: ${TAG}"
echo ">>> PIP_INDEX_URL=${PIP_INDEX_URL}"

docker build \
  -f "${ROOT_DIR}/docker/sandbox-python/Dockerfile" \
  --build-arg "PIP_INDEX_URL=${PIP_INDEX_URL}" \
  -t "${TAG}" \
  "${ROOT_DIR}/docker/sandbox-python"

echo ""
echo ">>> Build completed: ${TAG}"
echo ">>> Next steps:"
echo "    1. Ensure '${TAG}' is listed in SANDBOX_ALLOWED_IMAGES (included by default)."
echo "    2. Set OPENSANDBOX_DEFAULT_IMAGE=${TAG} (or select it per Python script tool in /tools)."
echo "    3. Open /sandbox in Y-Point and click '预热镜像' to verify instant container startup."
