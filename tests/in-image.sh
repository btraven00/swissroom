#!/bin/sh
# Run the test suite inside a built image: tests/in-image.sh [IMAGE]   (default swissroom:dev)
# The three --security-opt flags are what rooms need inside Docker (see docs/docker.md).
set -eu
docker run --rm \
  --security-opt seccomp=unconfined --security-opt apparmor=unconfined --security-opt systempaths=unconfined \
  -v "$(cd "$(dirname "$0")" && pwd):/t:ro" "${1:-swissroom:dev}" sh -c '
    python3 -m venv /tmp/v && /tmp/v/bin/pip install -q pytest &&
    PYTHONPATH=$(ls -d /opt/venv/lib/python3*/site-packages) /tmp/v/bin/python -m pytest -q -p no:cacheprovider /t'
