#!/usr/bin/env bash
# Run the backend tests of this checkout in a container.

set -euo pipefail

usage() {
    cat <<'HELP'
Usage: testing-scripts/run-tests.sh [options] [test module ...]

Runs the whole backend suite, or only the given modules, with the Python files
of this checkout in an existing image. Nothing in the checkout is changed.

  --network      give the container a network (default: none, no test needs it)
  --mypy         also run the type check
  --image NAME   image to use (default: $IMAGE or palantirtmk:test); it must
                 exist already, nothing is pulled or built
  --memory SIZE  memory limit, no swap (default: $MEMORY or 2g)
  -j N           test groups that run at the same time (default: 2)

Example:
  testing-scripts/run-tests.sh frigate.test.test_storage

Every setting has a reason. Without it these tests fail although the code is
fine:

  sources in /opt/frigate  The start scripts always import frigate from there.
                           Elsewhere they load the older code of the image:
                           test_forbidden_settings (test_ffmpeg_path), test_log
                           (test_invalid_yaml_is_reported_without_the_line).
  /tmp with exec           Docker mounts a tmpfs with noexec, and then no file
                           there counts as executable: test_runtime_deps (2),
                           test_analytics_collectors_system,
                           test_axelera_detector.
  label maps in /          A development image does not contain them, and most
                           tests that load a config need them.
  frigate/version.py       The build writes it, so a checkout has none.
  2 GB, -j 2               More groups at once need more memory; the kernel then
                           kills a group, which looks like a failed test.

The copy and /tmp are kept in memory, so the disk of Docker does not grow.
On Windows run it in Git Bash.
HELP
}

image="${IMAGE:-palantirtmk:test}"
memory="${MEMORY:-2g}"
network=none
jobs=2
mypy=
modules=()

while [ $# -gt 0 ]; do
    case "$1" in
        --network) network=bridge ;;
        --mypy) mypy=1 ;;
        --image) image="${2:?--image needs a name}"; shift ;;
        --memory) memory="${2:?--memory needs a size}"; shift ;;
        -j) jobs="${2:?-j needs a number}"; shift ;;
        -h | --help) usage; exit 0 ;;
        -*) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
        *) modules+=("$1") ;;
    esac
    shift
done

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if ! docker image inspect "$image" >/dev/null 2>&1; then
    echo "There is no image $image. Name one with --image" >&2
    exit 2
fi

# Git Bash would rewrite the paths inside the container
if command -v cygpath >/dev/null; then
    repo="$(cygpath -m "$repo")"
    export MSYS_NO_PATHCONV=1
fi

exec docker run --rm --pull never \
    --network "$network" \
    --memory "$memory" --memory-swap "$memory" \
    --tmpfs /tmp:exec,size=700m \
    --tmpfs /opt/frigate:exec,size=300m \
    -v "$repo:/src:ro" \
    -v "$repo/labelmap.txt:/labelmap.txt:ro" \
    -v "$repo/audio-labelmap.txt:/audio-labelmap.txt:ro" \
    -e JOBS="$jobs" -e MYPY="$mypy" -e PYTHONDONTWRITEBYTECODE=1 \
    --workdir /opt/frigate --entrypoint bash "$image" -c '
        set -euo pipefail
        # only what the tests read; web is there for its texts
        tar -C /src -cf - --exclude=__pycache__ --exclude=docs/node_modules \
            --exclude=docs/build --exclude=docs/static/img \
            frigate migrations docker docs web/public \
            $(cd /src && ls ./*.py) | tar -xf - -C /opt/frigate
        [ -f frigate/version.py ] || echo "VERSION = \"0.0.0-test\"" >frigate/version.py
        status=0
        if [ $# -gt 0 ]; then
            python3 -u -m unittest "$@" || status=$?
        else
            python3 -u -m frigate.test -j "$JOBS" || status=$?
        fi
        if [ -n "$MYPY" ]; then
            python3 -u -m mypy --cache-dir /tmp/mypy \
                --config-file frigate/mypy.ini frigate || status=$?
        fi
        exit "$status"
    ' run-tests ${modules[@]+"${modules[@]}"}
