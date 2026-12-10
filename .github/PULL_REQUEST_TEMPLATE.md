## Summary
Briefly describe what this Pull Request changes and why.

## Related Issue
Fixes #

## Verification Checklist
- [ ] Ran `python3 scripts/lint.py` (or `ruff check src tests scripts`) with zero errors.
- [ ] Ran `pytest -v` (or `python3 -m unittest discover -s tests -v`) with 100% pass rate.
- [ ] Preserved pure `stdout` JSON-RPC framing (all diagnostic logs use `log_stderr`).
- [ ] Confirmed zero hardcoded secrets, tokens, personal domains, or local machine paths in `git diff`.
- [ ] Updated `README.md` / `CHANGELOG.md` if user-facing tools or flags changed.
