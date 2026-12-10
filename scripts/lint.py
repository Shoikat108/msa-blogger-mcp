#!/usr/bin/env python3
"""Zero-dependency static quality & safety linter for msa-blogger-mcp (runs locally & in CI)."""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY_DIRS = [ROOT / "src", ROOT / "tests", ROOT / "scripts", ROOT / "run.py"]
JSON_FILES = [
    ROOT / "package.json",
    ROOT / "antigem-plugins.json",
    ROOT / "antigem-plugin" / "manifest.json",
    ROOT / "server.json",
]
JS_FILES = [
    ROOT / "bin" / "msa-blogger-mcp.js",
    ROOT / "bin" / "msa-blogger-mcp-auth.js",
    ROOT / "antigem-plugin" / "worker.js",
]

SECRET_REGEXES = {
    "google_api_key": re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    "github_ghp": re.compile(r"ghp_[0-9A-Za-z_]{10,}"),
    "github_pat": re.compile(r"github_pat_[0-9A-Za-z_]{10,}"),
    "google_oauth": re.compile(r"ya29\.[0-9A-Za-z_-]+"),
    "google_client_secret": re.compile(r"GOCSPX-[0-9A-Za-z_-]+"),
}


def iter_python_files():
    for item in PY_DIRS:
        if item.is_file():
            yield item
        elif item.is_dir():
            yield from sorted(item.rglob("*.py"))


def main() -> int:
    errors = []

    # 1. AST & stdout-purity check on Python files
    for py_file in iter_python_files():
        src = py_file.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=str(py_file))
        except SyntaxError as err:
            errors.append(f"SyntaxError in {py_file}: {err}")
            continue

        # Ensure server.py and client.py never call bare print() (which corrupts MCP stdio)
        if py_file.name in ("server.py", "client.py"):
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
                    errors.append(f"Forbidden bare print() in {py_file}:{node.lineno} (use log_stderr instead)")

    # 2. JSON manifest syntax validation
    for jf in JSON_FILES:
        if jf.is_file():
            try:
                json.loads(jf.read_text(encoding="utf-8"))
            except Exception as err:
                errors.append(f"Invalid JSON in {jf}: {err}")

    # 3. JS syntax check if node is available
    for jsf in JS_FILES:
        if jsf.is_file():
            try:
                res = subprocess.run(["node", "--check", str(jsf)], capture_output=True, text=True, timeout=15)
                if res.returncode != 0:
                    errors.append(f"JS syntax error in {jsf}: {res.stderr.strip()}")
            except FileNotFoundError:
                pass

    # 4. Secret scan across all tracked source files
    for p in ROOT.rglob("*"):
        if not p.is_file() or ".git" in p.parts or "__pycache__" in p.parts:
            continue
        if p.name in (".env", "token.json", "credentials.json"):
            continue
        try:
            txt = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for label, pat in SECRET_REGEXES.items():
            if pat.search(txt):
                errors.append(f"Potential secret ({label}) detected in {p.relative_to(ROOT)}")

    if errors:
        for e in errors:
            sys.stderr.write(f"[LINT FAIL] {e}\n")
        return 1

    sys.stdout.write("All lint, AST, stdout-purity, JSON, JS, and secret checks passed!\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
