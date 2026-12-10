# Global Discovery & Launch Kit (`msa-blogger-mcp`)

> Maintainer note: This file is excluded from published PyPI (`MANIFEST.in`) and npm (`package.json` `files` / `.npmignore`) packages.

---

## 1. Directory Pull Request Snippets

### A. `punkpeye/awesome-mcp-servers`
Target section: **Content Management** (or **Marketing & Social Media**) in `README.md`:

```markdown
- [Shoikat108/msa-blogger-mcp](https://github.com/Shoikat108/msa-blogger-mcp) 🐍 🏠 - Zero-dependency Google Blogger API v3 MCP server with 36 tools, 4 resources, and 3 prompts: Markdown-to-Blogger HTML conversion, pre-publish SEO/CSS linting, posts, pages, labels, comments, multi-blog aliases, local Markdown backups, dry-run bulk edits, and GitHub/jsDelivr or ImgBB image upload bridge.
```

**Suggested PR Title:**
`Add msa-blogger-mcp (Google Blogger API v3 MCP server)`

**Suggested PR Body:**
```markdown
## Server Details
- **Repository:** https://github.com/Shoikat108/msa-blogger-mcp
- **Language:** Python 3.9+ (stdlib only, zero runtime dependencies) + Node `npx` launcher
- **Transports:** `stdio` (default), Streamable HTTP (`/mcp`), SSE (`/sse`)
- **License:** MIT
- **CI:** Verified on Ubuntu, Windows, and macOS via GitHub Actions

## Capabilities
- Complete Google Blogger API v3 coverage: blogs, posts (`LIVE`/`DRAFT`/`SCHEDULED`), static pages, label aggregation, and read-only comment moderation.
- AI-safe defaults: `create_post` and `create_page` default to `is_draft: true`, write/bulk tools support `dry_run: true`, and `delete_post`/`delete_page` require `confirm: true`.
- Built-in Markdown-to-Blogger-HTML pipeline, pre-publish SEO & CSS-conflict linter (`audit_post_html`), optional GitHub+jsDelivr / ImgBB image upload bridge, local YAML-frontmatter Markdown backup (`backup_blog`), MCP Resources, and MCP Prompts.
```

---

### B. `modelcontextprotocol/servers` (Community Servers List)
Target section: **Third-Party Servers → Community Servers** in `README.md`:

```markdown
- **[MSA Blogger](https://github.com/Shoikat108/msa-blogger-mcp)** - Manage Google Blogger blogs, posts, pages, labels, comments, SEO HTML audits, Markdown conversion, local backups, and external image hosting with draft-first safety guardrails.
```

---

### C. Smithery & Glama Catalog Descriptions

- **Short Tagline (under 120 chars):**
  `Zero-dependency Google Blogger API v3 MCP server with Markdown pipeline, SEO HTML linter, backups & draft guardrails.`
- **Full Catalog Description:**
  `msa-blogger-mcp connects Claude Desktop, Cursor, VS Code, and MCP clients directly to Google Blogger API v3. It includes 36 tools, 4 MCP resources, and 3 workflow prompts for managing multiple blogs, drafting and scheduling posts from HTML or Markdown, managing static pages, auditing SEO and inline CSS theme conflicts before publishing, uploading EXIF/C2PA-stripped images to GitHub/jsDelivr or ImgBB, exporting full blogs to YAML-frontmatter Markdown, and running dry-run-first bulk label or find/replace updates. Built purely on the Python 3.9+ standard library with local 0600 OAuth storage.`
- **Categories / Tags:** `cms`, `blogging`, `google-blogger`, `seo`, `markdown`, `content-management`

---

## 2. Launch Announcements (Concrete, Zero Hype)

### A. Reddit (`r/mcp` / `r/ClaudeAI`)

**Title:** `I built an open-source, zero-dependency MCP server for Google Blogger API v3 (Markdown pipeline, SEO linter, local backups, dry-run guardrails)`

**Body:**
```markdown
Google Blogger's v3 API still powers a lot of technical blogs, but using it from an AI editor usually hits three practical snags: no native image upload endpoint, raw HTML requirements where inline `<style>` tags easily break Blogger themes, and the risk of an agent publishing a half-finished draft live.

I open-sourced **msa-blogger-mcp** (MIT) to handle the full workflow safely from Claude Desktop, Cursor, VS Code, or Termux:

- **Full Blogger API v3 coverage:** `list_blogs`, `get_blog_info`, posts (`LIVE` / `DRAFT` / `SCHEDULED`), static pages, label frequency counts, and read-only comments.
- **Draft-first & dry-run guardrails:** `create_post` and `create_page` default to `is_draft=true`. `delete_post` and `delete_page` require `confirm=true`. Bulk tools (`bulk_manage_labels`, `bulk_find_replace`) default to `dry_run=true` and return snippet diffs first.
- **Markdown -> Blogger HTML + SEO linter:** Pass `contentFormat: "markdown"` to convert pipe tables into horizontal scroll containers, add heading IDs for TOC links, escape code blocks, and sanitize unsafe tags. `audit_post_html` flags duplicate H1s, skipped heading levels, missing image `alt` text, `http://` links, and unscoped `<style>` selectors before you publish.
- **Optional image upload bridge (`upload_image_asset`):** Strips EXIF/XMP/C2PA metadata locally and uploads to either a public GitHub repo (served via jsDelivr CDN) or ImgBB.
- **Local Markdown backups & multi-blog aliases:** Map aliases like `BLOGGER_BLOG_ALIASES='{"main":"123","docs":"456"}'` and run `backup_blog` to export every post with YAML frontmatter + `backup-index.json`.
- **Zero runtime dependencies:** Pure Python 3.9+ standard library (`stdio` default + optional localhost Streamable HTTP `/mcp` with `MCP_HTTP_AUTH_TOKEN`), plus a lightweight `npx` wrapper and non-root multi-stage `Dockerfile`.

2-minute OAuth setup (saves `0600` tokens in `~/.config/msa-blogger-mcp/` with a `--manual` copy-paste fallback for SSH/Termux):

`npx -y --allow-git=all github:Shoikat108/msa-blogger-mcp auth`

Repo & docs: https://github.com/Shoikat108/msa-blogger-mcp

Feedback and issues welcome, especially if you manage multi-blog setups or want additional export formats.
```

---

### B. Hacker News (`Show HN`)

**Title:** `Show HN: Msa-blogger-mcp – Zero-dependency MCP server for Google Blogger API v3`

**Text:**
```text
I built msa-blogger-mcp (https://github.com/Shoikat108/msa-blogger-mcp) to manage Google Blogger sites from MCP clients (Claude Desktop, Cursor, VS Code) without risking accidental live edits or pulling in heavy SDK dependencies.

What it does:
- Wraps Blogger API v3 (blogs, posts, static pages, label aggregation, comments) using only the Python 3.9+ standard library (zero pip/npm runtime dependencies), with 429/5xx backoff and 401 OAuth refresh recovery.
- Adds the missing content tooling Blogger API v3 lacks: a Markdown-to-Blogger-HTML converter (responsive scroll tables, heading IDs, HTML sanitizer), a pre-publish HTML/SEO linter that catches duplicate H1s, missing alt tags, and unscoped <style> selectors that clash with Blogger templates, and an optional image bridge (GitHub+jsDelivr or ImgBB) that strips EXIF/C2PA metadata locally before upload.
- Enforces draft-first defaults (is_draft=true), explicit confirm=true on deletes, dry-run-first bulk label/find-replace tools, and path-traversal-checked local YAML-frontmatter Markdown backups.
- Exposes native MCP Resources (blogger://blogs, blogger://blog/{blogId}/recent-posts, blogger://blog/{blogId}/labels) and MCP Prompts alongside stdio and localhost Streamable HTTP transports.

MIT licensed and tested across Linux, macOS, and Windows in CI. Happy to answer questions on the zero-dependency MCP implementation or Blogger API quirks.
```

---

### C. LinkedIn / X (Short Technical Post)

```text
Open-sourced msa-blogger-mcp v1.4.0 (MIT) - a zero-dependency MCP server for Google Blogger API v3.

Built purely on Python 3.9+ stdlib (works via uvx, npx, Docker, or localhost Streamable HTTP):
- 36 MCP tools + 4 Resources + 3 Prompts (blogs, posts, static pages, labels, comments)
- Markdown -> sanitized Blogger HTML pipeline (scroll-safe tables, TOC heading IDs, escaped code)
- Pre-publish SEO & CSS theme-conflict linter (audit_post_html)
- Optional EXIF/C2PA-stripping image upload bridge (GitHub + jsDelivr CDN or ImgBB)
- Multi-blog aliases, YAML-frontmatter Markdown backups, and dry-run-first bulk edits
- Guided 2-minute OAuth CLI storing 0600 tokens locally in ~/.config/msa-blogger-mcp/

GitHub: https://github.com/Shoikat108/msa-blogger-mcp
```
