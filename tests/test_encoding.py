"""Everything loom reads and writes is UTF-8, whatever the machine's own default is. Windows defaults to cp1252: on
2026-12-22 `install.py --check` crashed there on a ~/.claude.json with an emoji in it, and a prompt with an accent, a
curly quote or Cyrillic reached memory garbled or not at all."""
from __future__ import annotations

import ast
import glob
import json
import os
import subprocess
import sys
import tempfile
import unittest

import support

SHIPPED = [p for d in ("", "loom", "adapters", "tools") for p in glob.glob(os.path.join(support.LOOM, d, "*.py"))]
TEXTS = {"accent": "caf\u00e9", "curly quote": "say \u201chi\u201d", "cyrillic": "\u0441\u044f\u041d",
         "emoji": "\U0001F600", "arrow": "a \u2192 b"}


def without_encoding(tree: ast.AST) -> list:
    """Lines of the calls that open a file or run a program as text and leave the encoding to the machine."""
    out = []
    for c in ast.walk(tree):
        if not isinstance(c, ast.Call):
            continue
        name = ast.unparse(c.func) if hasattr(ast, "unparse") else getattr(c.func, "id", "")
        kw = {k.arg: getattr(k.value, "value", None) for k in c.keywords}
        if name in ("open", "os.fdopen"):
            mode = getattr(c.args[1], "value", "") if len(c.args) > 1 else kw.get("mode") or "r"
            text = "b" not in str(mode)
        else:
            text = name.startswith("subprocess.") and (kw.get("text") or kw.get("universal_newlines"))
        if text and "encoding" not in kw:
            out.append(c.lineno)
    return out


class Source(unittest.TestCase):
    def test_every_text_file_and_program_names_its_encoding(self):
        self.assertGreater(len(SHIPPED), 20)
        for path in SHIPPED:
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            with self.subTest(os.path.relpath(path, support.LOOM)):
                self.assertEqual(without_encoding(ast.parse(src)), [])
                if '\nif __name__ == "__main__":' in src:
                    self.assertIn("env.utf8_stdio()", src.split('\nif __name__ == "__main__":')[1])

    def test_the_check_itself_finds_them(self):
        bad = 'open(p)\nopen(p, "w")\nos.fdopen(f, "a")\nsubprocess.run(a, text=True)\n'
        good = 'open(p, "rb")\nopen(p, encoding="utf-8")\nsubprocess.run(a)\nurlopen(r)\n'
        found = without_encoding(ast.parse(bad))
        self.assertEqual(found, [1, 2, 3, 4] if hasattr(ast, "unparse") else [1, 2])
        self.assertEqual(without_encoding(ast.parse(good)), [])


class Windows(unittest.TestCase):
    """The scripts run as on Windows: stdin, stdout and stderr start out as cp1252."""

    @classmethod
    def setUpClass(cls):
        cls.memex = tempfile.mkdtemp(prefix="loom-enc-")
        files = {"hooks/manifest.json": json.dumps({"UserPromptSubmit": [{"script": "echo.py", "timeout": 20}]}),
                 "hooks/echo.py": "import json, sys\nprint('MEMORY ' + json.load(sys.stdin)['prompt'])\n",
                 "tools/mcp_bridge.py": "def forward(msg):\n    return []\n"}
        for rel, body in files.items():
            os.makedirs(os.path.dirname(os.path.join(cls.memex, rel)), exist_ok=True)
            with open(os.path.join(cls.memex, rel), "w", encoding="utf-8") as fh:
                fh.write(body)

    def run_script(self, script: str, *args: str, data: str) -> str:
        env = {**os.environ, "MEMEX_CORE": self.memex, "PYTHONIOENCODING": "cp1252"}
        env.pop("PYTHONUTF8", None)
        p = subprocess.run([sys.executable, os.path.join(support.LOOM, script), *args], input=data.encode("utf-8"),
                           capture_output=True, timeout=60, env=env, cwd=self.memex)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.decode("utf-8")

    def test_a_prompt_reaches_memory_and_comes_back_whole(self):
        for name, text in TEXTS.items():
            with self.subTest(name):
                out = self.run_script("hook.py", "UserPromptSubmit", data=json.dumps(
                    {"session_id": "TSTENC-0001", "cwd": self.memex, "prompt": text}, ensure_ascii=False))
                self.assertIn("MEMORY " + text, out)

    def test_the_tools_survive_and_keep_the_text(self):
        for name, text in TEXTS.items():
            with self.subTest(name):
                calls = [{"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": "status_set", "arguments": {"session": "TSTENC-0002", "text": text}}},
                         {"jsonrpc": "2.0", "id": 2, "method": "ping"}]
                out = self.run_script("mcp_server.py",
                                      data="".join(json.dumps(c, ensure_ascii=False) + "\n" for c in calls))
                answers = {d["id"]: d for d in map(json.loads, out.splitlines())}
                self.assertEqual(answers[2]["result"], {})
                self.assertFalse(answers[1]["result"]["isError"], answers[1])
                from loom import env
                with open(os.path.join(env.STATE, "presence.json"), encoding="utf-8") as fh:
                    self.assertIn(text, json.dumps(json.load(fh), ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
