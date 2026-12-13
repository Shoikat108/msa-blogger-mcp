# msa-blogger-mcp

[![CI](https://github.com/Shoikat108/msa-blogger-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/Shoikat108/msa-blogger-mcp/actions/workflows/ci.yml)
[![M8ven Score](https://m8ven.ai/badge/mcp/shoikat108-msa-blogger-mcp-4mvj3w?v=0f986a0b25b742fa3e085d96a45be5fd)](https://m8ven.ai/mcp/shoikat108-msa-blogger-mcp-4mvj3w?s=readme)
[![Latest Release](https://img.shields.io/github/v/release/Shoikat108/msa-blogger-mcp?color=00A86B)](https://github.com/Shoikat108/msa-blogger-mcp/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-success.svg)](#)
[![MCP Compatible](https://img.shields.io/badge/MCP-36%20Tools%20%7C%204%20Resources%20%7C%203%20Prompts-f97316.svg)](https://modelcontextprotocol.io)

A **production-grade, zero-dependency Model Context Protocol (MCP) server** for **Google Blogger API v3** with **36 AI-safe tools**, **4 MCP Resources**, and **3 MCP Prompts**: Markdown-to-Blogger-HTML conversion, pre-publish SEO & CSS theme-conflict linting, multi-blog aliases, posts, static pages, label taxonomy, comment moderation, local YAML-frontmatter Markdown backups, dry-run-first bulk updates, and an optional GitHub/jsDelivr or ImgBB image upload bridge.

Runs out of the box across **Windows, macOS, Linux, Termux, Android (AntiGem Native Plugin & `npx`), and non-root Docker** with **zero external Python or npm runtime dependencies**.

---

## Architecture

```mermaid
flowchart LR
    Client["AI Client (Claude / Cursor / VS Code / AntiGem)"]
    MCP["msa-blogger-mcp (Markdown Engine, SEO Linter, Guardrails & OAuth Refresh)"]
    Storage["Local Config & Backups (~/.config/msa-blogger-mcp/ 0600)"]
    Blogger["Google Blogger API v3 (Blogs, Posts, Pages, Comments)"]
    Media["Pluggable Image Bridge (GitHub + jsDelivr CDN / ImgBB)"]

    Client <-->|"MCP Tools, Resources & Prompts (stdio / HTTP / SSE)"| MCP
    MCP <-->|"Tokens, Aliases, Memory & Markdown Backups"| Storage
    MCP <-->|"HTTPS + 429/5xx Backoff + 401 Auto-Refresh"| Blogger
    MCP <-->|"Optional EXIF/C2PA-Stripped Asset Upload"| Media
```

---

## Key Capabilities

- **Full Blogger API v3 + Multi-Blog Aliases:** Manage multiple blogs by numeric ID or friendly alias (`BLOGGER_BLOG_ALIASES='{"main":"123","docs":"456"}'`), posts (`LIVE`/`DRAFT`/`SCHEDULED`), static pages, label frequency counts, and read-only comments.
- **Smart Markdown-to-Blogger-HTML Pipeline:** Pass `contentFormat: "markdown"` to `create_post` or `update_post` (or preview via `preview_formatted_html`) to convert pipe tables into horizontal scroll containers, escape code blocks, generate deterministic heading IDs for TOC links, and sanitize unsafe `<script>`/handlers.
- **Pre-Publish SEO & Blogger Theme Conflict Linter (`audit_post_html`):** Audits raw HTML or an existing `post_id` for duplicate `<h1>` tags, skipped heading levels, missing `<img>` `alt` text, unsecured `http://` or empty links, word count/reading time, 140-149 char Search Description suggestions, and unscoped inline `<style>` global selectors (`p`, `li`, `body`) that break Blogger themes.
- **Optional Pluggable Image Upload Bridge (`upload_image_asset`):** Solves Blogger API v3's lack of native media upload by stripping EXIF/XMP/C2PA metadata locally and uploading to either **GitHub + jsDelivr CDN** (`IMAGE_GITHUB_REPO`, `IMAGE_GITHUB_TOKEN`) or **ImgBB** (`IMGBB_API_KEY`).
- **Local Backups & Safe Dry-Run Bulk Operations:** Export individual posts (`export_post_to_markdown`) or full blogs (`backup_blog` with `backup-index.json` and path-traversal protection), and batch-edit labels (`bulk_manage_labels`) or URLs/typos (`bulk_find_replace`) with `dry_run: true` enforced by default.
- **Native MCP Resources & MCP Prompts:** Browse `blogger://blogs`, `blogger://blog/{blogId}/recent-posts`, `blogger://blog/{blogId}/labels`, and `blogger://memory`, plus slash-command workflows `draft_seo_article`, `audit_and_optimize_post`, and `content_gap_planner`.

---

## 2-Minute Setup Guide (Windows, macOS, Linux & Termux)

### Step 1: Enable Blogger API v3 & Create Desktop OAuth Client (90 seconds)
1. Open [Google Cloud Console — Blogger API v3](https://console.cloud.google.com/apis/library/blogger.googleapis.com) and click **Enable**.
2. Go to **APIs & Services → OAuth consent screen**, choose **External** (or Internal), and add your Google email under **Test users**.
3. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**, select **Desktop app**, and download the JSON file (or copy the Client ID & Client Secret).

### Step 2: Run One-Command Interactive Auth (`msa-blogger-mcp auth`) (30 seconds)

```bash
# Via npx (Windows, macOS, Linux, Android Termux; --allow-git=all supports npm 12+)
npx -y --allow-git=all github:Shoikat108/msa-blogger-mcp auth

# Via uvx (Python uv)
uvx --from git+https://github.com/Shoikat108/msa-blogger-mcp msa-blogger-mcp auth

# Headless SSH / Termux (paste redirect URL from any browser):
npx -y --allow-git=all github:Shoikat108/msa-blogger-mcp auth --manual --print-env
```

`msa-blogger-mcp auth` automatically saves your refresh token in **`~/.config/msa-blogger-mcp/token.json`** with **`0600` permissions** and discovers your default `BLOGGER_BLOG_ID`.

---

## Plug-and-Play Client Configurations

### 1. Native AntiGem Plugin (Android — 1-Tap Install)
1. Open AntiGem → **Settings → Custom AntiGem Plugins → Repositories → Add Repository**.
2. Enter `Shoikat108/msa-blogger-mcp` and tap **MSA Blogger MCP → Install** (or download `msa-blogger-mcp.zip` from [Releases](https://github.com/Shoikat108/msa-blogger-mcp/releases/latest) → **Install ZIP**).
3. Enable it under **MCP Settings → Custom AntiGem Plugin MCP → MSA Blogger MCP**.

### 2. Claude Desktop / Cursor / Windsurf / Cline / AntiGem (`stdio`)

```json
{
  "mcpServers": {
    "msa-blogger-mcp": {
      "command": "npx",
      "args": [
        "-y",
        "--allow-git=all",
        "github:Shoikat108/msa-blogger-mcp"
      ],
      "env": {
        "BLOGGER_BLOG_ID": "YOUR_NUMERIC_BLOG_ID",
        "BLOGGER_BLOG_ALIASES": "{\"main\":\"YOUR_NUMERIC_BLOG_ID\"}",
        "IMAGE_GITHUB_REPO": "your-username/your-blog-images-repo",
        "IMAGE_GITHUB_TOKEN": "OPTIONAL_GITHUB_PAT_FOR_IMAGE_CDN"
      }
    }
  }
}
```
*(Prefer `uvx`? Use `"command": "uvx", "args": ["--from", "git+https://github.com/Shoikat108/msa-blogger-mcp", "msa-blogger-mcp"]`.)*

### 3. VS Code (`.vscode/mcp.json`)

```json
{
  "servers": {
    "msa-blogger-mcp": {
      "type": "stdio",
      "command": "npx",
      "args": [
        "-y",
        "--allow-git=all",
        "github:Shoikat108/msa-blogger-mcp"
      ],
      "env": {
        "BLOGGER_BLOG_ID": "YOUR_NUMERIC_BLOG_ID"
      }
    }
  }
}
```

### 4. Dual-Transport Streamable HTTP (`/mcp`) & Non-Root Docker

Bound strictly to `127.0.0.1` by default for security; set `MCP_HTTP_AUTH_TOKEN` when exposing over a network:

```bash
# Local Streamable HTTP + SSE server
MCP_HTTP_AUTH_TOKEN="your-secret-token" msa-blogger-mcp --transport http --host 127.0.0.1 --port 8765

# Production multi-stage non-root Docker container (UID 10001 mcpuser)
docker build -t msa-blogger-mcp .
docker run -d -p 127.0.0.1:8765:8765 \
  -e BLOGGER_BLOG_ID="YOUR_NUMERIC_BLOG_ID" \
  -e BLOGGER_CLIENT_ID="YOUR_GOOGLE_CLIENT_ID" \
  -e BLOGGER_CLIENT_SECRET="YOUR_GOOGLE_CLIENT_SECRET" \
  -e BLOGGER_REFRESH_TOKEN="YOUR_GOOGLE_REFRESH_TOKEN" \
  -e MCP_HTTP_AUTH_TOKEN="your-secret-token" \
  msa-blogger-mcp
```

---

## Complete MCP Reference (36 Tools, 4 Resources & 3 Prompts)

### A. Blog Discovery & Multi-Blog Aliases (2)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `list_blogs` | `readOnly` | *(none)* | List accessible Blogger blogs (`blog_id`, `name`, `url`, post/page counts) and configured aliases |
| `get_blog_info` | `readOnly` | `blog_id?` (ID or alias), `blog_url?` | Fetch blog metadata, post/page counts, and locale |

### B. Post Management & Markdown Pipeline (11)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `list_posts` | `readOnly` | `status?`, `labels?`, `max_results?`, `page_token?`, `order_by?`, `include_body?`, `blog_id?` | List posts with filters, pagination, and compact excerpts |
| `search_posts` | `readOnly` | **`query`**, `max_results?`, `order_by?`, `include_body?`, `blog_id?` | Full-text search across blog posts |
| `get_post` | `readOnly` | `post_id?`, `path?`, `include_body?`, `verbose?`, `blog_id?` | Retrieve a post (including drafts/scheduled) by ID or URL path |
| `create_post` | `is_draft=true` default, `dry_run` | **`title`**, **`html_content`**, `contentFormat?` (`html`\|`markdown`), `labels?`, `is_draft?` (`true`), `publish_date_iso?`, `custom_meta_data?`, `reader_comments?`, `dry_run?`, `blog_id?` | Create a draft, scheduled, or live post from HTML or Markdown |
| `update_post` | Partial `PATCH`, `dry_run` | **`post_id`**, `title?`, `html_content?`, `contentFormat?` (`html`\|`markdown`), `labels?`, `published?`, `custom_meta_data?`, `reader_comments?`, `dry_run?`, `blog_id?` | Patch only specified fields without wiping omitted metadata |
| `publish_post` | `idempotent`, `dry_run` | **`post_id`**, `publish_date_iso?`, `dry_run?`, `blog_id?` | Publish a draft immediately or schedule for a future RFC 3339 date |
| `revert_post_to_draft` | `idempotent`, `dry_run` | **`post_id`**, `dry_run?`, `blog_id?` | Unpublish/unschedule a post back to `DRAFT` |
| `delete_post` | `destructive`, **`confirm=true`**, `dry_run` | **`post_id`**, `confirm?`, `use_trash?`, `dry_run?`, `blog_id?` | Delete (or trash) a post; blocked unless `confirm: true` |
| `create_blogger_post` | `is_draft=true`, `dry_run` | **`title`**, **`html_content`**, `labels?`, `publish_date_iso?`, `dry_run?` | Workflow alias returning Draft ID & Blogger Edit URL |
| `schedule_blogger_post` | `idempotent` | **`post_id`**, **`publish_date_iso`** | Workflow alias scheduling an existing draft |
| `list_recent_posts` | `readOnly` | `max_results?` (`5`), `blog_id?` | Concise bulleted list of recent posts |

### C. Content Engineering, SEO Linter & Pluggable Image Bridge (3)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `preview_formatted_html` | `readOnly` | **`content`**, `contentFormat?` (`markdown`\|`html`), `sanitize?` (`true`), `include_seo_audit?` (`true`) | Render Markdown into sanitized Blogger HTML (scroll tables, TOC heading IDs, escaped code) + SEO score |
| `audit_post_html` | `readOnly` | `html_content?`, `post_id?`, `content_format?`, `title?`, `custom_meta_data?`, `blog_id?` | Check duplicate H1s, skipped heading levels, missing `img alt`, `http://`/empty links, reading time, meta length & unscoped `<style>` selectors |
| `upload_image_asset` | Sanitized Upload | `image_path?`, `image_base64?`, `filename?`, `provider?` (`auto`\|`github`\|`imgbb`), `alt_text?`, `delete_after_upload?` (`false`) | Upload EXIF/C2PA-stripped images via GitHub+jsDelivr (`IMAGE_GITHUB_*`) or ImgBB (`IMGBB_API_KEY`) |

### D. Local Markdown Backups & Safe Dry-Run Bulk Operations (4)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `export_post_to_markdown` | Path-checked | **`post_id`**, `output_dir?`, `blog_id?` | Export a post with YAML frontmatter + clean Markdown body |
| `backup_blog` | Path-checked | **`output_dir`**, `status?`, `format?` (`markdown`\|`json`), `max_posts?` (`200`), `blog_id?` | Paginate safely through posts and write local files + `backup-index.json` |
| `bulk_manage_labels` | **`dry_run=true` default** | `filter_label?`, `status?`, `add_labels?`, `remove_labels?`, `max_posts?` (`20`), `dry_run?` (`true`), `blog_id?` | Batch-add/remove labels across posts with preview diffs |
| `bulk_find_replace` | **`dry_run=true` default** | **`find`**, **`replace`**, `is_regex?` (`false`), `status?`, `filter_label?`, `max_posts?` (`20`), `dry_run?` (`true`), `blog_id?` | Preview or apply literal/regex snippet replacements across posts |

### E. Static Pages (5) & Taxonomy / Moderation Utilities (2)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `list_pages` | `readOnly` | `status?`, `max_results?`, `page_token?`, `include_body?`, `blog_id?` | List static Blogger pages |
| `get_page` | `readOnly` | **`page_id`**, `include_body?`, `blog_id?` | Retrieve a static page by ID |
| `create_page` | `is_draft=true` default, `dry_run` | **`title`**, **`html_content`**, `is_draft?` (`true`), `dry_run?`, `blog_id?` | Create a static page safely as draft by default |
| `update_page` | Partial `PATCH`, `dry_run` | **`page_id`**, `title?`, `html_content?`, `publish?`, `revert?`, `dry_run?`, `blog_id?` | Patch static page fields or publish/revert status |
| `delete_page` | `destructive`, **`confirm=true`**, `dry_run` | **`page_id`**, `confirm?`, `use_trash?`, `dry_run?`, `blog_id?` | Delete a static page; blocked unless `confirm: true` |
| `list_labels` | `readOnly` | `status?`, `blog_id?` | Aggregate all post labels ranked by frequency |
| `list_comments` | `readOnly` | `post_id?`, `status?`, `max_results?`, `page_token?`, `blog_id?` | Read-only comment moderation listing |

### F. Legacy Media CDN, Persistent Memory & Social Audit (9)
`upload_image`, `upload_svg_diagram`, `read_blog_memory`, `append_blog_memory`, `update_blog_memory`, `get_unshared_fb_posts`, `audit_fb_blogger_urls`, `download_image_for_fb`, `mark_fb_shared`.

---

## Native MCP Resources & Prompts

### MCP Resources (`resources/list`, `resources/templates/list`, `resources/read`)

| URI / Template | MIME Type | Description |
|---|---|---|
| `blogger://blogs` | `application/json` | List of accessible Blogger blogs (`id`, `name`, `url`, counts) and configured aliases |
| `blogger://blog/{blogId}/recent-posts` | `application/json` | Lightweight summary of the 15 most recent posts (`id`, `title`, `status`, `labels`, `url`, `updated`); supports numeric ID or alias |
| `blogger://blog/{blogId}/labels` | `application/json` | Deduplicated list of active labels with post counts; supports numeric ID or alias |
| `blogger://memory` | `text/markdown` | Persistent local `BLOGGER_MEMORY.md` guidelines and post log |

### MCP Prompts (`prompts/list`, `prompts/get`)

| Prompt | Arguments | Workflow |
|---|---|---|
| `draft_seo_article` | `topic` (req), `target_audience` (req), `language?`, `blog_id?` | Checks existing labels/posts, generates Blogger-safe HTML, runs `audit_post_html`, and saves as draft |
| `audit_and_optimize_post` | `post_id` (req), `blog_id?` | Fetches post, runs SEO/heading/alt/CSS conflict audit, and proposes a `dry_run` diff before patching |
| `content_gap_planner` | `blog_id?` | Analyzes recent posts and label distribution to suggest 5 follow-up tutorials with internal link anchors |

---

## Real-World Prompt Examples

1. **Write in Markdown & Save Safely as a Blogger Draft:**
   > *"Write a step-by-step tutorial on 'AutoCAD Paper Space Viewport Scaling' in Markdown with a comparison table and code block, run `preview_formatted_html` and `audit_post_html` to verify zero SEO warnings, and save it as a draft via `create_post` with `contentFormat: 'markdown'`."*
2. **Safe Bulk URL Migration Across Posts:**
   > *"Run `bulk_find_replace` on my `main` blog alias (`dry_run: true`) to preview replacing `http://old-cdn.example.com` with `https://cdn.example.com` across up to 20 posts, and show me the snippet diffs before applying."*
3. **Full Local Markdown Backup:**
   > *"Back up all LIVE and SCHEDULED posts from my blog into `~/blogger-backups/2026-12` as YAML-frontmatter Markdown files using `backup_blog`."*

---

## Troubleshooting FAQ

| Symptom / Error | Cause | Exact Fix |
|---|---|---|
| `Blogger API v3 is not enabled in your Google Cloud project (HTTP 403)` | Blogger API v3 is disabled on your Google Cloud project | Open [Blogger API Library](https://console.cloud.google.com/apis/library/blogger.googleapis.com), click **Enable**, wait 60s, and retry |
| `Google OAuth refresh token has expired or been revoked (invalid_grant)` | OAuth Consent Screen is in "Testing" mode (7-day expiry) or revoked | Run `msa-blogger-mcp auth` to re-authorize; set your OAuth app to **In production** for non-expiring personal tokens |
| `Unknown blog alias '...'` | Non-numeric `blog_id` passed without matching `BLOGGER_BLOG_ALIASES` | Call `list_blogs` to find your numeric ID or define `BLOGGER_BLOG_ALIASES='{"main":"123456"}'` |
| `Image upload bridge is not configured yet` | Neither GitHub CDN nor ImgBB env vars are set | Set `IMAGE_GITHUB_REPO` + `IMAGE_GITHUB_TOKEN` (for jsDelivr CDN) or `IMGBB_API_KEY` (for ImgBB) |
| `npm error code EALLOWGIT` on npm 12+ | npm 12 blocks git URLs unless `--allow-git=all` is passed | Include `"--allow-git=all"` in `npx` args, or use `uvx` / `pip install git+https://github.com/Shoikat108/msa-blogger-mcp.git` |

---

## Running Tests

`msa-blogger-mcp` uses Python's built-in `unittest` and `unittest.mock` with zero third-party packages or live credentials required:

```bash
python -m unittest discover -s tests -v
```

You can also run static AST, JSON, JS, and secret checks:

```bash
python scripts/lint.py
```

---

## Security & Community

- **Credentials Stay Local:** OAuth tokens are stored in `~/.config/msa-blogger-mcp/` (`0600` permissions) and excluded by `.gitignore`. See [SECURITY.md](SECURITY.md).
- **Contributing:** Pull requests are verified automatically on Python 3.10, 3.11, and 3.12 across Ubuntu, Windows, and macOS. See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## License

MIT License. Copyright (c) 2026 [Shoikat108](https://github.com/Shoikat108). See [LICENSE](LICENSE).
