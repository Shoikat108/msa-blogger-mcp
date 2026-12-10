---
name: Setup MSA Blogger MCP
description: Configure Google Blogger Blog ID, OAuth refresh credentials, GitHub CDN repo, or import existing ~/blogger-mcp config in one step.
---

# Setup MSA Blogger MCP

Use this skill when setting up the plugin for the first time or verifying credentials.

## Steps

1. Call `blogger_status` first to check what is already configured (`blog_id`, OAuth token readiness, GitHub repo, blog domains, memory size, and shared count).
2. If the user already has a local `~/blogger-mcp` or `~/.msa-blogger-mcp` folder with `.env` and `token.json`, import everything in one call:
   - Call `blogger_configure({ "import_from_dir": "~/blogger-mcp" })` (or `"~/.msa-blogger-mcp"`).
3. Otherwise, ask the user for:
   - `blog_id`: numeric ID from `https://www.blogger.com/blog/posts/<BLOG_ID>`
   - Google OAuth credentials (`client_id`, `client_secret`, `refresh_token`) obtained via `msa-blogger-mcp-auth`
   - Optional GitHub image hosting config (`github_token`, `github_repo`, `github_branch`)
   - Optional `blog_domains` (for example `["yourdomain.com", "yourblog.blogspot.com"]`)
4. Save them using `blogger_configure(...)`. All secrets remain strictly inside AntiGem's private local extension storage.
5. Call `list_recent_posts({ "max_results": 3 })` to confirm live Google Blogger API v3 connectivity.
