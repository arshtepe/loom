#!/bin/bash
# Loom's tests: lint, every test under the host's python, and the hook-facing ones under /usr/bin/python3
# (the hooks run on macOS system python 3.9). MEMEX_CORE: the memex checkout to test against (default ~/.memex/memex).
set -uo pipefail
cd "$(dirname "$0")"
export MEMEX_CORE="${MEMEX_CORE:-$HOME/.memex/memex}"
PY="${LOOM_PY:-$(for p in python3.14 python3.13 python3.12 python3; do command -v "$p" >/dev/null && { echo "$p"; break; }; done)}"
ok=1
for f in hook.py mcp_server.py install.py loom/*.py adapters/*.py tools/*.py; do /usr/bin/python3 -m py_compile "$f" || ok=0; done
if [ -x "$MEMEX_CORE/.venv/bin/python" ]; then "$MEMEX_CORE/.venv/bin/python" -m pyflakes . || ok=0; fi
"$PY" -m unittest discover -s tests -t tests 2>&1 | grep -v "ResourceWarning\|_warnings.warn\|tracemalloc\|open(" | tail -4
[ "${PIPESTATUS[0]}" = 0 ] || ok=0
(cd tests && /usr/bin/python3 -m unittest test_guards test_hook test_jobs_hook test_codex test_copilot test_antigravity test_encoding 2>&1 | tail -2; exit "${PIPESTATUS[0]}") || ok=0
(cd tests && "$PY" run_parallel.py queue_cases | grep -v "^ok") || ok=0
"$PY" -m unittest discover -s tests/integration -t tests/integration 2>&1 | tail -2
[ "${PIPESTATUS[0]}" = 0 ] || ok=0
[ $ok = 1 ] && echo "ALL PASSED" || { echo "FAILED"; exit 1; }
