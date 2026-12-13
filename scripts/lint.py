#!/usr/bin/env python3
"""Zero-dependency static quality, Ruff-equivalent AST, packaging, Dockerfile & secret linter for msa-blogger-mcp."""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Set

ROOT = Path(__file__).resolve().parent.parent
PY_DIRS = [ROOT / "src", ROOT / "tests", ROOT / "scripts", ROOT / "run.py"]
RUNTIME_STDIO_MODULES = {
    "server.py",
    "client.py",
    "content_engine.py",
    "image_bridge.py",
    "backup_bulk.py",
    "mcp_primitives.py",
    "security.py",
    "validation.py",
}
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


def _check_ruff_equivalents(py_file: Path, src: str, tree: ast.AST) -> list[str]:
    issues: list[str] = []
    rel = py_file.relative_to(ROOT)

    # W292: newline at end of file
    if src and not src.endswith("\n"):
        issues.append(f"W292 Missing newline at end of file in {rel}")

    # W291 / W293: trailing whitespace
    for lineno, line in enumerate(src.splitlines(), 1):
        if line != line.rstrip(" \t"):
            issues.append(f"W291/W293 Trailing whitespace in {rel}:{lineno}")

    # Collect format_spec JoinedStr nodes so `:.2f` format specs are not mistaken for standalone f-strings
    format_spec_nodes = {
        node.format_spec
        for node in ast.walk(tree)
        if isinstance(node, ast.FormattedValue) and node.format_spec is not None
    }

    # Collect string-annotated identifiers (PEP 563 / forward refs like "queue.Queue[...]")
    loaded_names: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            loaded_names.add(node.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", node.value):
                loaded_names.add(tok)
        elif isinstance(node, ast.JoinedStr) and node not in format_spec_nodes:
            if not any(isinstance(v, ast.FormattedValue) for v in node.values):
                issues.append(f"F541 f-string without any placeholders in {rel}:{node.lineno}")
        elif isinstance(node, ast.ExceptHandler) and node.type is None:
            issues.append(f"E722 Do not use bare 'except:' in {rel}:{node.lineno}")

    # F401: unused top-level imports (skip __init__.py re-exports)
    if py_file.name != "__init__.py" and isinstance(tree, ast.Module):
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    if bound not in loaded_names:
                        issues.append(f"F401 Unused import '{bound}' in {rel}:{stmt.lineno}")
            elif isinstance(stmt, ast.ImportFrom):
                if stmt.module == "__future__":
                    continue
                for alias in stmt.names:
                    if alias.name == "*":
                        continue
                    bound = alias.asname or alias.name
                    if bound not in loaded_names:
                        issues.append(f"F401 Unused import '{bound}' in {rel}:{stmt.lineno}")

    return issues


def main() -> int:
    errors = []

    # 1. AST (enforcing Python 3.9 grammar compatibility), Ruff-equivalent & stdout-purity check
    for py_file in iter_python_files():
        src = py_file.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=str(py_file), feature_version=(3, 9))
        except SyntaxError as err:
            errors.append(f"SyntaxError (py39 target) in {py_file}: {err}")
            continue

        errors.extend(_check_ruff_equivalents(py_file, src, tree))

        if py_file.name in RUNTIME_STDIO_MODULES:
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
                    errors.append(f"Forbidden bare print() in {py_file}:{node.lineno} (use log_stderr instead)")

    # 2. JSON manifest syntax validation + package.json LAUNCH_KIT exclusion check
    for jf in JSON_FILES:
        if jf.is_file():
            try:
                parsed = json.loads(jf.read_text(encoding="utf-8"))
                if jf.name == "package.json":
                    pkg_files = parsed.get("files") or []
                    if any("LAUNCH_KIT" in str(x) for x in pkg_files):
                        errors.append("LAUNCH_KIT.md must not be listed in package.json 'files'")
            except Exception as err:
                errors.append(f"Invalid JSON in {jf}: {err}")

    # 3. Verify MANIFEST.in excludes LAUNCH_KIT.md and Dockerfile runs as non-root
    manifest_in = ROOT / "MANIFEST.in"
    if manifest_in.is_file():
        m_txt = manifest_in.read_text(encoding="utf-8")
        if "exclude LAUNCH_KIT.md" not in m_txt:
            errors.append("MANIFEST.in must explicitly 'exclude LAUNCH_KIT.md'")

    dockerfile = ROOT / "Dockerfile"
    if dockerfile.is_file():
        d_txt = dockerfile.read_text(encoding="utf-8")
        if "AS builder" not in d_txt or "USER mcpuser" not in d_txt:
            errors.append("Dockerfile must use multi-stage build and run as non-root USER mcpuser")

    # 4. JS syntax check if node is available
    for jsf in JS_FILES:
        if jsf.is_file():
            try:
                res = subprocess.run(["node", "--check", str(jsf)], capture_output=True, text=True, timeout=15)
                if res.returncode != 0:
                    errors.append(f"JS syntax error in {jsf}: {res.stderr.strip()}")
            except FileNotFoundError:
                pass

    # 5. Secret & personal-data scan across all tracked source files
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

    sys.stdout.write("All lint, AST (F401/F541/E722/W291-293), stdout-purity, packaging, Dockerfile, JSON, JS, and secret checks passed!\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
