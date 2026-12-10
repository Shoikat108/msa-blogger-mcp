# msa-blogger-mcp

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/downloads/)
[![MCP Compatible](https://img.shields.io/badge/MCP-stdio%20%7C%20HTTP%20%7C%20SSE-00A86B.svg)](https://modelcontextprotocol.io)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-success.svg)](#)

A **universal, zero-dependency Model Context Protocol (MCP) server** for automating **Google Blogger** publishing, scheduling, metadata-free GitHub/jsDelivr image & SVG hosting, persistent blog memory, and social cross-post deduplication/URL auditing.

Works out of the box across **Android (AntiGem, Termux, mobile MCP apps)**, **Desktop (Claude Desktop, Cursor, VS Code, Windsurf, Cline, Zed, Cherry Studio)**, and **Docker / Cloud servers** via **`npx`**, **`uvx`**, **`python3`**, **Streamable HTTP (`/mcp`)**, or **Legacy SSE (`/sse`)**.

---

## Universal Compatibility Matrix

| Environment / App | Recommended Connection | Transport |
|---|---|---|
| **AntiGem Plugin (Android — Native)** | **Settings → Custom AntiGem Plugins → Repositories → `Shoikat108/msa-blogger-mcp`** (or Install ZIP) | Native AntiGem Plugin (Zero Python/Node!) |
| **AntiGem MCP (`stdio`)** | `npx -y --allow-git=all github:Shoikat108/msa-blogger-mcp` or `python3 -m msa_blogger_mcp` | `stdio` or `http` |
| **Termux / Android MCP Apps** | `npx`, `pip install git+...`, `python3 run.py`, or local server `http://127.0.0.1:8765/mcp` | `stdio`, `http`, `sse` |
| **Claude Desktop (Win/macOS/Linux)** | `npx -y --allow-git=all github:Shoikat108/msa-blogger-mcp` or `uvx` | `stdio` |
| **Cursor / Windsurf / Cline / Zed** | `npx -y --allow-git=all github:Shoikat108/msa-blogger-mcp` or `uvx` | `stdio` |
| **VS Code (Copilot MCP)** | `npx`, `uvx`, or `http://127.0.0.1:8765/mcp` | `stdio` or `http` |
| **Web / Mobile URL-Only MCP Clients** | Docker / Cloud self-host -> `https://your-host/mcp` or `/sse` | Streamable HTTP & SSE |

> **Zero external dependencies:** Powered 100% by Python 3.9+ standard library (`urllib`, `json`, `struct`, `http.server`). The `npx` launcher is a tiny zero-dependency Node bridge that automatically finds `python3` / `python` / `py -3` on Android, Windows, macOS, and Linux.

---

## MCP Tools & Resources

### Tools (12)

| Tool | Description | Parameters |
|---|---|---|
| `create_blogger_post` | Create a new Blogger draft (or immediately schedule it) and return Post ID & Edit URL | `title` (required), `html_content` (required), `labels` (optional `string[]`), `publish_date_iso` (optional ISO-8601 string) |
| `schedule_blogger_post` | Schedule an existing Blogger draft for a future ISO-8601 timestamp | `post_id` (required), `publish_date_iso` (required) |
| `list_recent_posts` | List recent `LIVE`, `DRAFT`, and `SCHEDULED` Blogger posts | `max_results` (optional integer, default `5`) |
| `upload_image` | Strip C2PA/JUMBF/EXIF/XMP/IPTC metadata from a local PNG/JPEG/WebP/SVG image, upload to GitHub -> jsDelivr CDN, and optionally delete the local file | `image_path` (required), `delete_after_upload` (optional boolean, default `true`) |
| `upload_svg_diagram` | Clean raw `<svg>...</svg>` markup and upload to GitHub -> jsDelivr CDN | `svg_code` (required), `filename` (required) |
| `read_blog_memory` | Read persistent `BLOGGER_MEMORY.md` | *(none)* |
| `append_blog_memory` | Append a timestamped Markdown entry to `BLOGGER_MEMORY.md` | `entry` (required) |
| `update_blog_memory` | Replace `BLOGGER_MEMORY.md` and save a `.bak` backup | `content` (required) |
| `get_unshared_fb_posts` | Fetch LIVE/SCHEDULED Blogger posts not yet recorded in `fb_shared.json`, with featured image URL and excerpt | `limit` (optional `1-100`, default `50`), `status_filter` (`ALL` \| `LIVE` \| `SCHEDULED`, default `ALL`) |
| `audit_fb_blogger_urls` | Classify URLs as `KEEP_ACTIVE_BLOGGER`, `DELETE_DEAD_BLOGGER_POST` (404/410), `KEEP_NON_BLOGGER`, `KEEP_STATIC_OR_HOME`, or `REVIEW_MANUALLY` | `urls` (required `string[]`) |
| `download_image_for_fb` | Download a raster image (JPG/PNG/WebP), strip metadata, and save to `fb_tmp/` | `image_url` (required), `filename` (optional) |
| `mark_fb_shared` | Record a shared Post ID in `fb_shared.json` to block duplicates and optionally delete a temp image | `post_id` (required), `title`, `blog_url`, `fb_scheduled_time`, `cleanup_image_path` (all optional) |

### Resources (1)

| URI | MIME Type | Description |
|---|---|---|
| `blogger://memory` | `text/markdown` | Exposes your local `BLOGGER_MEMORY.md` guidelines, templates, and post log directly to MCP clients |

---

## Step 1: One-Time Google Blogger OAuth Setup

1. In [Google Cloud Console](https://console.cloud.google.com/), enable **Blogger API v3**, add yourself as an OAuth Test User, create an **OAuth Client ID (Desktop app)**, and download `credentials.json` into `~/.msa-blogger-mcp/credentials.json`.
2. Run the one-time OAuth login using whichever tool you already have installed:

```bash
# Option A: via npx (Android/AntiGem/Termux/Windows/macOS/Linux; --allow-git=all supports npm 12+)
npx -y --allow-git=all --package=github:Shoikat108/msa-blogger-mcp msa-blogger-mcp-auth --no-browser

# Option B: via uvx (Desktop)
uvx --from git+https://github.com/Shoikat108/msa-blogger-mcp msa-blogger-mcp-auth

# Option C: via pip / Python (Android/Termux/Desktop)
pip install git+https://github.com/Shoikat108/msa-blogger-mcp.git
msa-blogger-mcp-auth --no-browser
```

Open the printed Google sign-in link in your browser. Once approved, `token.json` is saved locally in `~/.msa-blogger-mcp/token.json`.

> **Zero-File Mode (Sandboxed Android Apps / Docker / Cloud):** You can also skip `token.json` completely and pass `BLOGGER_CLIENT_ID`, `BLOGGER_CLIENT_SECRET`, and `BLOGGER_REFRESH_TOKEN` (or `BLOGGER_TOKEN_JSON`) directly as environment variables.

---

## Step 2: Plug-and-Play Configurations for Every App

### 0. Native AntiGem Plugin (Android — 1-Tap Install, Zero Python/Node Required!)

This repository is an official **AntiGem Plugin Repository** (`antigem-plugins.json` + `antigem-plugin/`) with 14 native MCP tools and 2 built-in `/plu:` skills (`blogger_setup` and `blogger_automation`).

**Option A — Auto-Updating Plugin Repository (Recommended):**
1. Open AntiGem **Settings → Custom AntiGem Plugins → Repositories → Add Repository**.
2. Enter:
   ```text
   Shoikat108/msa-blogger-mcp
   ```
3. Tap **MSA Blogger MCP → Install**.
4. Open **MCP settings → Custom AntiGem Plugin MCP → choose MSA Blogger MCP**.
5. In chat, type `/plu:msa-blogger-mcp:blogger_setup` (or call `blogger_configure` directly — supports one-click `import_from_dir: "~/blogger-mcp"` or manual OAuth/GitHub setup).

**Option B — Direct ZIP Install:**
1. Download `msa-blogger-mcp.zip` from [GitHub Releases](https://github.com/Shoikat108/msa-blogger-mcp/releases/latest).
2. Open AntiGem **Settings → Custom AntiGem Plugins → Install ZIP** and pick the downloaded file.
3. Attach it via **MCP settings → Custom AntiGem Plugin MCP → MSA Blogger MCP**.

### 1. AntiGem (Android) — Standard MCP (`mcp_config.json`)

**Option A (Zero-Install via `npx` — Works Immediately on AntiGem / npm 12+):**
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
        "GITHUB_TOKEN": "YOUR_GITHUB_PAT",
        "GITHUB_REPO": "your-username/your-blog-images-repo",
        "GITHUB_BRANCH": "main",
        "BLOGGER_BLOG_DOMAINS": "yourdomain.com,yourblog.blogspot.com"
      }
    }
  }
}
```
*(Using npm 10/11? You can omit `"--allow-git=all"`.)*

**Option B (Pure Python after `pip install git+https://github.com/Shoikat108/msa-blogger-mcp.git` — Fastest Startup on Android):**
```json
{
  "mcpServers": {
    "msa-blogger-mcp": {
      "command": "python3",
      "args": ["-m", "msa_blogger_mcp"],
      "env": {
        "BLOGGER_BLOG_ID": "YOUR_NUMERIC_BLOG_ID",
        "GITHUB_TOKEN": "YOUR_GITHUB_PAT",
        "GITHUB_REPO": "your-username/your-blog-images-repo",
        "GITHUB_BRANCH": "main",
        "BLOGGER_BLOG_DOMAINS": "yourdomain.com,yourblog.blogspot.com"
      }
    }
  }
}
```

### 2. Claude Desktop / Cursor / Windsurf / Cline / Cherry Studio

**Using `npx` (Works anywhere Node.js + Python 3.9+ are installed):**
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
        "GITHUB_TOKEN": "YOUR_GITHUB_PAT",
        "GITHUB_REPO": "your-username/your-blog-images-repo",
        "GITHUB_BRANCH": "main",
        "BLOGGER_BLOG_DOMAINS": "yourdomain.com,yourblog.blogspot.com"
      }
    }
  }
}
```

**Using `uvx` (Python-only runner, no Node.js required):**
```json
{
  "mcpServers": {
    "msa-blogger-mcp": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/Shoikat108/msa-blogger-mcp",
        "msa-blogger-mcp"
      ],
      "env": {
        "BLOGGER_BLOG_ID": "YOUR_NUMERIC_BLOG_ID",
        "GITHUB_TOKEN": "YOUR_GITHUB_PAT",
        "GITHUB_REPO": "your-username/your-blog-images-repo",
        "GITHUB_BRANCH": "main",
        "BLOGGER_BLOG_DOMAINS": "yourdomain.com,yourblog.blogspot.com"
      }
    }
  }
}
```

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
        "BLOGGER_BLOG_ID": "YOUR_NUMERIC_BLOG_ID",
        "GITHUB_TOKEN": "YOUR_GITHUB_PAT",
        "GITHUB_REPO": "your-username/your-blog-images-repo",
        "GITHUB_BRANCH": "main",
        "BLOGGER_BLOG_DOMAINS": "yourdomain.com,yourblog.blogspot.com"
      }
    }
  }
}
```

### 4. Streamable HTTP & SSE Mode (Android URL Clients, Web Apps, Remote & Docker)

Start the built-in HTTP + SSE server locally (Termux / Desktop) or on a cloud host:

```bash
# Via npx
npx -y --allow-git=all github:Shoikat108/msa-blogger-mcp --transport http --host 127.0.0.1 --port 8765 --api-key YOUR_SECRET_KEY

# Or via pip / Python
msa-blogger-mcp --transport http --host 127.0.0.1 --port 8765 --api-key YOUR_SECRET_KEY
```

Available endpoints (served simultaneously on one port):
- **Streamable HTTP MCP:** `POST http://127.0.0.1:8765/mcp`
- **Legacy SSE MCP:** `GET http://127.0.0.1:8765/sse` (messages via `POST /messages?sessionId=...`)
- **Health Check:** `GET http://127.0.0.1:8765/health`

Connect any HTTP/SSE MCP client (VS Code, Cherry Studio, ChatBox, Android/Web MCP apps):
```json
{
  "servers": {
    "msa-blogger-mcp": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_SECRET_KEY"
      }
    }
  }
}
```

### 5. Docker Self-Hosting (Cloud / Remote Mobile Access)

```bash
docker build -t msa-blogger-mcp https://github.com/Shoikat108/msa-blogger-mcp.git
docker run -d -p 8765:8765 \
  -e BLOGGER_BLOG_ID="YOUR_NUMERIC_BLOG_ID" \
  -e BLOGGER_CLIENT_ID="YOUR_GOOGLE_CLIENT_ID" \
  -e BLOGGER_CLIENT_SECRET="YOUR_GOOGLE_CLIENT_SECRET" \
  -e BLOGGER_REFRESH_TOKEN="YOUR_GOOGLE_REFRESH_TOKEN" \
  -e GITHUB_TOKEN="YOUR_GITHUB_PAT" \
  -e GITHUB_REPO="your-username/your-blog-images-repo" \
  -e MCP_API_KEY="YOUR_SECRET_KEY" \
  msa-blogger-mcp
```

### 6. Direct Zero-Install `git clone` (`run.py`)

```bash
git clone https://github.com/Shoikat108/msa-blogger-mcp.git
cd msa-blogger-mcp
cp .env.example .env
# Edit .env, place credentials.json, authorize, then run:
python3 -m msa_blogger_mcp.auth_setup --no-browser
python3 run.py
```

---

## Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `BLOGGER_BLOG_ID` | Yes | *(none)* | Your Google Blogger numeric Blog ID |
| `GITHUB_TOKEN` | For image uploads | *(none)* | GitHub PAT with repo `Contents: Read & Write` access |
| `GITHUB_REPO` | For image uploads | *(none)* | Public GitHub repo (`owner/repo`) for jsDelivr CDN hosting |
| `GITHUB_BRANCH` | No | `main` | Branch in `GITHUB_REPO` |
| `BLOGGER_BLOG_DOMAINS` | No | `blogspot.com` | Comma-separated blog domains used by `audit_fb_blogger_urls` |
| `BLOGGER_CLIENT_ID` | Zero-file OAuth | *(none)* | Google OAuth Client ID (alternative to `token.json`) |
| `BLOGGER_CLIENT_SECRET` | Zero-file OAuth | *(none)* | Google OAuth Client Secret (alternative to `token.json`) |
| `BLOGGER_REFRESH_TOKEN` | Zero-file OAuth | *(none)* | Google OAuth Refresh Token (alternative to `token.json`) |
| `BLOGGER_TOKEN_JSON` | Zero-file OAuth | *(none)* | Raw JSON or base64-encoded `token.json` string |
| `MCP_API_KEY` | For HTTP/SSE auth | *(none)* | Protects `/mcp`, `/sse`, `/messages` with Bearer token |
| `MCP_TRANSPORT` | No | `stdio` | Default transport (`stdio`, `http`, or `sse`) |
| `HOST` / `PORT` | No | `127.0.0.1` / `8765` | Bind host and port in HTTP/SSE mode |
| `BLOGGER_DATA_DIR` | No | `~/.msa-blogger-mcp` | Local directory for `token.json`, `credentials.json`, `BLOGGER_MEMORY.md`, `fb_shared.json`, and `fb_tmp/` |
| `MSA_BLOGGER_PYTHON` | No | Auto-detected | Optional explicit path to `python3` for the `npx` launcher |

---

## Security & Privacy

- **Credentials Stay Local:** OAuth tokens (`token.json`), client secrets (`credentials.json`), `.env` files, and local memory logs are strictly blocked by `.gitignore`.
- **Optional Bearer Auth for HTTP/SSE:** Set `MCP_API_KEY` whenever binding to `0.0.0.0` or deploying remotely.
- **No Telemetry:** Zero analytics or third-party tracking requests.
- **Metadata Stripping:** PNG, JPEG, and WebP uploads strip EXIF, XMP, IPTC, and C2PA/JUMBF metadata automatically.

---

## License

MIT License. Copyright (c) 2026 [Shoikat108](https://github.com/Shoikat108). See [LICENSE](LICENSE).
