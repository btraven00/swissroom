# Docker

The image has swissroom and everything a room needs: bubblewrap, strace, util-linux, poppler and Debian's
`python3`. By default it runs the live viewer on `/runs`.

```bash
docker run --rm -it \
  --security-opt seccomp=unconfined --security-opt apparmor=unconfined --security-opt systempaths=unconfined \
  -v "$PWD/runs:/runs" -p 127.0.0.1:8765:8765 \
  ghcr.io/btraven00/swissroom
```

## Why the three flags

A room is a bubblewrap sandbox, which needs unprivileged user namespaces and a fresh `/proc`. Docker's defaults
block both:

| flag | lifts |
|---|---|
| `seccomp=unconfined` | the syscall filter that blocks creating user namespaces |
| `apparmor=unconfined` | the AppArmor profile that blocks the mounts bubblewrap makes |
| `systempaths=unconfined` | Docker's masking of parts of `/proc`, which makes the kernel refuse a new `/proc` mount |

Without them, every run fails with `RoomError` (for example `bwrap: Can't mount proc on /proc: Operation not
permitted`). The flags loosen the container's own confinement. The room inside still isolates the agent, but the
container is then a weaker outer wall. On a shared machine, prefer running swissroom on the host.

On Ubuntu 23.10 and later, the host may also restrict unprivileged user namespaces:

```bash
sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
```

## Running a task in the container

Mount the harness folder and your data, and pass the credential through:

```bash
docker run --rm -it --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
  --security-opt systempaths=unconfined -e CLAUDE_CODE_OAUTH_TOKEN \
  -v "$PWD/harness:/harness:ro" -v "$PWD/runs:/runs" -v "$PWD/study.py:/home/room/study.py:ro" \
  ghcr.io/btraven00/swissroom python3 study.py
```

The image runs as uid 1000. If your user has another uid, add `--user "$(id -u):$(id -g)"` so the files in `runs/`
are yours.

## Builds

`.github/workflows/docker.yml` builds the image on every push and pull request, then runs the test suite inside it
(`tests/in-image.sh`). Pushes to `main` and `v*` tags publish it to `ghcr.io/<owner>/<repo>`, tagged by branch, tag
and commit.

To build and test locally:

```bash
docker build -t swissroom:dev .
tests/in-image.sh swissroom:dev
```

## Apptainer

The same image runs under Apptainer with no extra flags: `apptainer exec docker://ghcr.io/btraven00/swissroom ...`.
Apptainer mounts its root "unbindable", which bubblewrap cannot bind from; swissroom detects that and starts the
room from a private copy of the mount table (`unshare --user --mount --propagation private`).
