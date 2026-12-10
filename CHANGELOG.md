# Changelog

All notable changes to **msa-blogger-mcp** are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.4.0] - 2026-12-10

### Added
- **Smart Markdown-to-Blogger-HTML Pipeline:**
  - `contentFormat: "html" | "markdown"` (`content_format`) support in `create_post` and `update_post` (responsive horizontal-scroll tables, HTML-escaped code blocks, deterministic TOC heading IDs, and Blogger HTML sanitization).
  - Standalone `preview_formatted_html` tool with instant SEO health report.
- **Pre-Publish SEO & Blogger Theme Conflict Linter (`audit_post_html`):**
  - Checks raw HTML or live `post_id` for duplicate/body `<h1>` tags, skipped heading levels, missing `<img>` `alt` attributes, unsecured `http://` or empty links, reading time/word count, 140-149 char Search Description suggestions, and unscoped inline `<style>` global selectors (`p`, `li`, `body`, etc.).
- **Optional Pluggable Image Upload Bridge (`upload_image_asset`):**
  - Supports Provider A: GitHub + jsDelivr CDN (`IMAGE_GITHUB_REPO`, `IMAGE_GITHUB_TOKEN`, `IMAGE_GITHUB_BRANCH`) and Provider B: ImgBB (`IMGBB_API_KEY`) with local EXIF/C2PA metadata stripping and graceful setup instructions when unconfigured.
- **Native MCP Resources & MCP Prompts:**
  - MCP Resources & Templates: `blogger://blogs`, `blogger://blog/{blogId}/recent-posts`, `blogger://blog/{blogId}/labels`, and `blogger://memory`.
  - MCP Prompts: `draft_seo_article`, `audit_and_optimize_post`, and `content_gap_planner`.
- **Multi-Blog Aliases, Local Markdown/JSON Backups & Safe Bulk Operations:**
  - Multi-blog alias resolution via `BLOGGER_BLOG_ALIASES` (JSON or `alias=blogId` pairs) or `aliases.json`.
  - `export_post_to_markdown` (YAML frontmatter + Markdown) and `backup_blog` (paginated Markdown/JSON export + `backup-index.json` with path-traversal protection).
  - Dry-run-first bulk tools: `bulk_manage_labels` and `bulk_find_replace` (`dry_run: true` by default with snippet/label diffs).
- **Production Deployment, OIDC Trusted Publishing & Launch Kit:**
  - `MCP_HTTP_AUTH_TOKEN` Bearer auth support on localhost-default Streamable HTTP (`/mcp`), non-root multi-stage `Dockerfile` (`USER mcpuser`) + `.dockerignore`, Dependabot config, OIDC Trusted Publishing + provenance workflows in `release.yml`, and `LAUNCH_KIT.md` (excluded from published packages).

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
