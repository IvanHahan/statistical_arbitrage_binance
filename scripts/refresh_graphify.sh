#!/usr/bin/env sh
set -eu

cd "$(git rev-parse --show-toplevel)"
graph_path=graphify-out/graph.json
indexed_paths=':(glob)src/**/*.py'

if git diff --cached --quiet -- "$indexed_paths"; then
    exit 0
fi

if ! git diff --quiet -- "$indexed_paths" ||
    [ -n "$(git ls-files --others -- "$indexed_paths")" ]; then
    echo "Graphify requires a consistent src/ snapshot. Stage or move the remaining indexed changes first." >&2
    exit 1
fi

if [ ! -x .venv/bin/graphify ]; then
    echo "Install graphifyy==0.9.127 into .venv before committing src/ changes." >&2
    exit 1
fi

PYTHONHASHSEED=0 GRAPHIFY_OUT="$PWD/graphify-out" .venv/bin/graphify update src
.venv/bin/graphify god-nodes --graph "$graph_path" --top 1 >/dev/null
git add -- "$graph_path"
