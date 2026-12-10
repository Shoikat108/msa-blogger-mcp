# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `1.3.x` | Yes |
| `< 1.3.0` | Upgrade to latest `1.3.x` |

## Credential & Privacy Architecture

- **100% Local Credentials:** `msa-blogger-mcp` runs locally on your machine. Your Google OAuth tokens (`token.json`), client credentials (`credentials.json`), and `.env` settings are stored in `~/.config/msa-blogger-mcp/` with `0600` file permissions on POSIX systems and are strictly excluded by `.gitignore`.
- **Direct API Calls Only:** Network requests go exclusively to Google OAuth / Blogger API v3 (`oauth2.googleapis.com`, `www.googleapis.com`) and, when image CDN tools are invoked, to `api.github.com` / target image URLs. Zero telemetry or analytics endpoints exist.
- **Destructive Action Guardrails:** `create_post` and `create_page` default to `is_draft: true`. `delete_post` and `delete_page` require `confirm: true`. Write tools support `dry_run: true`.
- **HTTP/SSE Mode Protection:** When running with `--transport http` or `--transport sse`, bind to `127.0.0.1` (default) or always configure `MCP_API_KEY` (`--api-key`) to enforce `Authorization: Bearer <MCP_API_KEY>`.
- **Automatic Image Metadata Sanitization:** PNG, JPEG, and WebP files uploaded via `upload_image` have EXIF, XMP, IPTC, and C2PA/JUMBF chunks stripped locally prior to upload.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report security issues privately via:
- **GitHub Private Vulnerability Reporting:** [Report a vulnerability](https://github.com/Shoikat108/msa-blogger-mcp/security/advisories/new)
- **Email:** `shoikatali108@gmail.com` (Subject: `[SECURITY] msa-blogger-mcp`)

Include steps to reproduce, affected versions, and potential impact. We aim to acknowledge reports within 48 hours and ship a fix promptly.
