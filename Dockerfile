# swissroom with everything a room needs: bubblewrap, strace, script, pdftotext.
# Debian's own python3 (not a python:*-slim image): rooms see the host's /usr, and the in-room bridge and agents
# expect /usr/bin/python3.
#
# Rooms need user namespaces, which Docker's default seccomp and AppArmor profiles block:
#   docker run --rm -it --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
#     -v "$PWD/runs:/runs" -p 127.0.0.1:8765:8765 ghcr.io/btraven00/swissroom

FROM debian:trixie-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN uv build --wheel --out-dir /dist

FROM debian:trixie-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH"
# hadolint ignore=DL3008
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      bubblewrap ca-certificates curl poppler-utils python3 python3-venv strace util-linux \
 && rm -rf /var/lib/apt/lists/*
# ponytail: apt versions unpinned (DL3008): old versions leave the Debian mirrors; the codename is pinned instead
RUN --mount=from=build,source=/dist,target=/dist \
    --mount=from=ghcr.io/astral-sh/uv:0.13.13,source=/uv,target=/bin/uv \
    uv venv /opt/venv --python /usr/bin/python3 \
 && uv pip install --no-cache --python /opt/venv /dist/*.whl
# pixi stays in the image: pixi_environment() builds the agents' environments with it
COPY --from=ghcr.io/prefix-dev/pixi:0.71.2 /usr/local/bin/pixi /usr/local/bin/pixi
RUN useradd --uid 1000 --create-home --shell /bin/bash room && mkdir /runs && chown 1000 /runs
USER 1000
WORKDIR /home/room
EXPOSE 8765
CMD ["swissroom-watch", "/runs", "--host", "0.0.0.0"]
