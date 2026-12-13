#!/usr/bin/env python3
"""Production-grade zero-dependency MCP server for Google Blogger API v3 (Tools, Resources & Prompts)."""

import argparse
import base64
import html
import json
import os
import queue
import re
import shutil
import struct
import sys
import threading
import time
import urllib.parse
import uuid
from collections import Counter
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import __version__
from .auth_setup import main as auth_cli_main
from .backup_bulk import (
    PathSecurityError,
    format_post_as_markdown_with_frontmatter,
    run_backup_blog,
    run_bulk_find_replace,
    run_bulk_manage_labels,
    safe_post_filename,
    safe_resolve_output_dir,
)
from .client import (
    blogger_api_json,
    format_google_api_error,
    http_request_with_retry,
    log_stderr,
)
from .config import load_settings, secure_write_file
from .content_engine import (
    audit_post_html_content,
    markdown_to_blogger_html,
    sanitize_blogger_html,
    sanitize_svg_xml,
)
from .image_bridge import upload_via_pluggable_bridge
from .mcp_primitives import (
    PROMPTS,
    RESOURCE_TEMPLATES,
    build_resources_list,
    get_mcp_prompt,
    read_mcp_resource,
)
from .security import (
    MAX_AUDIT_HTML_BYTES,
    MAX_IMAGE_BYTES,
    FileSecurityError,
    SSRFError,
    assert_no_symlink_in_path,
    atomic_write_no_symlink,
    constant_time_equals,
    detect_image_format,
    read_validated_local_image,
    safe_delete_fb_tmp_image,
    safe_http_fetch,
    validate_google_token_uri,
)
from .validation import ValidationError, validate_tool_Input

BLOGGER_API_BASE = "https://www.googleapis.com/blogger/v3"


def strip_image_metadata(data: bytes) -> bytes:
    """Strip C2PA/JUMBF, XMP, EXIF, IPTC, and text chunks from PNG, JPEG, and WebP images."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        keep = {
            b"IHDR", b"PLTE", b"IDAT", b"IEND",
            b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"bKGD", b"pHYs",
            b"acTL", b"fcTL", b"fdAT",
        }
        out = bytearray(data[:8])
        pos = 8
        n = len(data)
        while pos + 8 <= n:
            length = struct.unpack(">I", data[pos:pos + 4])[0]
            ctype = data[pos + 4:pos + 8]
            chunk_end = pos + 12 + length
            if chunk_end > n:
                return data
            if ctype in keep:
                out.extend(data[pos:chunk_end])
            pos = chunk_end
            if ctype == b"IEND":
                break
        return bytes(out)

    if data.startswith(b"\xff\xd8"):
        out = bytearray(b"\xff\xd8")
        pos = 2
        n = len(data)
        while pos < n:
            if data[pos] != 0xFF:
                return data
            while pos < n and data[pos] == 0xFF:
                pos += 1
            if pos >= n:
                break
            marker = data[pos]
            pos += 1

            if marker == 0xD9:
                out.extend(b"\xff\xd9")
                break
            if marker == 0x01 or (0xD0 <= marker <= 0xD8):
                out.extend(bytes([0xFF, marker]))
                continue
            if marker == 0xDA:
                out.extend(b"\xff\xda")
                out.extend(data[pos:])
                break

            if pos + 2 > n:
                return data
            seg_len = struct.unpack(">H", data[pos:pos + 2])[0]
            seg_end = pos + seg_len
            if seg_len < 2 or seg_end > n:
                return data

            seg_payload = data[pos + 2:seg_end]
            strip = False
            if marker == 0xFE:
                strip = True
            elif marker == 0xE2:
                if not seg_payload.startswith(b"ICC_PROFILE\x00"):
                    strip = True
            elif 0xE1 <= marker <= 0xEF and marker != 0xEE:
                strip = True

            if not strip:
                out.extend(bytes([0xFF, marker]))
                out.extend(data[pos:seg_end])
            pos = seg_end
        return bytes(out)

    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        strip_chunks = {b"EXIF", b"XMP ", b"C2PA", b"JUMB"}
        body = bytearray()
        pos = 12
        n = len(data)
        while pos + 8 <= n:
            fourcc = data[pos:pos + 4]
            csize = struct.unpack("<I", data[pos + 4:pos + 8])[0]
            padded_size = csize + (csize & 1)
            chunk_end = pos + 8 + padded_size
            if chunk_end > n:
                return data
            if fourcc not in strip_chunks:
                if fourcc == b"VP8X" and csize >= 10:
                    payload = bytearray(data[pos + 8:pos + 8 + csize])
                    payload[0] &= ~0x0C
                    body.extend(fourcc)
                    body.extend(struct.pack("<I", csize))
                    body.extend(payload)
                    if csize & 1:
                        body.append(0)
                else:
                    body.extend(data[pos:chunk_end])
            pos = chunk_end
        return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + bytes(body)

    return data


def clean_svg_code(svg_text: str) -> str:
    """Strictly allowlist-sanitize standalone SVG XML (strips comments, metadata, scripts, animate, foreignObject, on* handlers)."""
    return sanitize_svg_xml(svg_text)


def extract_post_media_and_summary(html_content: str, max_chars: int = 600) -> Tuple[str, bool, str]:
    imgs = re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', html_content or "", re.IGNORECASE)
    featured_img = ""
    is_svg = False
    for u in imgs:
        clean_u = u.split("?", 1)[0].lower()
        if clean_u.endswith((".jpg", ".jpeg", ".png", ".webp")):
            featured_img = u
            is_svg = False
            break
    if not featured_img and imgs:
        featured_img = imgs[0]
        is_svg = featured_img.split("?", 1)[0].lower().endswith(".svg")

    clean = re.sub(r"<(style|script)\b[^>]*>.*?</\1>", " ", html_content or "", flags=re.DOTALL | re.IGNORECASE)
    clean = re.sub(r"<[^>]+>", " ", clean)
    clean = html.unescape(re.sub(r"\s+", " ", clean)).strip()
    return featured_img, is_svg, clean[:max_chars]


def normalize_blog_url(raw_url: str) -> Tuple[str, str, str]:
    u = raw_url.strip()
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    parsed = urllib.parse.urlparse(u)
    host = (parsed.hostname or "").lower()
    path = urllib.parse.unquote(parsed.path or "/").rstrip("/") or "/"
    clean_url = f"https://{host}{path}"
    return clean_url, host, path


def _resolve_content_format(args: Dict[str, Any], default: str = "html") -> str:
    fmt = args.get("contentFormat") or args.get("content_format") or default
    return str(fmt).strip().lower()


def _prepare_html_body(raw_body: str, content_format: str) -> str:
    if content_format == "markdown":
        return markdown_to_blogger_html(raw_body, sanitize=True)
    return sanitize_blogger_html(raw_body)


def _compact_post(p: Dict[str, Any], include_body: bool = False, verbose: bool = False, blog_id: str = "") -> Dict[str, Any]:
    pid = str(p.get("id", ""))
    bid = str((p.get("blog") or {}).get("id") or blog_id or "")
    content = p.get("content", "") or ""
    featured_img, _, excerpt = extract_post_media_and_summary(content, max_chars=280)
    item: Dict[str, Any] = {
        "id": pid,
        "status": p.get("status", "LIVE"),
        "title": p.get("title", ""),
        "url": p.get("url", ""),
        "published": p.get("published", ""),
        "updated": p.get("updated", ""),
        "labels": p.get("labels", []),
    }
    if bid and pid:
        item["edit_url"] = f"https://www.blogger.com/blog/post/edit/{bid}/{pid}"
    if featured_img:
        item["featured_image"] = featured_img
    if include_body:
        item["html_content"] = content
    elif excerpt:
        item["excerpt"] = excerpt
    if verbose:
        item["author"] = (p.get("author") or {}).get("displayName", "")
        item["comments_count"] = int((p.get("replies") or {}).get("totalItems", 0) or 0)
        item["reader_comments"] = p.get("readerComments", "")
        if "customMetaData" in p:
            item["custom_meta_data"] = p.get("customMetaData")
    return item


def _compact_page(pg: Dict[str, Any], include_body: bool = False, blog_id: str = "") -> Dict[str, Any]:
    pg_id = str(pg.get("id", ""))
    bid = str((pg.get("blog") or {}).get("id") or blog_id or "")
    content = pg.get("content", "") or ""
    _, _, excerpt = extract_post_media_and_summary(content, max_chars=240)
    item: Dict[str, Any] = {
        "id": pg_id,
        "status": pg.get("status", "LIVE"),
        "title": pg.get("title", ""),
        "url": pg.get("url", ""),
        "published": pg.get("published", ""),
        "updated": pg.get("updated", ""),
    }
    if bid and pg_id:
        item["edit_url"] = f"https://www.blogger.com/blog/page/edit/{bid}/{pg_id}"
    if include_body:
        item["html_content"] = content
    elif excerpt:
        item["excerpt"] = excerpt
    return item


class BloggerMCPServer:
    def __init__(
        self,
        max_retries: int = 3,
        base_delay: float = 0.6,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cfg = load_settings()
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.sleep_fn = sleep_fn
        self._mem_token: Optional[Dict[str, Any]] = None
        self._lock = threading.Lock()
        self._tool_schemas = {t["name"]: t["inputSchema"] for t in TOOLS}
        self._dispatch = {
            # Blog discovery
            "list_blogs": self.tool_list_blogs,
            "get_blog_info": self.tool_get_blog_info,
            # Post management
            "list_posts": self.tool_list_posts,
            "search_posts": self.tool_search_posts,
            "get_post": self.tool_get_post,
            "create_post": self.tool_create_post,
            "update_post": self.tool_update_post,
            "publish_post": self.tool_publish_post,
            "revert_post_to_draft": self.tool_revert_post_to_draft,
            "delete_post": self.tool_delete_post,
            # Content engineering & SEO superpowers
            "preview_formatted_html": self.tool_preview_formatted_html,
            "audit_post_html": self.tool_audit_post_html,
            "upload_image_asset": self.tool_upload_image_asset,
            # Power-user backup & safe bulk operations
            "export_post_to_markdown": self.tool_export_post_to_markdown,
            "backup_blog": self.tool_backup_blog,
            "bulk_manage_labels": self.tool_bulk_manage_labels,
            "bulk_find_replace": self.tool_bulk_find_replace,
            # Legacy post aliases (100% backward compatible)
            "create_blogger_post": self.tool_create_blogger_post,
            "schedule_blogger_post": self.tool_schedule_blogger_post,
            "list_recent_posts": self.tool_list_recent_posts,
            # Page management
            "list_pages": self.tool_list_pages,
            "get_page": self.tool_get_page,
            "create_page": self.tool_create_page,
            "update_page": self.tool_update_page,
            "delete_page": self.tool_delete_page,
            # Content utilities
            "list_labels": self.tool_list_labels,
            "list_comments": self.tool_list_comments,
            # CDN, Memory & Social Audit
            "upload_image": self.tool_upload_image,
            "upload_svg_diagram": self.tool_upload_svg_diagram,
            "read_blog_memory": self.tool_read_blog_memory,
            "append_blog_memory": self.tool_append_blog_memory,
            "update_blog_memory": self.tool_update_blog_memory,
            "get_unshared_fb_posts": self.tool_get_unshared_fb_posts,
            "audit_fb_blogger_urls": self.tool_audit_fb_blogger_urls,
            "download_image_for_fb": self.tool_download_image_for_fb,
            "mark_fb_shared": self.tool_mark_fb_shared,
        }

    def _reload_cfg(self) -> Dict[str, Any]:
        self.cfg = load_settings()
        return self.cfg

    def _resolve_blog_id(self, args: Dict[str, Any]) -> Tuple[str, Optional[str]]:
        raw = str(args.get("blog_id") or self.cfg.get("blog_id") or "").strip()
        if not raw:
            return "", (
                "Error: BLOGGER_BLOG_ID is not configured. "
                "Call `list_blogs` to discover your numeric Blog ID, or set BLOGGER_BLOG_ID / BLOGGER_BLOG_ALIASES."
            )

        aliases: Dict[str, str] = self.cfg.get("blog_aliases") or {}
        if raw in aliases:
            return str(aliases[raw]).strip(), None
        low_map = {k.lower(): v for k, v in aliases.items()}
        if raw.lower() in low_map:
            return str(low_map[raw.lower()]).strip(), None

        if not raw.isdigit():
            known = ", ".join(sorted(aliases.keys())) if aliases else "(none configured)"
            return "", (
                f"Error: Unknown blog alias {raw!r}. Configured aliases: {known}. "
                "Pass a numeric Blog ID (call `list_blogs` to list IDs) or define BLOGGER_BLOG_ALIASES."
            )
        return raw, None

    def _is_own_blog_host(self, host: str) -> bool:
        domains: Tuple[str, ...] = self.cfg["blog_domains"]
        return any(host == d or host.endswith("." + d) for d in domains)

    def _load_fb_shared(self) -> Dict[str, Any]:
        p: Path = self.cfg["fb_shared_file"]
        if not p.is_file():
            return {}
        try:
            with p.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_fb_shared(self, data: Dict[str, Any]) -> None:
        p: Path = self.cfg["fb_shared_file"]
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)

    def _load_env_token(self) -> Optional[Dict[str, Any]]:
        raw_tok_json = str(self.cfg.get("token_json", "")).strip()
        if raw_tok_json:
            try:
                if raw_tok_json.startswith("{"):
                    return json.loads(raw_tok_json)
                return json.loads(base64.b64decode(raw_tok_json).decode("utf-8"))
            except Exception as err:
                raise RuntimeError(f"Invalid BLOGGER_TOKEN_JSON format: {err}")

        cid = str(self.cfg.get("client_id", "")).strip()
        csec = str(self.cfg.get("client_secret", "")).strip()
        rtok = str(self.cfg.get("refresh_token", "")).strip()
        if cid and csec and rtok:
            return {
                "access_token": "",
                "refresh_token": rtok,
                "token_uri": str(self.cfg.get("token_uri", "https://oauth2.googleapis.com/token")),
                "client_id": cid,
                "client_secret": csec,
                "expires_at": 0,
            }
        return None

    def _get_access_token(self, force_refresh: bool = False) -> str:
        with self._lock:
            token_file: Path = self.cfg["token_file"]
            persist_to_file = False

            if self._mem_token is not None:
                tok = self._mem_token
            elif token_file.is_file():
                with token_file.open("r", encoding="utf-8") as fh:
                    tok = json.load(fh)
                persist_to_file = True
            else:
                env_tok = self._load_env_token()
                if env_tok is None:
                    raise RuntimeError(
                        "Google Blogger OAuth credentials are missing. "
                        "Fix: Run `msa-blogger-mcp auth` (2-minute guided setup) or set "
                        "BLOGGER_CLIENT_ID, BLOGGER_CLIENT_SECRET, and BLOGGER_REFRESH_TOKEN."
                    )
                tok = env_tok

            needs_refresh = (
                force_refresh
                or not tok.get("access_token")
                or time.time() >= float(tok.get("expires_at", 0) or 0)
            )
            if needs_refresh:
                if not tok.get("refresh_token") or not tok.get("client_id") or not tok.get("client_secret"):
                    raise RuntimeError(
                        "OAuth refresh token is missing or incomplete. Fix: Run `msa-blogger-mcp auth` to re-authorize."
                    )
                safe_token_uri = validate_google_token_uri(
                    str(tok.get("token_uri", "https://oauth2.googleapis.com/token"))
                )
                body = urllib.parse.urlencode({
                    "client_id": tok["client_id"],
                    "client_secret": tok["client_secret"],
                    "refresh_token": tok["refresh_token"],
                    "grant_type": "refresh_token",
                }).encode("utf-8")
                status, text, _ = http_request_with_retry(
                    method="POST",
                    url=safe_token_uri,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    data=body,
                    max_retries=self.max_retries,
                    base_delay=self.base_delay,
                    sleep_fn=self.sleep_fn,
                    idempotent=False,
                    allow_redirects=False,
                )
                if status != 200:
                    raise RuntimeError(format_google_api_error(status, text, context="OAuth token refresh"))
                new_tok = json.loads(text)
                tok["access_token"] = new_tok["access_token"]
                tok["expires_at"] = time.time() + int(new_tok.get("expires_in", 3600)) - 60
                if persist_to_file:
                    secure_write_file(token_file, json.dumps(tok, indent=2) + "\n")
                else:
                    self._mem_token = tok
            return str(tok["access_token"])

    def _api(
        self,
        method: str,
        path_or_url: str,
        payload: Optional[Dict[str, Any]] = None,
        context: str = "Blogger API",
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        url = path_or_url if path_or_url.startswith("http") else f"{BLOGGER_API_BASE}{path_or_url}"
        return blogger_api_json(
            method=method,
            url=url,
            get_token_fn=self._get_access_token,
            payload=payload,
            context=context,
            max_retries=self.max_retries,
            base_delay=self.base_delay,
            sleep_fn=self.sleep_fn,
        )

    def _fetch_all_blogger_posts(
        self,
        blog_id: str,
        status_query: str = "status=LIVE&status=SCHEDULED",
        fetch_bodies: bool = False,
        max_pages: int = 15,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        items: List[Dict[str, Any]] = []
        page_token = None
        pages = 0
        fb_str = "true" if fetch_bodies else "false"
        while pages < max_pages:
            pages += 1
            path = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts?maxResults=50&fetchBodies={fb_str}&{status_query}&view=ADMIN"
            if page_token:
                path += f"&pageToken={urllib.parse.quote(page_token, safe='')}"
            data, err = self._api("GET", path, context="Fetch Blogger posts")
            if err:
                return [], err
            assert data is not None
            items.extend(data.get("items", []))
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return items, None

    # -------------------------------------------------------------------------
    # 1. Blog Discovery Tools
    # -------------------------------------------------------------------------

    def tool_list_blogs(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        data, err = self._api("GET", "/users/self/blogs", context="List blogs")
        if err:
            return err, True
        assert data is not None
        raw_items = data.get("items") or []
        blogs = [
            {
                "blog_id": str(b.get("id", "")),
                "name": b.get("name", ""),
                "url": b.get("url", ""),
                "status": b.get("status", ""),
                "posts_count": int((b.get("posts") or {}).get("totalItems", 0) or 0),
                "pages_count": int((b.get("pages") or {}).get("totalItems", 0) or 0),
                "updated": b.get("updated", ""),
            }
            for b in raw_items
        ]
        out: Dict[str, Any] = {"count": len(blogs), "blogs": blogs}
        if self.cfg.get("blog_aliases"):
            out["configured_aliases"] = self.cfg["blog_aliases"]
        return json.dumps(out, indent=2, ensure_ascii=False), False

    def tool_get_blog_info(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_url = str(args.get("blog_url", "")).strip()
        if blog_url:
            q = urllib.parse.quote(blog_url, safe="")
            data, err = self._api("GET", f"/blogs/byurl?url={q}&view=ADMIN", context="Get blog by URL")
        else:
            blog_id, b_err = self._resolve_blog_id(args)
            if b_err:
                return b_err, True
            data, err = self._api("GET", f"/blogs/{urllib.parse.quote(blog_id, safe='')}?view=ADMIN", context="Get blog info")
        if err:
            return err, True
        assert data is not None
        info = {
            "blog_id": str(data.get("id", "")),
            "name": data.get("name", ""),
            "description": data.get("description", ""),
            "url": data.get("url", ""),
            "published": data.get("published", ""),
            "updated": data.get("updated", ""),
            "posts_count": int((data.get("posts") or {}).get("totalItems", 0) or 0),
            "pages_count": int((data.get("pages") or {}).get("totalItems", 0) or 0),
            "locale": data.get("locale", {}),
        }
        return json.dumps(info, indent=2, ensure_ascii=False), False

    # -------------------------------------------------------------------------
    # 2. Post Management Tools (+ Markdown Pipeline)
    # -------------------------------------------------------------------------

    def tool_list_posts(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True

        status_opt = str(args.get("status", "all")).lower()
        statuses = ["LIVE", "DRAFT", "SCHEDULED"] if status_opt == "all" else [status_opt.upper()]

        max_results = int(args.get("max_results", 10))
        include_body = bool(args.get("include_body", False))
        order_by = str(args.get("order_by", "published")).lower()
        labels_arg = args.get("labels")
        page_token = str(args.get("page_token", "")).strip()

        q_parts = [
            f"maxResults={max_results}",
            f"fetchBodies={'true' if include_body else 'false'}",
            f"orderBy={urllib.parse.quote(order_by, safe='')}",
            "view=ADMIN",
        ]
        for st in statuses:
            q_parts.append(f"status={st}")
        if labels_arg:
            joined = ",".join(str(x).strip() for x in labels_arg if str(x).strip()) if isinstance(labels_arg, list) else str(labels_arg).strip()
            if joined:
                q_parts.append(f"labels={urllib.parse.quote(joined, safe=',')}")
        if page_token:
            q_parts.append(f"pageToken={urllib.parse.quote(page_token, safe='')}")

        path = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts?" + "&".join(q_parts)
        data, err = self._api("GET", path, context="List posts")
        if err:
            return err, True
        assert data is not None
        items = [_compact_post(p, include_body=include_body, blog_id=blog_id) for p in (data.get("items") or [])]
        out: Dict[str, Any] = {"blog_id": blog_id, "count": len(items), "posts": items}
        if data.get("nextPageToken"):
            out["next_page_token"] = data["nextPageToken"]
        return json.dumps(out, indent=2, ensure_ascii=False), False

    def tool_search_posts(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        query = str(args["query"]).strip()
        order_by = str(args.get("order_by", "published")).lower()
        include_body = bool(args.get("include_body", False))
        max_results = int(args.get("max_results", 10))

        path = (
            f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/search"
            f"?q={urllib.parse.quote(query, safe='')}"
            f"&orderBy={urllib.parse.quote(order_by, safe='')}"
            f"&fetchBodies={'true' if include_body else 'false'}"
        )
        data, err = self._api("GET", path, context="Search posts")
        if err:
            return err, True
        assert data is not None
        raw_items = (data.get("items") or [])[:max_results]
        posts = [_compact_post(p, include_body=include_body, blog_id=blog_id) for p in raw_items]
        return json.dumps({"blog_id": blog_id, "query": query, "count": len(posts), "posts": posts}, indent=2, ensure_ascii=False), False

    def tool_get_post(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        post_id = str(args.get("post_id", "")).strip()
        post_path = str(args.get("path", "")).strip()
        include_body = bool(args.get("include_body", True))
        verbose = bool(args.get("verbose", False))

        if not post_id and not post_path:
            return "Error: Provide either 'post_id' or URL 'path' (e.g. '/2026/12/my-post.html').", True

        if post_id:
            api_path = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}?view=ADMIN"
        else:
            if not post_path.startswith("/"):
                post_path = "/" + post_path
            api_path = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/bypath?path={urllib.parse.quote(post_path, safe='/')}&view=ADMIN"

        data, err = self._api("GET", api_path, context="Get post")
        if err:
            return err, True
        assert data is not None
        return json.dumps(_compact_post(data, include_body=include_body, verbose=verbose, blog_id=blog_id), indent=2, ensure_ascii=False), False

    def tool_create_post(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True

        title = str(args["title"])
        content_format = _resolve_content_format(args, default="html")
        final_html = _prepare_html_body(str(args["html_content"]), content_format)
        labels = args.get("labels")
        is_draft = bool(args.get("is_draft", True))
        publish_date_iso = str(args.get("publish_date_iso", "")).strip()
        custom_meta_data = args.get("custom_meta_data")
        reader_comments = args.get("reader_comments")
        dry_run = bool(args.get("dry_run", False))

        body: Dict[str, Any] = {"kind": "blogger#post", "title": title, "content": final_html}
        if labels is not None:
            body["labels"] = labels
        if custom_meta_data is not None:
            body["customMetaData"] = custom_meta_data
        if reader_comments is not None:
            body["readerComments"] = reader_comments

        initial_draft = True if publish_date_iso else is_draft
        endpoint = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts?isDraft={'true' if initial_draft else 'false'}"

        if dry_run:
            preview = {
                "dry_run": True,
                "action": "create_post",
                "method": "POST",
                "endpoint": endpoint,
                "content_format": content_format,
                "will_schedule_for": publish_date_iso or None,
                "effective_status": "SCHEDULED" if publish_date_iso else ("DRAFT" if is_draft else "LIVE"),
                "payload_summary": {
                    "title": title,
                    "content_length": len(final_html),
                    "labels": labels or [],
                    "is_draft": is_draft,
                },
                "rendered_html_preview": final_html[:800],
            }
            return json.dumps(preview, indent=2, ensure_ascii=False), False

        post, err = self._api("POST", endpoint, payload=body, context="Create post")
        if err:
            return err, True
        assert post is not None
        post_id = str(post.get("id", ""))

        if publish_date_iso:
            pub_q = urllib.parse.quote(publish_date_iso, safe="")
            pub_path = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}/publish?publishDate={pub_q}"
            sched_post, s_err = self._api("POST", pub_path, context="Schedule created post")
            if s_err:
                return f"Draft created (ID: {post_id}), but scheduling failed: {s_err}", True
            assert sched_post is not None
            post = sched_post

        return json.dumps(_compact_post(post, include_body=False, verbose=True, blog_id=blog_id), indent=2, ensure_ascii=False), False

    def tool_update_post(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True

        post_id = str(args["post_id"]).strip()
        dry_run = bool(args.get("dry_run", False))
        content_format = _resolve_content_format(args, default="html")

        patch_body: Dict[str, Any] = {}
        if "title" in args:
            patch_body["title"] = args["title"]
        if "html_content" in args:
            patch_body["content"] = _prepare_html_body(str(args["html_content"]), content_format)
        if "labels" in args:
            patch_body["labels"] = args["labels"]
        if "published" in args:
            patch_body["published"] = args["published"]
        if "custom_meta_data" in args:
            patch_body["customMetaData"] = args["custom_meta_data"]
        if "reader_comments" in args:
            patch_body["readerComments"] = args["reader_comments"]

        if not patch_body:
            return "Error: Provide at least one field to update (title, html_content, labels, published, custom_meta_data, or reader_comments).", True

        endpoint = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}"
        if dry_run:
            summary_fields = {
                k: (f"<{len(v)} chars>" if k == "content" and isinstance(v, str) else v)
                for k, v in patch_body.items()
            }
            out_preview: Dict[str, Any] = {
                "dry_run": True,
                "action": "update_post",
                "method": "PATCH",
                "endpoint": endpoint,
                "post_id": post_id,
                "content_format": content_format,
                "patched_fields_only": summary_fields,
                "omitted_fields_preserved": True,
            }
            if "content" in patch_body:
                out_preview["rendered_html_preview"] = str(patch_body["content"])[:800]
            return json.dumps(out_preview, indent=2, ensure_ascii=False), False

        updated, err = self._api("PATCH", endpoint, payload=patch_body, context=f"Update post {post_id}")
        if err:
            return err, True
        assert updated is not None
        return json.dumps(_compact_post(updated, include_body=False, verbose=True, blog_id=blog_id), indent=2, ensure_ascii=False), False

    def tool_publish_post(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        post_id = str(args["post_id"]).strip()
        publish_date_iso = str(args.get("publish_date_iso", "")).strip()
        dry_run = bool(args.get("dry_run", False))

        endpoint = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}/publish"
        if publish_date_iso:
            endpoint += f"?publishDate={urllib.parse.quote(publish_date_iso, safe='')}"

        if dry_run:
            return json.dumps({
                "dry_run": True,
                "action": "publish_post",
                "method": "POST",
                "endpoint": endpoint,
                "post_id": post_id,
                "publish_date_iso": publish_date_iso or "IMMEDIATE",
            }, indent=2, ensure_ascii=False), False

        published, err = self._api("POST", endpoint, context=f"Publish post {post_id}")
        if err:
            return err, True
        assert published is not None
        return json.dumps(_compact_post(published, include_body=False, verbose=True, blog_id=blog_id), indent=2, ensure_ascii=False), False

    def tool_revert_post_to_draft(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        post_id = str(args["post_id"]).strip()
        dry_run = bool(args.get("dry_run", False))
        endpoint = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}/revert"

        if dry_run:
            return json.dumps({
                "dry_run": True,
                "action": "revert_post_to_draft",
                "method": "POST",
                "endpoint": endpoint,
                "post_id": post_id,
            }, indent=2, ensure_ascii=False), False

        reverted, err = self._api("POST", endpoint, context=f"Revert post {post_id} to draft")
        if err:
            return err, True
        assert reverted is not None
        return json.dumps(_compact_post(reverted, include_body=False, verbose=True, blog_id=blog_id), indent=2, ensure_ascii=False), False

    def tool_delete_post(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        post_id = str(args["post_id"]).strip()
        use_trash = bool(args.get("use_trash", False))
        dry_run = bool(args.get("dry_run", False))
        confirm = bool(args.get("confirm", False))

        endpoint = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}"
        if use_trash:
            endpoint += "?useTrash=true"

        if dry_run:
            return json.dumps({
                "dry_run": True,
                "action": "delete_post",
                "method": "DELETE",
                "endpoint": endpoint,
                "post_id": post_id,
                "use_trash": use_trash,
                "confirm_provided": confirm,
            }, indent=2, ensure_ascii=False), False

        if not confirm:
            return (
                "Safety guardrail blocked delete_post: Deletion is permanent unless use_trash=true. "
                "Re-run with `confirm: true` after verifying the post_id (or pass `dry_run: true` to preview)."
            ), True

        _, err = self._api("DELETE", endpoint, context=f"Delete post {post_id}")
        if err:
            return err, True
        return json.dumps({"deleted": True, "post_id": post_id, "moved_to_trash": use_trash}, indent=2), False

    # -------------------------------------------------------------------------
    # Content Engineering, SEO Linter, Image Bridge, Backup & Safe Bulk Tools
    # -------------------------------------------------------------------------

    def tool_preview_formatted_html(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        raw = str(args["content"])
        fmt = _resolve_content_format(args, default="markdown")
        sanitize = bool(args.get("sanitize", True))
        if fmt == "markdown":
            rendered = markdown_to_blogger_html(raw, sanitize=sanitize)
        else:
            rendered = sanitize_blogger_html(raw) if sanitize else raw

        out: Dict[str, Any] = {
            "input_format": fmt,
            "sanitized": sanitize,
            "html_length": len(rendered),
            "html_content": rendered,
        }
        if bool(args.get("include_seo_audit", True)):
            out["seo_audit"] = audit_post_html_content(rendered)
        return json.dumps(out, indent=2, ensure_ascii=False), False

    def tool_audit_post_html(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        raw_html = args.get("html_content")
        post_id = str(args.get("post_id", "")).strip()
        title = str(args.get("title", "")).strip()
        meta_desc = str(args.get("custom_meta_data", "")).strip()

        if raw_html is not None and str(raw_html).strip():
            fmt = _resolve_content_format(args, default="html")
            html_to_check = _prepare_html_body(str(raw_html), fmt)
        elif post_id:
            blog_id, b_err = self._resolve_blog_id(args)
            if b_err:
                return b_err, True
            post, err = self._api(
                "GET",
                f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}?view=ADMIN",
                context=f"Fetch post {post_id} for SEO audit",
            )
            if err:
                return err, True
            assert post is not None
            html_to_check = str(post.get("content", ""))
            title = title or str(post.get("title", ""))
            meta_desc = meta_desc or str(post.get("customMetaData", ""))
        else:
            return "Error: Provide either 'html_content' or 'post_id' to audit.", True

        report = audit_post_html_content(html_to_check, title=title, custom_meta_data=meta_desc)
        if post_id:
            report["post_id"] = post_id
        return json.dumps(report, indent=2, ensure_ascii=False), False

    def tool_upload_image_asset(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        wants_delete = bool(args.get("delete_local")) or bool(args.get("delete_after_upload"))
        return upload_via_pluggable_bridge(
            cfg=self.cfg,
            strip_image_fn=strip_image_metadata,
            clean_svg_fn=clean_svg_code,
            image_path=str(args.get("image_path", "")),
            image_base64=str(args.get("image_base64", "")),
            filename=str(args.get("filename", "")),
            provider=str(args.get("provider", "auto")),
            alt_text=str(args.get("alt_text", "")),
            delete_after_upload=wants_delete,
            confirm_delete=bool(args.get("confirm_delete", False)),
            max_retries=self.max_retries,
            base_delay=self.base_delay,
            sleep_fn=self.sleep_fn,
        )

    def tool_export_post_to_markdown(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        post_id = str(args["post_id"]).strip()
        post, err = self._api(
            "GET",
            f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}?view=ADMIN",
            context=f"Export post {post_id}",
        )
        if err:
            return err, True
        assert post is not None

        md_doc = format_post_as_markdown_with_frontmatter(post, blog_id=blog_id)
        output_dir_raw = str(args.get("output_dir", "")).strip()
        if not output_dir_raw:
            return md_doc, False

        try:
            out_dir = safe_resolve_output_dir(output_dir_raw, allowed_root=str(self.cfg.get("backup_root", "")))
        except PathSecurityError as sec_err:
            return f"Security Error: {sec_err}", True

        out_dir.mkdir(parents=True, exist_ok=True)
        fname = safe_post_filename(post, ext=".md")
        dest = out_dir / fname
        try:
            assert_no_symlink_in_path(dest, check_target=True)
            dest.resolve().relative_to(out_dir)
            atomic_write_no_symlink(dest, md_doc)
        except (FileSecurityError, ValueError) as sec_err:
            return f"Security Error: {sec_err}", True

        return json.dumps({
            "exported": True,
            "post_id": post_id,
            "blog_id": blog_id,
            "saved_path": str(dest),
            "bytes": len(md_doc.encode("utf-8")),
            "preview": md_doc[:600],
        }, indent=2, ensure_ascii=False), False

    def tool_backup_blog(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        return run_backup_blog(
            blog_id=blog_id,
            api_fn=lambda m, p, pl, ctx: self._api(m, p, payload=pl, context=ctx),
            output_dir_raw=str(args["output_dir"]),
            allowed_root=str(self.cfg.get("backup_root", "")),
            status_filter=str(args.get("status", "all")),
            export_format=str(args.get("format", "markdown")),
            max_posts=int(args.get("max_posts", 200)),
            page_delay_seconds=0.1,
            sleep_fn=self.sleep_fn,
        )

    def tool_bulk_manage_labels(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        return run_bulk_manage_labels(
            blog_id=blog_id,
            api_fn=lambda m, p, pl, ctx: self._api(m, p, payload=pl, context=ctx),
            filter_label=str(args.get("filter_label", "")),
            status_filter=str(args.get("status", "all")),
            add_labels=args.get("add_labels"),
            remove_labels=args.get("remove_labels"),
            max_posts=int(args.get("max_posts", 20)),
            dry_run=bool(args.get("dry_run", True)),
        )

    def tool_bulk_find_replace(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        return run_bulk_find_replace(
            blog_id=blog_id,
            api_fn=lambda m, p, pl, ctx: self._api(m, p, payload=pl, context=ctx),
            find_pattern=str(args["find"]),
            replace_with=str(args["replace"]),
            is_regex=bool(args.get("is_regex", False)),
            status_filter=str(args.get("status", "all")),
            filter_label=str(args.get("filter_label", "")),
            max_posts=int(args.get("max_posts", 20)),
            dry_run=bool(args.get("dry_run", True)),
        )

    # -------------------------------------------------------------------------
    # Backward-Compatible Post Tools (Preserves Existing Workflows 100%)
    # -------------------------------------------------------------------------

    def tool_create_blogger_post(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True

        title = str(args["title"])
        html_content = sanitize_blogger_html(str(args["html_content"]))
        labels = args.get("labels")
        publish_date_iso = str(args.get("publish_date_iso", "")).strip()
        dry_run = bool(args.get("dry_run", False))

        if dry_run:
            return self.tool_create_post({
                "blog_id": blog_id,
                "title": title,
                "html_content": html_content,
                "labels": labels,
                "is_draft": True,
                "publish_date_iso": publish_date_iso,
                "dry_run": True,
            })

        body: Dict[str, Any] = {"kind": "blogger#post", "title": title, "content": html_content}
        if labels:
            body["labels"] = labels

        post, err = self._api("POST", f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts?isDraft=true", payload=body, context="Create Blogger draft")
        if err:
            return err, True
        assert post is not None
        post_id = str(post["id"])
        edit_url = f"https://www.blogger.com/blog/post/edit/{blog_id}/{post_id}"

        if publish_date_iso:
            pub_q = urllib.parse.quote(publish_date_iso, safe="")
            scheduled, s_err = self._api(
                "POST",
                f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}/publish?publishDate={pub_q}",
                context="Schedule Blogger post",
            )
            if s_err:
                return f"Draft created (ID: {post_id}, Edit URL: {edit_url}), but scheduling failed: {s_err}", True
            assert scheduled is not None
            return (
                "Post scheduled successfully!\n"
                f"Post ID: {post_id}\n"
                f"Edit URL: {edit_url}\n"
                f"Scheduled Time: {publish_date_iso}\n"
                f"URL: {scheduled.get('url', 'N/A')}"
            ), False

        return (
            "Draft saved successfully!\n"
            f"Post ID: {post_id}\n"
            f"Edit URL: {edit_url}"
        ), False

    def tool_schedule_blogger_post(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        post_id = str(args["post_id"]).strip()
        publish_date_iso = str(args["publish_date_iso"]).strip()
        pub_q = urllib.parse.quote(publish_date_iso, safe="")
        scheduled, err = self._api(
            "POST",
            f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}/publish?publishDate={pub_q}",
            context=f"Schedule post {post_id}",
        )
        if err:
            return err, True
        assert scheduled is not None
        return (
            "Draft scheduled successfully!\n"
            f"Post ID: {post_id}\n"
            f"Scheduled Time: {publish_date_iso}\n"
            f"URL: {scheduled.get('url', 'N/A')}"
        ), False

    def tool_list_recent_posts(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        max_results = int(args.get("max_results", 5))
        path = (
            f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts"
            f"?maxResults={max_results}&fetchBodies=false&status=LIVE&status=DRAFT&status=SCHEDULED&view=ADMIN"
        )
        data, err = self._api("GET", path, context="List recent posts")
        if err:
            return err, True
        assert data is not None
        items = data.get("items") or []
        if not items:
            return "No posts found.", False
        lines = [
            f"- [{p.get('status')}] {p.get('title')} (ID: {p.get('id')}, Date: {p.get('published', 'Draft')}, URL: {p.get('url', 'N/A')})"
            for p in items
        ]
        return "\n".join(lines), False

    # -------------------------------------------------------------------------
    # 3. Page Management Tools
    # -------------------------------------------------------------------------

    def tool_list_pages(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        status_opt = str(args.get("status", "all")).lower()
        statuses = ["LIVE", "DRAFT"] if status_opt == "all" else [status_opt.upper()]
        max_results = int(args.get("max_results", 20))
        include_body = bool(args.get("include_body", False))
        page_token = str(args.get("page_token", "")).strip()

        q_parts = [
            f"maxResults={max_results}",
            f"fetchBodies={'true' if include_body else 'false'}",
            "view=ADMIN",
        ]
        for st in statuses:
            q_parts.append(f"status={st}")
        if page_token:
            q_parts.append(f"pageToken={urllib.parse.quote(page_token, safe='')}")

        data, err = self._api("GET", f"/blogs/{urllib.parse.quote(blog_id, safe='')}/pages?" + "&".join(q_parts), context="List pages")
        if err:
            return err, True
        assert data is not None
        pages = [_compact_page(pg, include_body=include_body, blog_id=blog_id) for pg in (data.get("items") or [])]
        out: Dict[str, Any] = {"blog_id": blog_id, "count": len(pages), "pages": pages}
        if data.get("nextPageToken"):
            out["next_page_token"] = data["nextPageToken"]
        return json.dumps(out, indent=2, ensure_ascii=False), False

    def tool_get_page(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        page_id = str(args["page_id"]).strip()
        include_body = bool(args.get("include_body", True))
        data, err = self._api(
            "GET",
            f"/blogs/{urllib.parse.quote(blog_id, safe='')}/pages/{urllib.parse.quote(page_id, safe='')}?view=ADMIN",
            context=f"Get page {page_id}",
        )
        if err:
            return err, True
        assert data is not None
        return json.dumps(_compact_page(data, include_body=include_body, blog_id=blog_id), indent=2, ensure_ascii=False), False

    def tool_create_page(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        title = str(args["title"])
        html_content = sanitize_blogger_html(str(args["html_content"]))
        is_draft = bool(args.get("is_draft", True))
        dry_run = bool(args.get("dry_run", False))

        endpoint = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/pages?isDraft={'true' if is_draft else 'false'}"
        body = {"kind": "blogger#page", "title": title, "content": html_content}

        if dry_run:
            return json.dumps({
                "dry_run": True,
                "action": "create_page",
                "method": "POST",
                "endpoint": endpoint,
                "effective_status": "DRAFT" if is_draft else "LIVE",
                "payload_summary": {"title": title, "content_length": len(html_content), "is_draft": is_draft},
            }, indent=2, ensure_ascii=False), False

        created, err = self._api("POST", endpoint, payload=body, context="Create page")
        if err:
            return err, True
        assert created is not None
        return json.dumps(_compact_page(created, include_body=False, blog_id=blog_id), indent=2, ensure_ascii=False), False

    def tool_update_page(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        page_id = str(args["page_id"]).strip()
        dry_run = bool(args.get("dry_run", False))

        patch_body: Dict[str, Any] = {}
        if "title" in args:
            patch_body["title"] = args["title"]
        if "html_content" in args:
            patch_body["content"] = sanitize_blogger_html(str(args["html_content"]))
        publish_flag = args.get("publish")
        revert_flag = args.get("revert")

        if not patch_body and publish_flag is None and revert_flag is None:
            return "Error: Provide at least one field to update (title, html_content, publish, or revert).", True

        q_params = []
        if publish_flag is True:
            q_params.append("publish=true")
        elif revert_flag is True:
            q_params.append("revert=true")
        qs = ("?" + "&".join(q_params)) if q_params else ""
        endpoint = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/pages/{urllib.parse.quote(page_id, safe='')}{qs}"

        if dry_run:
            summary_fields = {
                k: (f"<{len(v)} chars>" if k == "content" and isinstance(v, str) else v)
                for k, v in patch_body.items()
            }
            return json.dumps({
                "dry_run": True,
                "action": "update_page",
                "method": "PATCH",
                "endpoint": endpoint,
                "page_id": page_id,
                "patched_fields_only": summary_fields,
            }, indent=2, ensure_ascii=False), False

        updated, err = self._api("PATCH", endpoint, payload=patch_body, context=f"Update page {page_id}")
        if err:
            return err, True
        assert updated is not None
        return json.dumps(_compact_page(updated, include_body=False, blog_id=blog_id), indent=2, ensure_ascii=False), False

    def tool_delete_page(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        page_id = str(args["page_id"]).strip()
        use_trash = bool(args.get("use_trash", False))
        dry_run = bool(args.get("dry_run", False))
        confirm = bool(args.get("confirm", False))

        endpoint = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/pages/{urllib.parse.quote(page_id, safe='')}"
        if use_trash:
            endpoint += "?useTrash=true"

        if dry_run:
            return json.dumps({
                "dry_run": True,
                "action": "delete_page",
                "method": "DELETE",
                "endpoint": endpoint,
                "page_id": page_id,
                "use_trash": use_trash,
                "confirm_provided": confirm,
            }, indent=2, ensure_ascii=False), False

        if not confirm:
            return (
                "Safety guardrail blocked delete_page: Page deletion is destructive. "
                "Re-run with `confirm: true` after verifying page_id (or pass `dry_run: true` to preview)."
            ), True

        _, err = self._api("DELETE", endpoint, context=f"Delete page {page_id}")
        if err:
            return err, True
        return json.dumps({"deleted": True, "page_id": page_id, "moved_to_trash": use_trash}, indent=2), False

    # -------------------------------------------------------------------------
    # 4. Content Utility Tools
    # -------------------------------------------------------------------------

    def tool_list_labels(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        status_opt = str(args.get("status", "all")).lower()
        sq = "status=LIVE&status=DRAFT&status=SCHEDULED" if status_opt == "all" else f"status={status_opt.upper()}"

        items, err = self._fetch_all_blogger_posts(blog_id=blog_id, status_query=sq, fetch_bodies=False, max_pages=10)
        if err:
            return err, True

        counts: Counter[str] = Counter()
        for p in items:
            for lb in (p.get("labels") or []):
                s = str(lb).strip()
                if s:
                    counts[s] += 1

        ranked = [{"label": k, "post_count": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))]
        return json.dumps({
            "blog_id": blog_id,
            "posts_scanned": len(items),
            "unique_labels_count": len(ranked),
            "labels": ranked,
        }, indent=2, ensure_ascii=False), False

    def tool_list_comments(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True
        post_id = str(args.get("post_id", "")).strip()
        status_opt = str(args.get("status", "live")).lower()
        max_results = int(args.get("max_results", 20))
        page_token = str(args.get("page_token", "")).strip()

        q_parts = [f"maxResults={max_results}", "fetchBodies=true", f"status={status_opt.upper()}"]
        if post_id:
            q_parts.append("view=ADMIN")
            base = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(post_id, safe='')}/comments"
        else:
            base = f"/blogs/{urllib.parse.quote(blog_id, safe='')}/comments"
        if page_token:
            q_parts.append(f"pageToken={urllib.parse.quote(page_token, safe='')}")

        data, err = self._api("GET", f"{base}?" + "&".join(q_parts), context="List comments")
        if err:
            return err, True
        assert data is not None

        comments = []
        for c in (data.get("items") or []):
            _, _, plain = extract_post_media_and_summary(c.get("content", ""), max_chars=500)
            comments.append({
                "comment_id": str(c.get("id", "")),
                "post_id": str((c.get("post") or {}).get("id") or post_id),
                "status": c.get("status", "LIVE"),
                "author": (c.get("author") or {}).get("displayName", "Anonymous"),
                "published": c.get("published", ""),
                "updated": c.get("updated", ""),
                "text": plain,
            })

        out: Dict[str, Any] = {"blog_id": blog_id, "count": len(comments), "comments": comments}
        if data.get("nextPageToken"):
            out["next_page_token"] = data["nextPageToken"]
        return json.dumps(out, indent=2, ensure_ascii=False), False

    # -------------------------------------------------------------------------
    # 5. CDN Media, Persistent Memory & Social Deduplication Tools
    # -------------------------------------------------------------------------

    def _upload_bytes_to_github(self, raw_bytes: bytes, safe_name: str, commit_msg: str) -> Tuple[str, bool]:
        gh_token = self.cfg.get("image_github_token") or self.cfg["github_token"]
        gh_repo = self.cfg.get("image_github_repo") or self.cfg["github_repo"]
        gh_branch = self.cfg.get("image_github_branch") or self.cfg["github_branch"]
        if not gh_token or not gh_repo:
            return "Error: GITHUB_TOKEN and GITHUB_REPO (or IMAGE_GITHUB_TOKEN / IMAGE_GITHUB_REPO) must be configured.", True

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        remote_path = f"images/{timestamp}_{safe_name}"
        encoded = base64.b64encode(raw_bytes).decode("utf-8")

        api_url = f"https://api.github.com/repos/{gh_repo}/contents/{remote_path}"
        headers = {
            "Authorization": f"Bearer {gh_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": f"msa-blogger-mcp/{__version__}",
        }
        payload = json.dumps({
            "message": commit_msg,
            "content": encoded,
            "branch": gh_branch,
        }).encode("utf-8")

        status, text, _ = http_request_with_retry(
            "PUT",
            api_url,
            headers=headers,
            data=payload,
            max_retries=self.max_retries,
            base_delay=self.base_delay,
            sleep_fn=self.sleep_fn,
            idempotent=False,
            allow_redirects=False,
        )
        if status in (200, 201):
            cdn_url = f"https://cdn.jsdelivr.net/gh/{gh_repo}@{gh_branch}/{remote_path}"
            return cdn_url, False
        return f"GitHub upload failed ({status}): {text}", True

    def tool_upload_image(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        image_path = str(args["image_path"]).strip()
        wants_delete = bool(args.get("delete_local")) or bool(args.get("delete_after_upload"))
        confirm_delete = bool(args.get("confirm_delete", False))

        try:
            src_path, raw_bytes, detected_fmt = read_validated_local_image(image_path, max_bytes=MAX_IMAGE_BYTES)
        except FileNotFoundError:
            return f"Error: Image file not found: {image_path}", True
        except FileSecurityError as sec_err:
            return f"Security Error: {sec_err}", True

        ext_map = {"png": ".png", "jpeg": ".jpg", "webp": ".webp", "gif": ".gif", "svg": ".svg"}
        safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "-", src_path.stem) or "image"
        safe_name = f"{safe_stem}{ext_map[detected_fmt]}"

        if detected_fmt == "svg":
            try:
                clean_bytes = clean_svg_code(raw_bytes.decode("utf-8")).encode("utf-8")
            except Exception as svg_err:
                return f"Security Error: SVG validation/sanitization failed: {svg_err}", True
        else:
            clean_bytes = strip_image_metadata(raw_bytes)

        cdn_url, is_err = self._upload_bytes_to_github(clean_bytes, safe_name, f"Upload cleaned image: {safe_name}")
        if is_err:
            return cdn_url, True

        deleted_note = ""
        if wants_delete:
            if not confirm_delete:
                deleted_note = "\n[Local image preserved: set confirm_delete=true alongside delete_local=true to delete local files]"
            else:
                try:
                    if not src_path.is_symlink() and src_path.is_file():
                        src_path.unlink()
                        deleted_note = "\n[Local image deleted after upload]"
                except OSError as err:
                    deleted_note = f"\n[Warning: uploaded successfully, could not delete local file: {err}]"

        return f"{cdn_url}{deleted_note}", False

    def tool_upload_svg_diagram(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        svg_code = str(args["svg_code"])
        filename = str(args.get("filename", "diagram.svg"))

        if "<svg" not in svg_code.lower():
            return "Error: Valid <svg>...</svg> markup is required.", True

        try:
            cleaned_svg = clean_svg_code(svg_code)
        except Exception as svg_err:
            return f"Security Error: Invalid or unsafe SVG markup: {svg_err}", True
        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "-", Path(filename).name)
        if not safe_name.lower().endswith(".svg"):
            safe_name += ".svg"

        return self._upload_bytes_to_github(
            cleaned_svg.encode("utf-8"),
            safe_name,
            f"Upload SVG diagram: {safe_name}",
        )

    def tool_read_blog_memory(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        mem_file: Path = self.cfg["memory_file"]
        if not mem_file.is_file():
            return (
                f"Blog memory file does not exist yet ({mem_file}). "
                "Use `update_blog_memory` or `append_blog_memory` to create it."
            ), False
        return mem_file.read_text(encoding="utf-8"), False

    def tool_append_blog_memory(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        entry = str(args["entry"]).strip()
        if not entry:
            return "Error: 'entry' text cannot be empty.", True

        mem_file: Path = self.cfg["memory_file"]
        mem_file.parent.mkdir(parents=True, exist_ok=True)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        block = f"\n\n### Memory Update ({now_str})\n{entry}\n"
        with mem_file.open("a", encoding="utf-8") as fh:
            fh.write(block)
        return f"Appended memory entry to: {mem_file}", False

    def tool_update_blog_memory(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        content = str(args["content"]).strip()
        if not content:
            return "Error: Memory 'content' cannot be empty.", True

        mem_file: Path = self.cfg["memory_file"]
        mem_bak: Path = self.cfg["memory_backup"]
        mem_file.parent.mkdir(parents=True, exist_ok=True)
        if mem_file.is_file():
            shutil.copy2(mem_file, mem_bak)

        mem_file.write_text(content + "\n", encoding="utf-8")
        return f"Updated {mem_file} (previous version backed up to {mem_bak.name}).", False

    def tool_get_unshared_fb_posts(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True

        limit = max(1, min(int(args.get("limit", 50)), 100))
        status_filter = str(args.get("status_filter", "ALL")).upper()
        if status_filter == "LIVE":
            status_query = "status=LIVE"
        elif status_filter == "SCHEDULED":
            status_query = "status=SCHEDULED"
        else:
            status_query = "status=LIVE&status=SCHEDULED"

        shared = self._load_fb_shared()
        all_items, err = self._fetch_all_blogger_posts(blog_id=blog_id, status_query=status_query, fetch_bodies=True, max_pages=10)
        if err:
            return err, True
        collected = []

        for p in all_items:
            pid = str(p.get("id", ""))
            if not pid or pid in shared:
                continue
            featured_img, is_svg, excerpt = extract_post_media_and_summary(p.get("content", ""))
            collected.append({
                "post_id": pid,
                "status": p.get("status"),
                "title": p.get("title"),
                "url": p.get("url", ""),
                "published": p.get("published", ""),
                "labels": p.get("labels", []),
                "featured_image_url": featured_img,
                "featured_image_is_svg": is_svg,
                "summary_excerpt": excerpt,
            })
            if len(collected) >= limit:
                break

        collected.sort(key=lambda x: x.get("published") or "")

        result = {
            "total_already_shared": len(shared),
            "unshared_count_returned": len(collected),
            "live_count": sum(1 for x in collected if x["status"] == "LIVE"),
            "scheduled_count": sum(1 for x in collected if x["status"] == "SCHEDULED"),
            "posts": collected,
        }
        return json.dumps(result, indent=2, ensure_ascii=False), False

    def tool_audit_fb_blogger_urls(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id, b_err = self._resolve_blog_id(args)
        if b_err:
            return b_err, True

        urls = args["urls"]
        active_items, err = self._fetch_all_blogger_posts(
            blog_id=blog_id, status_query="status=LIVE&status=SCHEDULED", fetch_bodies=False, max_pages=15
        )
        if err:
            return err, True

        active_by_path = {}
        for p in active_items:
            p_url = p.get("url", "")
            if p_url:
                _, _, path = normalize_blog_url(p_url)
                active_by_path[path] = {
                    "post_id": str(p.get("id", "")),
                    "title": p.get("title", ""),
                    "status": p.get("status", ""),
                    "published": p.get("published", ""),
                    "url": p_url,
                }

        results = []
        for raw_u in urls:
            if not raw_u or not isinstance(raw_u, str):
                continue
            clean_u, host, path = normalize_blog_url(raw_u)

            if not self._is_own_blog_host(host):
                results.append({
                    "input_url": raw_u,
                    "action": "KEEP_NON_BLOGGER",
                    "reason": "External or non-blog URL (do not delete).",
                })
                continue

            if path in ("/", "") or path.startswith("/p/") or path.startswith("/search"):
                results.append({
                    "input_url": raw_u,
                    "action": "KEEP_STATIC_OR_HOME",
                    "reason": "Blog homepage or static page (do not delete).",
                })
                continue

            if path in active_by_path:
                match = active_by_path[path]
                results.append({
                    "input_url": raw_u,
                    "action": "KEEP_ACTIVE_BLOGGER",
                    "post_id": match["post_id"],
                    "title": match["title"],
                    "status": match["status"],
                    "reason": "Post is active on Blogger (safe to record via mark_fb_shared).",
                })
                continue

            try:
                http_status, body_bytes, _, _ = safe_http_fetch(
                    clean_u,
                    headers={"User-Agent": f"msa-blogger-mcp/{__version__}"},
                    timeout=15,
                    max_bytes=MAX_AUDIT_HTML_BYTES,
                )
                body = body_bytes.decode("utf-8", errors="ignore")
                is_dead = (
                    http_status in (404, 410)
                    or "Sorry, the page you were looking for in this blog does not exist" in body
                )
                if is_dead:
                    results.append({
                        "input_url": raw_u,
                        "clean_url": clean_u,
                        "http_status": http_status,
                        "action": "DELETE_DEAD_BLOGGER_POST",
                        "reason": "Post no longer exists on Blogger (HTTP 404/410).",
                    })
                else:
                    results.append({
                        "input_url": raw_u,
                        "clean_url": clean_u,
                        "http_status": http_status,
                        "action": "REVIEW_MANUALLY",
                        "reason": "Not listed in active Blogger posts, but URL did not return 404; review before deleting.",
                    })
            except SSRFError as sec_err:
                results.append({
                    "input_url": raw_u,
                    "action": "REVIEW_MANUALLY",
                    "reason": f"SSRF protection blocked URL fetch ({sec_err}); do not delete automatically.",
                })
            except Exception as exc:
                results.append({
                    "input_url": raw_u,
                    "action": "REVIEW_MANUALLY",
                    "reason": f"Verification failed ({exc}); do not delete automatically.",
                })

        summary = {
            "delete_dead_blogger_count": sum(1 for r in results if r["action"] == "DELETE_DEAD_BLOGGER_POST"),
            "keep_active_blogger_count": sum(1 for r in results if r["action"] == "KEEP_ACTIVE_BLOGGER"),
            "keep_non_blogger_count": sum(
                1 for r in results if r["action"] in ("KEEP_NON_BLOGGER", "KEEP_STATIC_OR_HOME")
            ),
            "results": results,
        }
        return json.dumps(summary, indent=2, ensure_ascii=False), False

    def tool_download_image_for_fb(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        image_url = str(args["image_url"]).strip()
        filename = str(args.get("filename", "")).strip()
        if not image_url.startswith(("http://", "https://")):
            return "Error: A valid http/https 'image_url' is required.", True

        fb_tmp_dir: Path = self.cfg["fb_tmp_dir"]
        try:
            assert_no_symlink_in_path(fb_tmp_dir, check_target=True)
            fb_tmp_dir.mkdir(parents=True, exist_ok=True)
        except FileSecurityError as sec_err:
            return f"Security Error: {sec_err}", True

        try:
            status, raw_bytes, resp_headers, final_url = safe_http_fetch(
                image_url,
                headers={"User-Agent": f"msa-blogger-mcp/{__version__}"},
                timeout=20,
                max_bytes=MAX_IMAGE_BYTES,
            )
        except SSRFError as sec_err:
            return f"Security Error (SSRF blocked): {sec_err}", True
        except Exception as err:
            return f"Image download failed: {err}", True

        if status != 200:
            return f"Image download failed: HTTP {status}", True

        ctype = resp_headers.get("content-type", "").lower()
        detected_fmt = detect_image_format(raw_bytes)
        if (
            detected_fmt == "svg"
            or "svg" in ctype
            or final_url.split("?", 1)[0].lower().endswith(".svg")
            or raw_bytes.lstrip().startswith(b"<svg")
        ):
            return (
                "Error: Image is in SVG format. Social platforms require raster JPG/PNG/WebP images. "
                "Convert the SVG to JPG/PNG or provide a raster image URL."
            ), True

        if detected_fmt not in ("png", "jpeg", "webp", "gif"):
            return (
                "Security Error: Downloaded file is not a valid raster image (magic bytes must match PNG, JPEG, WebP, or GIF)."
            ), True

        ext_map = {"png": ".png", "jpeg": ".jpg", "webp": ".webp", "gif": ".gif"}
        if not filename:
            url_base = Path(urllib.parse.urlparse(final_url).path).name or f"fb_cover{ext_map[detected_fmt]}"
            filename = url_base
        safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "-", Path(filename).stem) or "fb_cover"
        safe_name = f"{safe_stem}{ext_map[detected_fmt]}"

        clean_bytes = strip_image_metadata(raw_bytes)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        local_path = fb_tmp_dir / f"{timestamp}_{safe_name}"
        try:
            assert_no_symlink_in_path(local_path, check_target=True)
            local_path.write_bytes(clean_bytes)
        except FileSecurityError as sec_err:
            return f"Security Error: {sec_err}", True

        return str(local_path), False

    def tool_mark_fb_shared(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        post_id = str(args["post_id"]).strip()
        cleanup_path = str(args.get("cleanup_image_path", "")).strip()
        cleanup_note = ""

        # Validate cleanup path strictly before modifying state or deleting
        if cleanup_path:
            try:
                _, cleanup_note = safe_delete_fb_tmp_image(cleanup_path, self.cfg["fb_tmp_dir"])
            except FileSecurityError as sec_err:
                return f"Security Error: {sec_err}", True

        shared = self._load_fb_shared()
        shared[post_id] = {
            "title": str(args.get("title", "")),
            "blog_url": str(args.get("blog_url", "")),
            "fb_scheduled_time": str(args.get("fb_scheduled_time", "")),
            "marked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._save_fb_shared(shared)
        return f"Post ID {post_id} recorded as shared (total shared: {len(shared)}).{cleanup_note}", False

    # -------------------------------------------------------------------------
    # JSON-RPC 2.0 Dispatcher (Tools + Resources + Resource Templates + Prompts)
    # -------------------------------------------------------------------------

    def handle_jsonrpc(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process one JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if req_id is None:
            return None

        if method == "initialize":
            ver = params.get("protocolVersion", "2024-11-05")
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": ver,
                    "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                    "serverInfo": {"name": "msa-blogger-mcp", "version": __version__},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
        if method == "resources/list":
            self._reload_cfg()
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": build_resources_list(self.cfg)}}
        if method == "resources/templates/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": RESOURCE_TEMPLATES}}
        if method == "resources/read":
            self._reload_cfg()
            uri = str(params.get("uri", ""))
            res_payload, err_obj = read_mcp_resource(
                uri=uri,
                cfg=self.cfg,
                resolve_blog_id_fn=self._resolve_blog_id,
                read_memory_fn=lambda: self.tool_read_blog_memory({})[0],
                api_fn=lambda m, p, pl, ctx: self._api(m, p, payload=pl, context=ctx),
                fetch_all_posts_fn=self._fetch_all_blogger_posts,
            )
            if err_obj is not None:
                return {"jsonrpc": "2.0", "id": req_id, "error": err_obj}
            return {"jsonrpc": "2.0", "id": req_id, "result": res_payload}
        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": PROMPTS}}
        if method == "prompts/get":
            p_name = str(params.get("name", ""))
            p_args = params.get("arguments")
            prompt_res, p_err = get_mcp_prompt(p_name, p_args)
            if p_err is not None:
                return {"jsonrpc": "2.0", "id": req_id, "error": p_err}
            return {"jsonrpc": "2.0", "id": req_id, "result": prompt_res}
        if method == "tools/call":
            name = str(params.get("name", ""))
            raw_args = params.get("arguments")
            self._reload_cfg()
            handler = self._dispatch.get(name)
            if handler is None:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True},
                }

            schema = self._tool_schemas.get(name, {"type": "object", "properties": {}})
            try:
                validated_args = validate_tool_Input(name, schema, raw_args)
                out, is_err = handler(validated_args)
            except ValidationError as verr:
                out, is_err = f"Validation Error: {verr}", True
            except Exception as err:
                out, is_err = f"Error: {err}", True
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": str(out)}], "isError": is_err},
            }

        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


TOOLS: List[Dict[str, Any]] = [
    # --- Blog Discovery ---
    {
        "name": "list_blogs",
        "description": "Discover all Google Blogger blogs accessible by the authenticated user, returning numeric blog_id, name, URL, post/page counts, and configured aliases.",
        "annotations": {"title": "List Blogger Blogs", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_blog_info",
        "description": "Fetch metadata for a Blogger blog (blog_id, name, description, URL, post/page counts, locale) by configured BLOGGER_BLOG_ID, explicit blog_id/alias, or blog_url.",
        "annotations": {"title": "Get Blog Info", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blogger Blog ID or configured alias."},
                "blog_url": {"type": "string", "description": "Optional public blog URL (e.g. 'https://example.blogspot.com') to look up by URL."},
            },
            "additionalProperties": False,
        },
    },
    # --- Post Management ---
    {
        "name": "list_posts",
        "description": "List Blogger posts with status filtering (live, draft, scheduled, all), label filtering, pagination (page_token), and token-efficient summaries.",
        "annotations": {"title": "List Posts", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "status": {"type": "string", "enum": ["all", "live", "draft", "scheduled"], "default": "all", "description": "Filter posts by publishing status."},
                "labels": {"type": "string", "description": "Optional comma-separated label filter (e.g. 'AutoCAD,Tutorial')."},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10, "description": "Maximum posts per page (1-50)."},
                "page_token": {"type": "string", "description": "Pagination token returned as next_page_token from a previous call."},
                "order_by": {"type": "string", "enum": ["published", "updated"], "default": "published", "description": "Sort field."},
                "include_body": {"type": "boolean", "default": False, "description": "Include full HTML body (false returns a compact excerpt to save tokens)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "search_posts",
        "description": "Search Blogger posts matching a full-text query string.",
        "annotations": {"title": "Search Posts", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "query": {"type": "string", "minLength": 1, "description": "Search query string."},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10, "description": "Maximum posts to return (1-50)."},
                "order_by": {"type": "string", "enum": ["published", "updated"], "default": "published", "description": "Sort order."},
                "include_body": {"type": "boolean", "default": False, "description": "Include full HTML content in results."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_post",
        "description": "Retrieve a single Blogger post by numeric post_id or URL path (e.g. '/2026/12/my-post.html'), including drafts and scheduled posts.",
        "annotations": {"title": "Get Post", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "post_id": {"type": "string", "description": "Numeric Blogger Post ID."},
                "path": {"type": "string", "description": "Post URL path (alternative to post_id, e.g. '/2026/12/my-post.html')."},
                "include_body": {"type": "boolean", "default": True, "description": "Include full HTML content."},
                "verbose": {"type": "boolean", "default": False, "description": "Include author, comment count, and custom metadata."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "create_post",
        "description": "Create a new Blogger post safely (defaults to is_draft=true). Supports contentFormat='html'|'markdown' (auto-converts Markdown tables, code blocks, TOC heading IDs & sanitizes HTML) and dry_run=true.",
        "annotations": {"title": "Create Post", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "title": {"type": "string", "minLength": 1, "description": "Post title."},
                "html_content": {"type": "string", "minLength": 1, "description": "Post body (raw HTML or Markdown when contentFormat='markdown')."},
                "content_format": {"type": "string", "enum": ["html", "markdown"], "default": "html", "description": "Body format: 'html' (default) or 'markdown'."},
                "contentFormat": {"type": "string", "enum": ["html", "markdown"], "description": "CamelCase alias for content_format ('html' or 'markdown')."},
                "labels": {"type": "array", "items": {"type": "string"}, "description": "Optional array of post labels/tags."},
                "is_draft": {"type": "boolean", "default": True, "description": "Save safely as DRAFT (default: true). Set false only to publish live immediately."},
                "publish_date_iso": {"type": "string", "format": "date-time", "description": "Optional RFC 3339 / ISO-8601 timestamp to schedule the post."},
                "custom_meta_data": {"type": "string", "maxLength": 150, "description": "Optional SEO Search Description (up to 150 chars)."},
                "reader_comments": {"type": "string", "enum": ["ALLOW", "DONT_ALLOW_SHOW_EXISTING", "DONT_ALLOW_HIDE_EXISTING"], "description": "Optional comment policy."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview the rendered HTML & API payload without creating a post."},
            },
            "required": ["title", "html_content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "update_post",
        "description": "Safely patch an existing Blogger post via partial PATCH so omitted fields are never wiped. Supports contentFormat='html'|'markdown' and dry_run=true.",
        "annotations": {"title": "Update Post (Partial Patch)", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "post_id": {"type": "string", "minLength": 1, "description": "Numeric Blogger Post ID to update."},
                "title": {"type": "string", "minLength": 1, "description": "Updated post title (omit to keep current title)."},
                "html_content": {"type": "string", "minLength": 1, "description": "Updated body (HTML or Markdown when contentFormat='markdown')."},
                "content_format": {"type": "string", "enum": ["html", "markdown"], "default": "html", "description": "Body format: 'html' (default) or 'markdown'."},
                "contentFormat": {"type": "string", "enum": ["html", "markdown"], "description": "CamelCase alias for content_format."},
                "labels": {"type": "array", "items": {"type": "string"}, "description": "Updated label list (omit to keep current labels)."},
                "published": {"type": "string", "format": "date-time", "description": "Updated RFC 3339 / ISO-8601 timestamp."},
                "custom_meta_data": {"type": "string", "maxLength": 150, "description": "Updated SEO Search Description."},
                "reader_comments": {"type": "string", "enum": ["ALLOW", "DONT_ALLOW_SHOW_EXISTING", "DONT_ALLOW_HIDE_EXISTING"], "description": "Updated comment policy."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview which fields would be patched without modifying Blogger."},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "publish_post",
        "description": "Publish a draft post immediately, or schedule it for a future RFC 3339 / ISO-8601 publish_date_iso. Supports dry_run=true.",
        "annotations": {"title": "Publish or Schedule Post", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "post_id": {"type": "string", "minLength": 1, "description": "Numeric Blogger Post ID."},
                "publish_date_iso": {"type": "string", "format": "date-time", "description": "Optional future RFC 3339 / ISO-8601 timestamp to schedule."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview publish action without calling the API."},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "revert_post_to_draft",
        "description": "Unpublish a LIVE or SCHEDULED post back to safe DRAFT status without deleting its content. Supports dry_run=true.",
        "annotations": {"title": "Revert Post to Draft", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "post_id": {"type": "string", "minLength": 1, "description": "Numeric Blogger Post ID."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview revert action without calling the API."},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "delete_post",
        "description": "Delete a Blogger post (or move to trash with use_trash=true). Requires explicit confirm=true unless dry_run=true.",
        "annotations": {"title": "Delete Post", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "post_id": {"type": "string", "minLength": 1, "description": "Numeric Blogger Post ID to delete."},
                "use_trash": {"type": "boolean", "default": False, "description": "Move post to Blogger trash instead of permanent deletion."},
                "confirm": {"type": "boolean", "default": False, "description": "Must be set to true to execute deletion."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview delete request without deleting anything."},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    # --- Content Engineering Superpowers ---
    {
        "name": "preview_formatted_html",
        "description": "Convert Markdown (or sanitize raw HTML) into Blogger-safe HTML with responsive scroll tables, escaped code blocks, TOC heading IDs, and an instant SEO lint score without calling Blogger.",
        "annotations": {"title": "Preview Formatted Blogger HTML", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "minLength": 1, "description": "Markdown or HTML source text to convert and sanitize."},
                "content_format": {"type": "string", "enum": ["markdown", "html"], "default": "markdown", "description": "Input format ('markdown' or 'html')."},
                "contentFormat": {"type": "string", "enum": ["markdown", "html"], "description": "CamelCase alias for content_format."},
                "sanitize": {"type": "boolean", "default": True, "description": "Strip unsafe <script>/handlers/broken tags (default: true)."},
                "include_seo_audit": {"type": "boolean", "default": True, "description": "Include SEO & formatting audit report."},
            },
            "required": ["content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "audit_post_html",
        "description": "Pre-publish SEO & Blogger formatting linter. Inspects raw HTML (or an existing post_id) for heading hierarchy (H1/skipped levels), missing img alt text, http:// or empty links, reading time/word count, meta summary length, and unscoped inline <style> theme conflicts.",
        "annotations": {"title": "Audit Post HTML & SEO", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias (used with post_id)."},
                "post_id": {"type": "string", "description": "Optional numeric Blogger Post ID to fetch and audit."},
                "html_content": {"type": "string", "description": "Optional raw HTML (or Markdown) body to audit directly."},
                "content_format": {"type": "string", "enum": ["html", "markdown"], "default": "html", "description": "Format of html_content."},
                "title": {"type": "string", "description": "Optional post title context."},
                "custom_meta_data": {"type": "string", "description": "Optional Search Description to validate against Blogger's 150-char limit."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "upload_image_asset",
        "description": "Optional pluggable image upload bridge (since Blogger API v3 lacks native media upload). Supports Provider A: GitHub + jsDelivr CDN (IMAGE_GITHUB_REPO / IMAGE_GITHUB_TOKEN) and Provider B: ImgBB (IMGBB_API_KEY), with automatic EXIF/C2PA metadata stripping.",
        "annotations": {"title": "Upload Image Asset (GitHub CDN / ImgBB)", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "Local file path to PNG, JPEG, WebP, GIF, or SVG."},
                "image_base64": {"type": "string", "description": "Alternative base64-encoded image bytes."},
                "filename": {"type": "string", "description": "Optional target filename (e.g. 'architecture-diagram.png')."},
                "provider": {"type": "string", "enum": ["auto", "github", "imgbb"], "default": "auto", "description": "Upload backend ('auto', 'github', or 'imgbb')."},
                "alt_text": {"type": "string", "description": "Optional alt text for the returned ready-to-paste <img> HTML snippet."},
                "delete_local": {"type": "boolean", "default": False, "description": "Delete local source file after upload (default: false; requires confirm_delete=true)."},
                "delete_after_upload": {"type": "boolean", "default": False, "description": "Alias for delete_local (default: false; requires confirm_delete=true)."},
                "confirm_delete": {"type": "boolean", "default": False, "description": "Explicit confirmation required before deleting the local source file."},
            },
            "additionalProperties": False,
        },
    },
    # --- Power-User Backup & Safe Bulk Operations ---
    {
        "name": "export_post_to_markdown",
        "description": "Export a Blogger post with YAML frontmatter (title, post_id, blog_id, status, date, url, labels) and clean Markdown body. Writes to output_dir if provided, or returns Markdown text.",
        "annotations": {"title": "Export Post to Markdown", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "post_id": {"type": "string", "minLength": 1, "description": "Numeric Blogger Post ID to export."},
                "output_dir": {"type": "string", "description": "Optional local directory to write <date>-<slug>-<id>.md safely."},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "backup_blog",
        "description": "Paginate safely through Blogger posts and export a structured local backup (individual Markdown or JSON files plus backup-index.json) with path-traversal protection.",
        "annotations": {"title": "Backup Blog Locally", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "output_dir": {"type": "string", "minLength": 1, "description": "Target local backup directory."},
                "status": {"type": "string", "enum": ["all", "live", "draft", "scheduled"], "default": "all", "description": "Post statuses to include."},
                "format": {"type": "string", "enum": ["markdown", "json"], "default": "markdown", "description": "Export file format."},
                "max_posts": {"type": "integer", "minimum": 1, "maximum": 500, "default": 200, "description": "Maximum posts to export (1-500)."},
            },
            "required": ["output_dir"],
            "additionalProperties": False,
        },
    },
    {
        "name": "bulk_manage_labels",
        "description": "Batch-add or remove labels across matching posts. Defaults strictly to dry_run=true so label changes are previewed before patching.",
        "annotations": {"title": "Bulk Manage Labels", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "filter_label": {"type": "string", "description": "Optional existing label filter."},
                "status": {"type": "string", "enum": ["all", "live", "draft", "scheduled"], "default": "all", "description": "Filter by post status."},
                "add_labels": {"type": "array", "items": {"type": "string"}, "description": "Labels to add to matching posts."},
                "remove_labels": {"type": "array", "items": {"type": "string"}, "description": "Labels to remove from matching posts."},
                "max_posts": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20, "description": "Capped limit of posts per call (1-50)."},
                "dry_run": {"type": "boolean", "default": True, "description": "Preview label diffs without modifying Blogger (default: true)."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "bulk_find_replace",
        "description": "Safely preview or apply find-and-replace diffs (literal or regex) across Blogger post bodies (e.g. migrating old URLs or fixing typos). Defaults strictly to dry_run=true.",
        "annotations": {"title": "Bulk Find & Replace", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "find": {"type": "string", "minLength": 1, "description": "Literal string or regular expression to find."},
                "replace": {"type": "string", "description": "Replacement text."},
                "is_regex": {"type": "boolean", "default": False, "description": "Treat 'find' as a regular expression (default: false)."},
                "status": {"type": "string", "enum": ["all", "live", "draft", "scheduled"], "default": "all", "description": "Filter by post status."},
                "filter_label": {"type": "string", "description": "Optional label filter."},
                "max_posts": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20, "description": "Capped limit of posts scanned per call (1-50)."},
                "dry_run": {"type": "boolean", "default": True, "description": "Preview exact snippet diffs before patching (default: true)."},
            },
            "required": ["find", "replace"],
            "additionalProperties": False,
        },
    },
    # --- Page Management ---
    {
        "name": "list_pages",
        "description": "List static Blogger pages (e.g. About, Contact, Privacy Policy) with status filter and pagination.",
        "annotations": {"title": "List Pages", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "status": {"type": "string", "enum": ["all", "live", "draft"], "default": "all", "description": "Filter pages by status."},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20, "description": "Maximum pages to return."},
                "page_token": {"type": "string", "description": "Pagination token."},
                "include_body": {"type": "boolean", "default": False, "description": "Include full HTML content."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_page",
        "description": "Retrieve a single Blogger static page by numeric page_id.",
        "annotations": {"title": "Get Page", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "page_id": {"type": "string", "minLength": 1, "description": "Numeric Blogger Page ID."},
                "include_body": {"type": "boolean", "default": True, "description": "Include full HTML content."},
            },
            "required": ["page_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "create_page",
        "description": "Create a new Blogger static page. Defaults to is_draft=true for safety. Supports dry_run=true.",
        "annotations": {"title": "Create Page", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "title": {"type": "string", "minLength": 1, "description": "Static page title."},
                "html_content": {"type": "string", "minLength": 1, "description": "Full HTML body of the page."},
                "is_draft": {"type": "boolean", "default": True, "description": "Save safely as DRAFT (default: true)."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview page creation without calling the API."},
            },
            "required": ["title", "html_content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "update_page",
        "description": "Safely patch an existing Blogger static page via partial PATCH so omitted fields are preserved. Supports dry_run=true.",
        "annotations": {"title": "Update Page", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "page_id": {"type": "string", "minLength": 1, "description": "Numeric Blogger Page ID."},
                "title": {"type": "string", "minLength": 1, "description": "Updated page title (omit to keep current)."},
                "html_content": {"type": "string", "minLength": 1, "description": "Updated HTML body (omit to keep current)."},
                "publish": {"type": "boolean", "description": "Set true to publish a draft page."},
                "revert": {"type": "boolean", "description": "Set true to revert a live page to draft."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview PATCH fields without modifying Blogger."},
            },
            "required": ["page_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "delete_page",
        "description": "Delete a Blogger static page. Requires explicit confirm=true unless dry_run=true.",
        "annotations": {"title": "Delete Page", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "page_id": {"type": "string", "minLength": 1, "description": "Numeric Blogger Page ID to delete."},
                "use_trash": {"type": "boolean", "default": False, "description": "Move page to Blogger trash instead of permanent deletion."},
                "confirm": {"type": "boolean", "default": False, "description": "Must be set to true to execute deletion."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview delete request without deleting anything."},
            },
            "required": ["page_id"],
            "additionalProperties": False,
        },
    },
    # --- Content Utilities ---
    {
        "name": "list_labels",
        "description": "Aggregate all labels/categories across Blogger posts with post frequency counts to maintain consistent SEO taxonomy.",
        "annotations": {"title": "List Aggregated Labels", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "status": {"type": "string", "enum": ["all", "live", "draft", "scheduled"], "default": "all", "description": "Post statuses to scan."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_comments",
        "description": "Read-only moderation view listing comments for a specific post_id or across the entire blog.",
        "annotations": {"title": "List Comments", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "post_id": {"type": "string", "description": "Optional numeric Post ID (omit to list blog-wide comments)."},
                "status": {"type": "string", "enum": ["live", "pending", "spam", "emptied"], "default": "live", "description": "Comment moderation status."},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20, "description": "Maximum comments to return."},
                "page_token": {"type": "string", "description": "Pagination token."},
            },
            "additionalProperties": False,
        },
    },
    # --- Legacy Backward-Compatible Aliases ---
    {
        "name": "create_blogger_post",
        "description": "Create a new Google Blogger draft post (or immediately schedule it with publish_date_iso) and return Post ID and Edit URL.",
        "annotations": {"title": "Create Blogger Post (Draft/Schedule)", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "title": {"type": "string", "minLength": 1, "description": "Post title."},
                "html_content": {"type": "string", "minLength": 1, "description": "Complete HTML body of the post."},
                "labels": {"type": "array", "items": {"type": "string"}, "description": "Optional list of Blogger labels/tags."},
                "publish_date_iso": {"type": "string", "format": "date-time", "description": "Optional RFC 3339 ISO-8601 timestamp to schedule immediately."},
                "dry_run": {"type": "boolean", "default": False, "description": "Preview creation without calling the API."},
            },
            "required": ["title", "html_content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "schedule_blogger_post",
        "description": "Schedule an existing Blogger draft post for a specific future ISO-8601 timestamp.",
        "annotations": {"title": "Schedule Blogger Draft", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "post_id": {"type": "string", "minLength": 1, "description": "Blogger numeric Post ID."},
                "publish_date_iso": {"type": "string", "format": "date-time", "description": "RFC 3339 ISO-8601 schedule timestamp."},
            },
            "required": ["post_id", "publish_date_iso"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_recent_posts",
        "description": "List recent LIVE, DRAFT, and SCHEDULED Blogger posts as a concise bulleted summary.",
        "annotations": {"title": "List Recent Posts", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "max_results": {"type": "integer", "minimum": 1, "maximum": 50, "default": 5, "description": "Maximum number of posts to return."},
            },
            "additionalProperties": False,
        },
    },
    # --- CDN Media, Persistent Memory & Social Audit ---
    {
        "name": "upload_image",
        "description": "Validate magic bytes (PNG/JPEG/WebP/GIF) or strict SVG XML, strip metadata, upload to GitHub/jsDelivr CDN, and preserve the local file by default (deletion requires delete_local=true and confirm_delete=true).",
        "annotations": {"title": "Upload Cleaned Image to CDN", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "minLength": 1, "description": "Absolute or relative path to the local image file (symlinks rejected, max 10 MB)."},
                "delete_local": {"type": "boolean", "default": False, "description": "Delete the local source image after upload (default: false; requires confirm_delete=true)."},
                "delete_after_upload": {"type": "boolean", "default": False, "description": "Backward-compatible alias for delete_local (default: false; requires confirm_delete=true)."},
                "confirm_delete": {"type": "boolean", "default": False, "description": "Explicit confirmation required before deleting the local source image."},
            },
            "required": ["image_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "upload_svg_diagram",
        "description": "Clean comments and <metadata> from raw SVG markup, upload it to GitHub, and return a fast jsDelivr CDN URL.",
        "annotations": {"title": "Upload SVG Diagram to CDN", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "svg_code": {"type": "string", "minLength": 10, "description": "Raw <svg>...</svg> markup."},
                "filename": {"type": "string", "minLength": 1, "description": "Target SVG filename (e.g. diagram.svg)."},
            },
            "required": ["svg_code", "filename"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_blog_memory",
        "description": "Read the persistent blog memory Markdown file (BLOGGER_MEMORY.md).",
        "annotations": {"title": "Read Blog Memory", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "append_blog_memory",
        "description": "Append a timestamped update entry to BLOGGER_MEMORY.md.",
        "annotations": {"title": "Append Blog Memory", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {"entry": {"type": "string", "minLength": 1, "description": "Markdown text entry to append."}},
            "required": ["entry"],
            "additionalProperties": False,
        },
    },
    {
        "name": "update_blog_memory",
        "description": "Replace BLOGGER_MEMORY.md with new content (automatically saves a .bak backup of the previous file).",
        "annotations": {"title": "Replace Blog Memory", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {"content": {"type": "string", "minLength": 1, "description": "Full Markdown content to write."}},
            "required": ["content"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_unshared_fb_posts",
        "description": "Fetch LIVE and/or SCHEDULED Blogger posts not yet recorded in fb_shared.json, sorted chronologically with featured image URL and excerpt.",
        "annotations": {"title": "Get Unshared Social Posts", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50, "description": "Maximum unshared posts to return (1-100)."},
                "status_filter": {"type": "string", "enum": ["ALL", "LIVE", "SCHEDULED"], "default": "ALL", "description": "Filter by post status."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "audit_fb_blogger_urls",
        "description": "Audit social post URLs against active Blogger posts and live HTTP 404/410 checks to distinguish active posts (KEEP_ACTIVE_BLOGGER), dead posts (DELETE_DEAD_BLOGGER_POST), and non-blog URLs (KEEP_NON_BLOGGER).",
        "annotations": {"title": "Audit Social Blogger URLs", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "blog_id": {"type": "string", "description": "Optional numeric Blog ID or configured alias."},
                "urls": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}, "description": "List of URLs to audit."},
            },
            "required": ["urls"],
            "additionalProperties": False,
        },
    },
    {
        "name": "download_image_for_fb",
        "description": "Download a raster featured image (JPG/PNG/WebP), strip its metadata, and save it to the local fb_tmp directory for native social photo posting.",
        "annotations": {"title": "Download Cleaned Image for Social", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_url": {"type": "string", "minLength": 8, "description": "Public http/https URL of the raster image."},
                "filename": {"type": "string", "description": "Optional local filename override."},
            },
            "required": ["image_url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "mark_fb_shared",
        "description": "Record a shared/scheduled Blogger Post ID in fb_shared.json to prevent duplicate sharing and optionally delete its temporary local image.",
        "annotations": {"title": "Mark Post Shared on Social", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string", "minLength": 1, "description": "Blogger numeric Post ID."},
                "title": {"type": "string", "description": "Post title."},
                "blog_url": {"type": "string", "description": "Canonical Blogger post URL."},
                "fb_scheduled_time": {"type": "string", "description": "Scheduled or published social timestamp."},
                "cleanup_image_path": {"type": "string", "description": "Optional temporary local image path to delete."},
            },
            "required": ["post_id"],
            "additionalProperties": False,
        },
    },
]


def _send_stdio(obj: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve_stdio() -> None:
    srv = BloggerMCPServer()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as err:
            log_stderr(f"Ignored malformed JSON-RPC input line: {err}")
            continue
        resp = srv.handle_jsonrpc(req)
        if resp is not None:
            _send_stdio(resp)


def serve_http(host: str, port: int, api_key: str = "", cors_origins: Optional[Tuple[str, ...]] = None) -> None:
    """
    Serve MCP over Streamable HTTP (POST /mcp) and Legacy SSE (GET /sse + POST /messages):
    - Fails closed at startup if MCP_HTTP_AUTH_TOKEN / --api-key is empty.
    - Authenticates EVERY route (GET, POST, DELETE) using constant-time comparison (hmac.compare_digest).
    - Denies cross-origin CORS by default (never emits wildcard '*'); only allows exact origins in MCP_CORS_ORIGINS.
    """
    srv = BloggerMCPServer()
    required_key = (
        api_key.strip()
        or str(srv.cfg.get("mcp_http_auth_token", "")).strip()
        or str(srv.cfg.get("mcp_api_key", "")).strip()
    )
    if not required_key:
        log_stderr(
            "FATAL: Refusing to start HTTP/SSE transport without authentication token. "
            "Set MCP_HTTP_AUTH_TOKEN (or pass --api-key <token>) and retry."
        )
        sys.exit(1)

    allowed_origins: Tuple[str, ...] = (
        cors_origins
        if cors_origins is not None
        else tuple(srv.cfg.get("mcp_cors_origins") or ())
    )
    sse_sessions: Dict[str, "queue.Queue[Optional[Dict[str, Any]]]"] = {}
    sse_lock = threading.Lock()

    class MCPHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            log_stderr(f"{self.address_string()} - {fmt % args}")

        def _matched_cors_origin(self) -> Optional[str]:
            if not allowed_origins:
                return None
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            if origin and origin in allowed_origins:
                return origin
            return None

        def _send_cors(self) -> None:
            matched = self._matched_cors_origin()
            if matched:
                self.send_header("Access-Control-Allow-Origin", matched)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-API-Key, Mcp-Session-Id")
                self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

        def _check_auth(self) -> bool:
            auth = (self.headers.get("Authorization") or "").strip()
            xkey = (self.headers.get("X-API-Key") or "").strip()
            bearer_token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if (bearer_token and constant_time_equals(bearer_token, required_key)) or (
                xkey and constant_time_equals(xkey, required_key)
            ):
                return True
            self._write_json(401, {"error": "Unauthorized. Provide Authorization: Bearer <MCP_HTTP_AUTH_TOKEN>."})
            return False

        def _write_json(self, code: int, obj: Any, extra_headers: Optional[Dict[str, str]] = None) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            origin = (self.headers.get("Origin") or "").strip()
            if origin and not self._matched_cors_origin():
                self._write_json(403, {"error": "CORS origin not permitted."})
                return
            self.send_response(204)
            self._send_cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_DELETE(self):
            if not self._check_auth():
                return
            sid = (self.headers.get("Mcp-Session-Id") or "").strip()
            if sid:
                with sse_lock:
                    q = sse_sessions.pop(sid, None)
                if q is not None:
                    q.put(None)
            self.send_response(204)
            self._send_cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path in ("/", "/health"):
                self._write_json(200, {
                    "status": "ok",
                    "server": "msa-blogger-mcp",
                    "version": __version__,
                    "endpoints": {
                        "streamable_http": "/mcp",
                        "sse": "/sse",
                        "sse_messages": "/messages",
                        "health": "/health",
                    },
                    "tools": len(TOOLS),
                    "prompts": len(PROMPTS),
                    "resource_templates": len(RESOURCE_TEMPLATES),
                })
                return

            if parsed.path == "/sse":
                session_id = uuid.uuid4().hex
                q: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()
                with sse_lock:
                    sse_sessions[session_id] = q

                self.send_response(200)
                self._send_cors()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                try:
                    endpoint_msg = f"event: endpoint\ndata: /messages?sessionId={session_id}\n\n".encode("utf-8")
                    self.wfile.write(endpoint_msg)
                    self.wfile.flush()
                    while True:
                        try:
                            item = q.get(timeout=20)
                            if item is None:
                                break
                            payload = f"event: message\ndata: {json.dumps(item, ensure_ascii=False)}\n\n".encode("utf-8")
                            self.wfile.write(payload)
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    with sse_lock:
                        sse_sessions.pop(session_id, None)
                return

            self._write_json(404, {"error": f"Not found: {parsed.path}"})

        def do_POST(self):
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception as err:
                self._write_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {err}"}})
                return

            if parsed.path == "/messages":
                qs = urllib.parse.parse_qs(parsed.query)
                sid = (qs.get("sessionId") or [""])[0]
                with sse_lock:
                    q = sse_sessions.get(sid)
                if q is None:
                    self._write_json(404, {"error": "Unknown or expired SSE sessionId."})
                    return
                resp = srv.handle_jsonrpc(body) if isinstance(body, dict) else None
                if resp is not None:
                    q.put(resp)
                self.send_response(202)
                self._send_cors()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if parsed.path in ("/", "/mcp"):
                session_id = self.headers.get("Mcp-Session-Id") or uuid.uuid4().hex
                if isinstance(body, list):
                    responses = []
                    for item in body:
                        if isinstance(item, dict):
                            r = srv.handle_jsonrpc(item)
                            if r is not None:
                                responses.append(r)
                    if not responses:
                        self.send_response(202)
                        self._send_cors()
                        self.send_header("Mcp-Session-Id", session_id)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    else:
                        self._write_json(200, responses, {"Mcp-Session-Id": session_id})
                    return

                if isinstance(body, dict):
                    resp = srv.handle_jsonrpc(body)
                    if resp is None:
                        self.send_response(202)
                        self._send_cors()
                        self.send_header("Mcp-Session-Id", session_id)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    else:
                        self._write_json(200, resp, {"Mcp-Session-Id": session_id})
                    return

            self._write_json(404, {"error": f"Unsupported endpoint: {parsed.path}"})

    httpd = ThreadingHTTPServer((host, port), MCPHTTPHandler)
    log_stderr(
        f"v{__version__} listening on http://{host}:{port} "
        f"(Streamable HTTP: /mcp | Legacy SSE: /sse | Health: /health)"
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def main(argv: Optional[List[str]] = None) -> None:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    if raw_argv and raw_argv[0] == "auth":
        auth_cli_main(raw_argv[1:], prog="msa-blogger-mcp auth")
        return

    if "--setup" in raw_argv:
        cleaned = [a for a in raw_argv if a != "--setup"]
        auth_cli_main(cleaned, prog="msa-blogger-mcp --setup")
        return

    parser = argparse.ArgumentParser(
        prog="msa-blogger-mcp",
        description=(
            "Production-grade Model Context Protocol (MCP) server for Google Blogger API v3.\n"
            "Run `msa-blogger-mcp auth` (or `--setup`) for 2-minute interactive Google OAuth2 setup."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--setup",
        action="store_true",
        help="Run guided 2-minute Google OAuth2 setup and save 0600 credentials in ~/.config/msa-blogger-mcp/.",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "http", "sse"],
        default=os.getenv("MCP_TRANSPORT", "stdio"),
        help="Transport protocol: stdio (default), http (Streamable HTTP + SSE), or sse.",
    )
    parser.add_argument(
        "--host",
        default=os.getenv("HOST", "127.0.0.1"),
        help="Bind host for http/sse transport (default: 127.0.0.1 for localhost safety).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("PORT", "8765")),
        help="Bind port for http/sse transport (default: 8765).",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Optional Bearer token for http/sse transport (or set MCP_HTTP_AUTH_TOKEN / MCP_API_KEY).",
    )
    args = parser.parse_args(raw_argv)

    if args.transport in ("http", "sse"):
        serve_http(args.host, args.port, api_key=args.api_key)
    else:
        serve_stdio()


if __name__ == "__main__":
    main()
