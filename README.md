# msa-blogger-mcp

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/downloads/)
[![MCP Compatible](https://img.shields.io/badge/MCP-2024--11--05-00A86B.svg)](https://modelcontextprotocol.io)
[![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib%20Only)-success.svg)](#)

A zero-dependency **Model Context Protocol (MCP)** server for automating **Google Blogger** publishing, scheduling, metadata-free GitHub/jsDelivr image & SVG hosting, persistent blog memory, and social cross-post deduplication/URL auditing.

Built purely on the Python 3 standard library (`urllib`, `json`, `struct`, `http.server`), `msa-blogger-mcp` installs in under a second via `uvx` on **Windows, macOS, and Linux** with zero third-party dependency conflicts.

---

## Features

- **Google Blogger API v3 Publishing & Scheduling:** Create draft posts, schedule drafts to exact ISO-8601 timestamps, and list LIVE/DRAFT/SCHEDULED posts with automatic OAuth2 token refresh.
- **Metadata-Free Image & SVG CDN Hosting:** Automatically strips C2PA/JUMBF, XMP, EXIF, and IPTC metadata from PNG, JPEG, and WebP images (and comments/`<metadata>` from SVG code), uploads to your GitHub image repo, and returns fast `cdn.jsdelivr.net` URLs.
- **Persistent Blog Memory (`blogger://memory`):** Read, append, and safely replace `BLOGGER_MEMORY.md` with automatic `.bak` backups so AI agents remember your editorial guidelines and post history across chats.
- **Social Cross-Post Deduplication & URL Auditing:** Fetch unshared Blogger posts (`get_unshared_fb_posts`), audit social post URLs against active Blogger posts and live HTTP 404/410 checks (`audit_fb_blogger_urls`), download cleaned raster covers (`download_image_for_fb`), and lock shared posts (`mark_fb_shared`) with automatic temp file cleanup.

---

## MCP Tools & Resources

### Tools (12)

| Tool | Description | Parameters |
|---|---|---|
| `create_blogger_post` | Create a new Blogger draft (or immediately schedule it) and return Post ID & Edit URL | `title` (required), `html_content` (required), `labels` (optional `string[]`), `publish_date_iso` (optional ISO-8601 string) |
| `schedule_blogger_post` | Schedule an existing Blogger draft for a future ISO-8601 timestamp | `post_id` (required), `publish_date_iso` (required) |
| `list_recent_posts` | List recent `LIVE`, `DRAFT`, and `SCHEDULED` Blogger posts | `max_results` (optional integer, default `5`) |
| `upload_image` | Strip C2PA/EXIF/XMP metadata from a local PNG/JPEG/WebP/SVG image, upload to GitHub -> jsDelivr CDN, and optionally delete the local file | `image_path` (required), `delete_after_upload` (optional boolean, default `true`) |
| `upload_svg_diagram` | Clean raw `<svg>...</svg>` markup and upload to GitHub -> jsDelivr CDN | `svg_code` (required), `filename` (required) |
| `read_blog_memory` | Read persistent `BLOGGER_MEMORY.md` | *(none)* |
| `append_blog_memory` | Append a timestamped Markdown entry to `BLOGGER_MEMORY.md` | `entry` (required) |
| `update_blog_memory` | Replace `BLOGGER_MEMORY.md` and save a `.bak` backup | `content` (required) |
| `get_unshared_fb_posts` | Fetch LIVE/SCHEDULED Blogger posts not yet recorded in `fb_shared.json`, with featured image URL and excerpt | `limit` (optional integer `1-100`, default `50`), `status_filter` (`ALL` \| `LIVE` \| `SCHEDULED`, default `ALL`) |
| `audit_fb_blogger_urls` | Classify URLs as `KEEP_ACTIVE_BLOGGER`, `DELETE_DEAD_BLOGGER_POST` (404/410), `KEEP_NON_BLOGGER`, `KEEP_STATIC_OR_HOME`, or `REVIEW_MANUALLY` | `urls` (required `string[]`) |
| `download_image_for_fb` | Download a raster image (JPG/PNG/WebP), strip metadata, and save to `fb_tmp/` | `image_url` (required), `filename` (optional) |
| `mark_fb_shared` | Record a shared Post ID in `fb_shared.json` to block duplicates and optionally delete a temp image | `post_id` (required), `title`, `blog_url`, `fb_scheduled_time`, `cleanup_image_path` (all optional) |

### Resources (1)

| URI | MIME Type | Description |
|---|---|---|
| `blogger://memory` | `text/markdown` | Exposes your local `BLOGGER_MEMORY.md` guidelines, templates, and post log directly to MCP clients |

---

## Prerequisites & Credentials Setup

1. **Python 3.9+** and [`uv`](https://docs.astral.sh/uv/) (for one-command `uvx` execution).
2. **Google Blogger API v3 OAuth Client (`credentials.json`):**
   - Open [Google Cloud Console](https://console.cloud.google.com/), create/select a project, and enable **Blogger API v3**.
   - Configure the OAuth Consent Screen and add your Google account as a Test User.
   - Create an **OAuth Client ID** of type **Desktop app** and download the JSON file as `~/.msa-blogger-mcp/credentials.json`.
   - Find your numeric `BLOGGER_BLOG_ID` in your Blogger dashboard URL: `https://www.blogger.com/blog/posts/<BLOGGER_BLOG_ID>`.
3. **Run One-Time OAuth Login:**
   ```bash
   uvx --from git+https://github.com/Shoikat108/msa-blogger-mcp msa-blogger-mcp-auth
   ```
   This opens Google login in your browser (or prints the URL with `--no-browser` for headless/Termux environments) and saves your local `~/.msa-blogger-mcp/token.json`.
4. **GitHub Token (Optional, for `upload_image` & `upload_svg_diagram`):**
   - Create a public GitHub repo (e.g., `your-username/blog-images`) to serve images via jsDelivr.
   - Generate a GitHub Personal Access Token with **Contents: Read and Write** permission on that repo.

---

## Plug-and-Play MCP Client Configurations (`uvx`)

All clients below run the latest release directly from GitHub with zero manual cloning.

### Claude Desktop (`claude_desktop_config.json`)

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

### Cursor (`.cursor/mcp.json` or Global MCP Settings)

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

### VS Code (`.vscode/mcp.json` or User `settings.json`)

```json
{
  "servers": {
    "msa-blogger-mcp": {
      "type": "stdio",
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

### Generic MCP Clients (Stdio Transport)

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
        "BLOGGER_BLOG_DOMAINS": "yourdomain.com,yourblog.blogspot.com",
        "BLOGGER_DATA_DIR": "~/.msa-blogger-mcp"
      }
    }
  }
}
```

---

## Manual Installation (`git clone`)

If you prefer running without `uvx`:

```bash
git clone https://github.com/Shoikat108/msa-blogger-mcp.git
cd msa-blogger-mcp
pip install -e .

# Configure environment variables
cp .env.example .env
# Edit .env with your BLOGGER_BLOG_ID, GITHUB_TOKEN, and GITHUB_REPO

# Place your Google OAuth Desktop client JSON as credentials.json, then run:
msa-blogger-mcp-auth

# Start the MCP stdio server
msa-blogger-mcp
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
| `BLOGGER_DATA_DIR` | No | `~/.msa-blogger-mcp` | Local directory for `token.json`, `credentials.json`, `BLOGGER_MEMORY.md`, `fb_shared.json`, and `fb_tmp/` |
| `BLOGGER_CREDENTIALS_PATH` | No | `<DATA_DIR>/credentials.json` | Custom path to Google OAuth `credentials.json` |
| `BLOGGER_TOKEN_PATH` | No | `<DATA_DIR>/token.json` | Custom path to OAuth `token.json` |
| `BLOGGER_MEMORY_PATH` | No | `<DATA_DIR>/BLOGGER_MEMORY.md` | Custom path to persistent blog memory Markdown file |
| `BLOGGER_FB_SHARED_PATH` | No | `<DATA_DIR>/fb_shared.json` | Custom path to shared post deduplication registry |
| `BLOGGER_FB_TMP_DIR` | No | `<DATA_DIR>/fb_tmp` | Custom temp directory for downloaded raster covers |

---

## Security & Privacy

- **Credentials Stay Local:** OAuth tokens (`token.json`), client secrets (`credentials.json`), `.env` files, and local memory logs are strictly excluded via `.gitignore` and never leave your machine except when authenticating directly with Google Blogger API v3 or GitHub API.
- **No Telemetry:** `msa-blogger-mcp` makes zero analytics or third-party tracking requests.
- **Metadata Stripping:** Uploaded PNG, JPEG, and WebP files have EXIF, XMP, IPTC, and C2PA/JUMBF chunks stripped before leaving your machine.

---

## License

MIT License. Copyright (c) 2026 [Shoikat108](https://github.com/Shoikat108). See [LICENSE](LICENSE).
