# msa-blogger-mcp

[![CI](https://github.com/Shoikat108/msa-blogger-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/Shoikat108/msa-blogger-mcp/actions/workflows/ci.yml)
[![Latest Release](https://img.shields.io/github/v/release/Shoikat108/msa-blogger-mcp?color=00A86B)](https://github.com/Shoikat108/msa-blogger-mcp/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-success.svg)](#)
[![MCP Compatible](https://img.shields.io/badge/MCP-stdio%20%7C%20HTTP%20%7C%20SSE%20%7C%20AntiGem-f97316.svg)](https://modelcontextprotocol.io)

A **production-grade, zero-dependency Model Context Protocol (MCP) server** for **Google Blogger API v3** — complete with **29 AI-safe tools** covering blog discovery, posts, static pages, label taxonomy, comment moderation, metadata-free GitHub/jsDelivr image & SVG CDN hosting, persistent blog memory, and social URL 404 auditing.

Runs out of the box across **Windows, macOS, Linux, Termux, Android (AntiGem Native Plugin & `npx`), and Docker** with **zero external Python or npm runtime dependencies**.

---

## Architecture

```mermaid
flowchart LR
    Client["AI Client (Claude / Cursor / VS Code / AntiGem)"]
    MCP["msa-blogger-mcp (Local Validation, dry_run & OAuth Auto-Refresh)"]
    Storage["Local Config (~/.config/msa-blogger-mcp/ 0600)"]
    Blogger["Google Blogger API v3 (Blogs, Posts, Pages, Comments)"]
    CDN["GitHub + jsDelivr CDN (EXIF/C2PA-Stripped Images & SVGs)"]

    Client <-->|"MCP JSON-RPC (stdio / HTTP / SSE)"| MCP
    MCP <-->|"Read/Refresh Tokens & Memory"| Storage
    MCP <-->|"HTTPS + 429/5xx Retry"| Blogger
    MCP <-->|"Optional Media Upload"| CDN
```

---

## Why `msa-blogger-mcp`?

- **Complete Blogger API v3 Coverage (29 Tools + 1 Resource):** Manage blogs, posts (`LIVE`/`DRAFT`/`SCHEDULED`), static pages, SEO label frequency, and comments without leaving your AI editor.
- **AI-Safe Guardrails Built In:**
  - `create_post` and `create_page` default to **`is_draft: true`** so AI never publishes unfinished drafts accidentally.
  - **`dry_run: true`** previews outgoing payloads on `create_post`, `update_post`, `publish_post`, `revert_post_to_draft`, `delete_post`, `create_page`, `update_page`, and `delete_page` without making network write calls.
  - **`update_post` & `update_page` use safe partial `PATCH`** so omitted fields (`title`, `html_content`, `labels`, `custom_meta_data`) are never wiped.
  - **`delete_post` & `delete_page` require `confirm: true`** before executing deletion.
  - **MCP Tool Annotations** (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) and strict input schema validation (`additionalProperties: false`).
- **Resilient & Token-Efficient:** Automatic exponential backoff on HTTP `429`/`5xx`, transparent `401` OAuth token refresh, actionable Google Cloud error guidance, compact excerpts by default (`include_body: false`), and strict `stderr`-only logging.
- **Universal Runtime:** Works via **`npx`**, **`uvx`**, **`pip`**, **`python3 run.py`**, **Native AntiGem Plugin**, **Streamable HTTP (`/mcp`)**, **Legacy SSE (`/sse`)**, and **Docker**.

---

## 2-Minute Setup Guide (Windows, macOS, Linux & Termux)

### Step 1: Enable Blogger API v3 & Create Desktop OAuth Client (90 seconds)
1. Open [Google Cloud Console — Blogger API v3](https://console.cloud.google.com/apis/library/blogger.googleapis.com) and click **Enable**.
2. Go to **APIs & Services → OAuth consent screen**, choose **External** (or Internal), and add your Google email under **Test users**.
3. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**, select **Desktop app**, and download the JSON file (or copy the Client ID & Client Secret).

### Step 2: Run One-Command Interactive Auth (`msa-blogger-mcp auth`) (30 seconds)

Run any one of the commands below depending on what you have installed:

```bash
# Via npx (Windows, macOS, Linux, Android Termux; --allow-git=all supports npm 12+)
npx -y --allow-git=all github:Shoikat108/msa-blogger-mcp auth

# Via uvx (Python uv)
uvx --from git+https://github.com/Shoikat108/msa-blogger-mcp msa-blogger-mcp auth

# Headless SSH / Termux (paste redirect URL from any phone/laptop browser):
npx -y --allow-git=all github:Shoikat108/msa-blogger-mcp auth --manual --print-env
```

What `msa-blogger-mcp auth` does automatically:
1. Guides you through OAuth login via a temporary local `127.0.0.1` callback server (plus simultaneous copy-paste fallback for Termux/headless SSH).
2. Exchanges the code for a `refresh_token` and saves credentials securely in **`~/.config/msa-blogger-mcp/token.json`** with **`0600` permissions**.
3. Auto-discovers your Blogger blogs (`list_blogs`) and saves your default `BLOGGER_BLOG_ID` in `~/.config/msa-blogger-mcp/config.env`.

---

## Plug-and-Play Client Configurations

### 1. Native AntiGem Plugin (Android — 1-Tap Install, Zero Python/Node Required!)

1. Open AntiGem → **Settings → Custom AntiGem Plugins → Repositories → Add Repository**.
2. Enter `Shoikat108/msa-blogger-mcp` and tap **MSA Blogger MCP → Install** (or download `msa-blogger-mcp.zip` from [Releases](https://github.com/Shoikat108/msa-blogger-mcp/releases/latest) → **Install ZIP**).
3. Enable it under **MCP Settings → Custom AntiGem Plugin MCP → MSA Blogger MCP**.
4. Run `/plu:msa-blogger-mcp:blogger_setup` in chat (supports 1-call `blogger_configure({ "import_from_dir": "~/.config/msa-blogger-mcp" })`).

### 2. Claude Desktop / Cursor / Windsurf / Cline / AntiGem (`stdio`)

If you ran `msa-blogger-mcp auth`, tokens are loaded automatically from `~/.config/msa-blogger-mcp/`:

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
        "GITHUB_TOKEN": "OPTIONAL_GITHUB_PAT_FOR_IMAGE_CDN",
        "GITHUB_REPO": "your-username/your-blog-images-repo"
      }
    }
  }
}
```
*(Prefer `uvx` without Node.js? Replace `"command": "npx", "args": [...]` with `"command": "uvx", "args": ["--from", "git+https://github.com/Shoikat108/msa-blogger-mcp", "msa-blogger-mcp"]`.)*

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

### 4. Streamable HTTP (`/mcp`) & Legacy SSE (`/sse`) / Docker

```bash
# Local HTTP + SSE server with Bearer API key protection
msa-blogger-mcp --transport http --host 127.0.0.1 --port 8765 --api-key YOUR_SECRET_KEY
```
- **Streamable HTTP:** `POST http://127.0.0.1:8765/mcp`
- **Legacy SSE:** `GET http://127.0.0.1:8765/sse` (`POST /messages?sessionId=...`)
- **Health Check:** `GET http://127.0.0.1:8765/health`

---

## Complete MCP Tools Reference (29 Tools + 1 Resource)

### A. Blog Discovery (2)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `list_blogs` | `readOnly` | *(none)* | List all Blogger blogs on your account (`blog_id`, `name`, `url`, `posts_count`, `pages_count`) |
| `get_blog_info` | `readOnly` | `blog_id?`, `blog_url?` | Get blog metadata, post/page totals, and locale by ID or public URL |

### B. Post Management (11)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `list_posts` | `readOnly` | `status?` (`all`\|`live`\|`draft`\|`scheduled`), `labels?`, `max_results?`, `page_token?`, `order_by?`, `include_body?`, `blog_id?` | List posts with filters, pagination, and compact excerpts |
| `search_posts` | `readOnly` | **`query`**, `max_results?`, `order_by?`, `include_body?`, `blog_id?` | Full-text search across blog posts |
| `get_post` | `readOnly` | `post_id?`, `path?`, `include_body?`, `verbose?`, `blog_id?` | Fetch a single post (including drafts/scheduled) by ID or URL path |
| `create_post` | `is_draft=true` default, `dry_run` | **`title`**, **`html_content`**, `labels?`, `is_draft?` (`true`), `publish_date_iso?`, `custom_meta_data?`, `reader_comments?`, `dry_run?`, `blog_id?` | Create a draft, scheduled, or live post safely |
| `update_post` | Partial `PATCH`, `dry_run` | **`post_id`**, `title?`, `html_content?`, `labels?`, `published?`, `custom_meta_data?`, `reader_comments?`, `dry_run?`, `blog_id?` | Patch only specified fields without wiping omitted metadata |
| `publish_post` | `idempotent`, `dry_run` | **`post_id`**, `publish_date_iso?`, `dry_run?`, `blog_id?` | Publish a draft immediately or schedule for a future RFC 3339 date |
| `revert_post_to_draft` | `idempotent`, `dry_run` | **`post_id`**, `dry_run?`, `blog_id?` | Safely unpublish/unschedule a post back to `DRAFT` |
| `delete_post` | `destructive`, **`confirm=true`**, `dry_run` | **`post_id`**, `confirm?`, `use_trash?`, `dry_run?`, `blog_id?` | Permanently delete (or move to trash) a post; blocked unless `confirm: true` |
| `create_blogger_post` | `is_draft=true`, `dry_run` | **`title`**, **`html_content`**, `labels?`, `publish_date_iso?`, `dry_run?` | Workflow alias returning human-readable Draft ID & Blogger Edit URL |
| `schedule_blogger_post` | `idempotent` | **`post_id`**, **`publish_date_iso`** | Workflow alias scheduling an existing draft |
| `list_recent_posts` | `readOnly` | `max_results?` (`5`) | Concise bulleted list of recent posts |

### C. Static Page Management (5)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `list_pages` | `readOnly` | `status?` (`all`\|`live`\|`draft`), `max_results?`, `page_token?`, `include_body?`, `blog_id?` | List static pages (About, Contact, Privacy Policy, etc.) |
| `get_page` | `readOnly` | **`page_id`**, `include_body?`, `blog_id?` | Fetch a static page by `page_id` |
| `create_page` | `is_draft=true` default, `dry_run` | **`title`**, **`html_content`**, `is_draft?` (`true`), `dry_run?`, `blog_id?` | Create a static page safely as draft by default |
| `update_page` | Partial `PATCH`, `dry_run` | **`page_id`**, `title?`, `html_content?`, `publish?`, `revert?`, `dry_run?`, `blog_id?` | Patch static page title/content or publish/revert status |
| `delete_page` | `destructive`, **`confirm=true`**, `dry_run` | **`page_id`**, `confirm?`, `use_trash?`, `dry_run?`, `blog_id?` | Delete a static page; blocked unless `confirm: true` |

### D. Taxonomy & Moderation Utilities (2)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `list_labels` | `readOnly` | `status?` (`all`\|`live`\|`draft`\|`scheduled`), `blog_id?` | Aggregate all post labels sorted by post count for SEO consistency |
| `list_comments` | `readOnly` | `post_id?`, `status?` (`live`\|`pending`\|`spam`\|`emptied`), `max_results?`, `page_token?`, `blog_id?` | Read-only comment moderation listing per post or blog-wide |

### E. Metadata-Free Media CDN, Persistent Memory & Social Audit (9)

| Tool | Safety | Parameters | Description |
|---|---|---|---|
| `upload_image` | Sanitized Upload | **`image_path`**, `delete_after_upload?` (`true`) | Strip EXIF/XMP/IPTC/C2PA metadata from PNG/JPEG/WebP/SVG -> GitHub/jsDelivr CDN |
| `upload_svg_diagram` | Sanitized Upload | **`svg_code`**, **`filename`** | Strip XML comments & `<metadata>` from raw SVG -> GitHub/jsDelivr CDN |
| `read_blog_memory` | `readOnly` | *(none)* | Read persistent local `BLOGGER_MEMORY.md` |
| `append_blog_memory` | Local Write | **`entry`** | Append a timestamped entry to `BLOGGER_MEMORY.md` |
| `update_blog_memory` | Local Write + `.bak` | **`content`** | Replace `BLOGGER_MEMORY.md` with automatic `.bak` backup |
| `get_unshared_fb_posts` | `readOnly` | `limit?` (`50`), `status_filter?` (`ALL`\|`LIVE`\|`SCHEDULED`) | Return Blogger posts not yet recorded in `fb_shared.json` |
| `audit_fb_blogger_urls` | `readOnly` | **`urls`** (`string[]`) | Classify social post links (`KEEP_ACTIVE_BLOGGER` vs `DELETE_DEAD_BLOGGER_POST` 404) |
| `download_image_for_fb` | Local Write | **`image_url`**, `filename?` | Download raster featured image, strip metadata, save to `fb_tmp/` |
| `mark_fb_shared` | `idempotent` | **`post_id`**, `title?`, `blog_url?`, `fb_scheduled_time?`, `cleanup_image_path?` | Lock shared post ID against duplicate social posts & clean temp image |

### Resource (1)
- `blogger://memory` (`text/markdown`) — Exposes persistent `BLOGGER_MEMORY.md` guidelines and post log.

---

## Real-World Prompt Examples

Once connected to Claude Desktop, Cursor, VS Code, or AntiGem, try typing:

1. **Draft an SEO Tutorial Safely (Never Auto-Publishes):**
   > *"Check my existing categories with `list_labels`, draft a 1,200-word clean HTML tutorial on 'AutoCAD Paper Space Viewport Scaling in 4 Steps' using matching labels, and save it safely as a Blogger draft via `create_post`."*
2. **Batch-Standardize Labels Without Touching HTML Content:**
   > *"List my last 5 posts with `list_posts`, preview adding the label `Engineering Guide` to any AutoCAD post using `update_post` with `dry_run: true`, and apply the patch after showing me the preview."*
3. **Audit Drafts, Static Pages & Broken Social Links:**
   > *"Show me all unfinished drafts (`list_posts` with `status: 'draft'`), check my static pages (`list_pages`), and audit these 5 URLs from our Facebook Page with `audit_fb_blogger_urls` to see if any point to deleted 404 posts."*

---

## Troubleshooting FAQ

| Symptom / Error | Cause | Exact Fix |
|---|---|---|
| `Blogger API v3 is not enabled in your Google Cloud project (HTTP 403)` | Blogger API v3 is disabled on your Google Cloud project | Open [Blogger API Library](https://console.cloud.google.com/apis/library/blogger.googleapis.com), click **Enable**, wait 60s, and retry |
| `Google OAuth refresh token has expired or been revoked (invalid_grant)` | Google OAuth Consent Screen is in "Testing" mode (7-day token expiry) or access was revoked | Run `msa-blogger-mcp auth` to re-authorize; optionally set your Google Cloud OAuth app to **In production** (personal use needs no verification for your own account) |
| `Blog not found (HTTP 404)` | `BLOGGER_BLOG_ID` is missing or set to the URL instead of the numeric ID | Call the `list_blogs` tool (or check `https://www.blogger.com/blog/posts/<NUMERIC_ID>`) and update `BLOGGER_BLOG_ID` |
| `npm error code EALLOWGIT` on npm 12+ | npm 12 blocks git URLs unless `--allow-git=all` is passed | Include `"--allow-git=all"` in `npx` args (as shown above), or use `uvx` / `pip install git+https://github.com/Shoikat108/msa-blogger-mcp.git` |
| `Safety guardrail blocked delete_post` | AI attempted deletion without explicit confirmation | Pass `dry_run: true` to inspect first, then pass `confirm: true` (and optionally `use_trash: true`) |

---

## Security & Community

- **Credentials Stay Local:** OAuth tokens are stored locally in `~/.config/msa-blogger-mcp/` (`0600` permissions) and blocked by `.gitignore`. See [SECURITY.md](SECURITY.md).
- **Contributing & Tests:** Run `pytest -v` (or `python3 -m unittest discover -s tests -v`) and `python3 scripts/lint.py` with zero live credentials needed. See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## License

MIT License. Copyright (c) 2026 [Shoikat108](https://github.com/Shoikat108). See [LICENSE](LICENSE).
