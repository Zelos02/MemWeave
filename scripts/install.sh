#!/bin/sh
set -eu
if (set -o pipefail) 2>/dev/null; then
    set -o pipefail
fi

here=$(CDPATH= cd -P "$(dirname "$0")" && pwd -P)
python=
want_python=no
for arg in "$@"; do
    if [ "$want_python" = yes ]; then
        python=$arg
        [ -n "$python" ] || { echo "Missing --python value" >&2; exit 2; }
        want_python=no
    elif [ "$arg" = --python ]; then
        want_python=yes
    fi
done
[ "$want_python" = no ] || { echo "Missing --python value" >&2; exit 2; }

usable_python() {
    { [ -x "$1" ] || command -v "$1" >/dev/null 2>&1; } &&
        "$1" -I -B -c 'import sys; sys.exit(sys.version_info < (3, 11))'
}
if [ -z "$python" ]; then
    for candidate in python3 python; do
        if usable_python "$candidate"; then
            python=$candidate
            break
        fi
    done
fi
if [ -z "$python" ] || ! usable_python "$python"; then
    echo "Python 3.11 or newer is required. Pass --python with the executable path." >&2
    exit 2
fi
# Keep --model-dir, --hf-mirror, --model-source, --fast-only, --mode, --preset,
# --replace and --yes as separate argv entries. Only the Python parser interprets them.
exec "$python" -I -B "$here/_install.py" "$@"
