# Changelog

All notable changes to **msa-blogger-mcp** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.3.0] - 2026-12-10

### Added
- **Complete Google Blogger API v3 Toolset (29 MCP Tools):**
  - Blog discovery: `list_blogs`, `get_blog_info` (lookup by `blog_id` or `blog_url`).
  - Post management: `list_posts` (status/label filters, `page_token`, token-efficient excerpts), `search_posts`, `get_post` (by ID or URL path), `create_post`, `update_post` (safe partial `PATCH`), `publish_post`, `revert_post_to_draft`, `delete_post`.
  - Page management: `list_pages`, `get_page`, `create_page`, `update_page`, `delete_page`.
  - Content utilities: `list_labels` (frequency-ranked taxonomy aggregation) and `list_comments` (read-only moderation view).
- **AI-Safe Guardrails & MCP Annotations:**
  - `create_post` and `create_page` default to `is_draft: true`.
  - `dry_run: true` preview support across write/destructive tools (`create_post`, `update_post`, `publish_post`, `revert_post_to_draft`, `delete_post`, `create_page`, `update_page`, `delete_page`).
  - Explicit `confirm: true` guardrail required on `delete_post` and `delete_page`.
  - Standard MCP Tool Annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) and strict input schema validation (`additionalProperties: false`).
- **2-Minute Guided Auth CLI (`msa-blogger-mcp auth` / `--setup`):**
  - Automatic browser callback + headless/Termux copy-paste fallback (`--manual`), automatic blog discovery, `0600` credential storage in `~/.config/msa-blogger-mcp/`, and `--print-env` output.
- **Resilient API Client:**
  - Automatic exponential backoff + jitter on HTTP `429` and `5xx` errors, transparent `401` token refresh retry, strict `stderr`-only logging, and actionable Google API error guidance.
- **CI/CD, Tests & Open-Source Standards:**
  - Mocked unit & integration test suite (`tests/test_msa_blogger_mcp.py`), static/secret linter (`scripts/lint.py`), multi-OS GitHub Actions (`ci.yml`, `release.yml`), `CONTRIBUTING.md`, `SECURITY.md`, issue/PR templates, `server.json`, and `smithery.yaml`.
  - Native AntiGem Plugin (`antigem-plugin/`) upgraded to full `v1.3.0` parity (31 native plugin tools + 2 skills).

## [1.2.0] - 2026-12-10

### Added
- Native **AntiGem Plugin** (`antigem-plugins.json` + `antigem-plugin/` MV3 service worker + `/plu:` skills `blogger_setup` and `blogger_automation`) for 1-tap Android installation with zero Python or Node required.

## [1.1.0] - 2026-12-10

### Added
- Zero-dependency universal `npx` Node.js launcher (`package.json` + `bin/`), standalone `run.py`, `Dockerfile`, zero-file environment OAuth (`BLOGGER_CLIENT_ID`/`BLOGGER_CLIENT_SECRET`/`BLOGGER_REFRESH_TOKEN`), and built-in **Streamable HTTP (`/mcp`)** + **Legacy SSE (`/sse`)** transports with optional Bearer `MCP_API_KEY`.

## [1.0.0] - 2026-12-09

### Added
- Initial open-source Python MCP stdio server with Google Blogger draft creation/scheduling, C2PA/EXIF/XMP metadata-free GitHub/jsDelivr image & SVG upload, persistent `BLOGGER_MEMORY.md` (`blogger://memory`), and social post deduplication/404 URL auditing.
