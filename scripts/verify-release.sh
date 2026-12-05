#!/usr/bin/env bash
# Usage: bash scripts/verify-release.sh dist/docpipe_core-<version>-py3-none-any.whl
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
python=${PYTHON:-python3}
wheel=$("$python" -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve(strict=True))' "${1:?supply a built wheel}")
baseline=ef2af65e7413cbf0c04d23440a57f338807343f3
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/consumer" "$tmp/baseline"
git -C "$root" archive "$baseline" | tar -x -C "$tmp/baseline"
cp -R "$root/tests" "$root/examples" "$tmp/consumer/"
cd "$tmp/consumer"
unset PYTHONPATH PYTHONHOME PYTHONOPTIMIZE

"$python" -m venv "$tmp/clean"
"$tmp/clean/bin/python" -m pip install --no-index --no-deps "$wheel"
PATH="$tmp/clean/bin:$PATH" "$tmp/clean/bin/python" -I -m unittest discover -s tests -v
"$tmp/clean/bin/python" -I - <<'PY'
import json, sys
from importlib.resources import files
from pathlib import Path
import docpipe
assert Path(docpipe.__file__).is_relative_to(sys.prefix)
schema = json.loads(files("docpipe").joinpath("manifest-v1.schema.json").read_text())
assert schema["properties"]["schema_version"]["const"] == 1
PY
node --test examples/node/consumer.test.mjs

# Replay the immutable saved artifact from the OLD checkout without re-planning.
manifest="$tmp/baseline/examples/node/fixtures/manifest.json"
run=$(node examples/node/app.mjs enqueue replay.sqlite archive "$manifest")
node examples/node/app.mjs work replay.sqlite archive "$run" > replay.json
"$tmp/clean/bin/python" -I - <<'PY'
import json
from pathlib import Path
report = json.loads(Path("replay.json").read_text())
assert report["committed"] == 4 and not report["unresolved"]
assert [r["text"] for r in report["results"]] == [
    "# A😀B\n", "Cafe\u0301 opens.\n", "## 夜\n", "Cafe\u0301 opens.\n"]
print("Saved v1 manifest replayed: 4 verified passages.")
PY

# Install the real previous package, create jobs with its public API, then upgrade in place.
"$python" -m venv "$tmp/upgrade"
"$tmp/upgrade/bin/python" -m pip install --no-deps "$tmp/baseline"
"$tmp/upgrade/bin/python" -I "$root/scripts/upgrade_probe.py" seed
"$tmp/upgrade/bin/python" -m pip install --no-index --no-deps "$wheel"
"$tmp/upgrade/bin/python" -I "$root/scripts/upgrade_probe.py" resume
