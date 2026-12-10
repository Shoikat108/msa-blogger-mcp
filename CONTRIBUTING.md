# Contributing to msa-blogger-mcp

Thank you for your interest in improving **msa-blogger-mcp**! Contributions of bug fixes, documentation improvements, tests, and safe Blogger API enhancements are welcome.

## Design Principles

1. **Zero External Runtime Dependencies:** Keep runtime code in `src/msa_blogger_mcp/` on the Python 3.9+ standard library (`urllib`, `json`, `struct`, `http.server`, `pathlib`) so `uvx`, `npx`, Termux, Windows, macOS, and Linux run out of the box with zero C-extension build issues.
2. **Pure Stdout Framing:** Never use bare `print()` in `server.py` or `client.py`. All logs and diagnostics must write strictly to `sys.stderr` via `log_stderr()`.
3. **AI-Safe Guardrails First:** Write/destructive tools must support `dry_run: true`, default creations to `is_draft: true`, require `confirm: true` before permanent deletion, and validate inputs strictly (`additionalProperties: false`).
4. **Zero Leaked Secrets:** Never include real API keys, Blog IDs, OAuth tokens, personal domains, or machine-specific paths in code, tests, or commits.

## Local Development Setup

```bash
git clone https://github.com/Shoikat108/msa-blogger-mcp.git
cd msa-blogger-mcp

# Optional virtual environment with dev tools (pytest, ruff, build)
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Running Tests & Quality Checks

All unit and integration tests use mocked HTTP responses and require **no live Google or GitHub credentials**:

```bash
# Run test suite (works with pytest OR stdlib unittest)
pytest -v
# or without external packages:
python3 -m unittest discover -s tests -v

# Run static linter, stdout-purity & secret checks
ruff check src tests scripts
python3 scripts/lint.py
```

## Pull Request Checklist

- [ ] Tests added or updated in `tests/test_msa_blogger_mcp.py` for new functionality.
- [ ] `python3 scripts/lint.py` and test suite pass 100%.
- [ ] If MCP tools changed, `README.md` tool tables and `antigem-plugin/` (if applicable) are updated.
- [ ] Zero secrets, personal domains, or hardcoded paths in `git diff`.
