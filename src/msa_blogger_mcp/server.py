#!/usr/bin/env python3
"""Zero-dependency Model Context Protocol (MCP) stdio server for Google Blogger automation."""

import argparse
import base64
import html
import json
import os
import re
import shutil
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from . import __version__
from .config import load_settings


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
    """Remove XML comments and <metadata> blocks from SVG markup and ensure xmlns exists."""
    svg_text = svg_text.strip()
    svg_text = re.sub(r"<!--.*?-->", "", svg_text, flags=re.DOTALL)
    svg_text = re.sub(r"<metadata\b[^>]*>.*?</metadata>", "", svg_text, flags=re.DOTALL | re.IGNORECASE)
    if 'xmlns="http://www.w3.org/2000/svg"' not in svg_text and "xmlns='http://www.w3.org/2000/svg'" not in svg_text:
        svg_text = re.sub(r"<svg\b", '<svg xmlns="http://www.w3.org/2000/svg"', svg_text, count=1, flags=re.IGNORECASE)
    return svg_text.strip()


def extract_post_media_and_summary(html_content: str) -> Tuple[str, bool, str]:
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
    return featured_img, is_svg, clean[:600]


def normalize_blog_url(raw_url: str) -> Tuple[str, str, str]:
    u = raw_url.strip()
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    parsed = urllib.parse.urlparse(u)
    host = (parsed.hostname or "").lower()
    path = urllib.parse.unquote(parsed.path or "/").rstrip("/") or "/"
    clean_url = f"https://{host}{path}"
    return clean_url, host, path


def http_request(method: str, url: str, headers=None, data=None, timeout: int = 30) -> Tuple[int, str]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", errors="ignore")


class BloggerMCPServer:
    def __init__(self) -> None:
        self.cfg = load_settings()

    def _reload_cfg(self) -> Dict[str, Any]:
        self.cfg = load_settings()
        return self.cfg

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

    def _upload_bytes_to_github(self, raw_bytes: bytes, safe_name: str, commit_msg: str) -> Tuple[str, bool]:
        gh_token = self.cfg["github_token"]
        gh_repo = self.cfg["github_repo"]
        gh_branch = self.cfg["github_branch"]
        if not gh_token or not gh_repo:
            return "Error: GITHUB_TOKEN and GITHUB_REPO environment variables must be configured.", True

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

        status, text = http_request("PUT", api_url, headers=headers, data=payload)
        if status in (200, 201):
            cdn_url = f"https://cdn.jsdelivr.net/gh/{gh_repo}@{gh_branch}/{remote_path}"
            return cdn_url, False
        return f"GitHub upload failed ({status}): {text}", True

    def _get_access_token(self) -> str:
        token_file: Path = self.cfg["token_file"]
        if not token_file.is_file():
            raise RuntimeError(
                f"OAuth token file not found at {token_file}. Run `msa-blogger-mcp-auth` first to authorize."
            )
        with token_file.open("r", encoding="utf-8") as fh:
            tok = json.load(fh)

        if time.time() >= tok.get("expires_at", 0):
            body = urllib.parse.urlencode({
                "client_id": tok["client_id"],
                "client_secret": tok["client_secret"],
                "refresh_token": tok["refresh_token"],
                "grant_type": "refresh_token",
            }).encode("utf-8")
            status, text = http_request("POST", tok["token_uri"], data=body)
            if status != 200:
                raise RuntimeError(f"OAuth token refresh failed ({status}): {text}")
            new_tok = json.loads(text)
            tok["access_token"] = new_tok["access_token"]
            tok["expires_at"] = time.time() + int(new_tok.get("expires_in", 3600)) - 60
            with token_file.open("w", encoding="utf-8") as fh:
                json.dump(tok, fh, indent=2)
        return tok["access_token"]

    def _fetch_all_blogger_posts(
        self, status_query: str = "status=LIVE&status=SCHEDULED", fetch_bodies: bool = False, max_pages: int = 15
    ) -> List[Dict[str, Any]]:
        blog_id = self.cfg["blog_id"]
        token = self._get_access_token()
        items: List[Dict[str, Any]] = []
        page_token = None
        pages = 0
        fb_str = "true" if fetch_bodies else "false"
        while pages < max_pages:
            pages += 1
            url = (
                f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts"
                f"?maxResults=50&fetchBodies={fb_str}&{status_query}"
            )
            if page_token:
                url += f"&pageToken={urllib.parse.quote(page_token, safe='')}"
            status, text = http_request("GET", url, headers={"Authorization": f"Bearer {token}"})
            if status != 200:
                raise RuntimeError(f"Blogger fetch error ({status}): {text}")
            payload = json.loads(text)
            items.extend(payload.get("items", []))
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return items

    def tool_upload_image(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        image_path = str(args.get("image_path", "")).strip()
        delete_after = bool(args.get("delete_after_upload", True))
        src_path = Path(image_path).expanduser()
        if not image_path or not src_path.is_file():
            return f"Error: Image file not found: {image_path}", True

        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "-", src_path.name)
        raw_bytes = src_path.read_bytes()

        if safe_name.lower().endswith(".svg"):
            clean_bytes = clean_svg_code(raw_bytes.decode("utf-8", errors="ignore")).encode("utf-8")
        else:
            clean_bytes = strip_image_metadata(raw_bytes)

        cdn_url, is_err = self._upload_bytes_to_github(clean_bytes, safe_name, f"Upload cleaned image: {safe_name}")
        if is_err:
            return cdn_url, True

        deleted_note = ""
        if delete_after:
            try:
                src_path.unlink()
                deleted_note = "\n[Local image auto-deleted after upload]"
            except OSError as err:
                deleted_note = f"\n[Warning: uploaded successfully, could not delete local file: {err}]"

        return f"{cdn_url}{deleted_note}", False

    def tool_upload_svg_diagram(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        svg_code = str(args.get("svg_code", ""))
        filename = str(args.get("filename", "diagram.svg"))

        if "<svg" not in svg_code.lower():
            return "Error: Valid <svg>...</svg> markup is required.", True

        cleaned_svg = clean_svg_code(svg_code)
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
        entry = str(args.get("entry", "")).strip()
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
        content = str(args.get("content", "")).strip()
        if not content:
            return "Error: Memory 'content' cannot be empty.", True

        mem_file: Path = self.cfg["memory_file"]
        mem_bak: Path = self.cfg["memory_backup"]
        mem_file.parent.mkdir(parents=True, exist_ok=True)
        if mem_file.is_file():
            shutil.copy2(mem_file, mem_bak)

        mem_file.write_text(content + "\n", encoding="utf-8")
        return f"Updated {mem_file} (previous version backed up to {mem_bak.name}).", False

    def tool_create_blogger_post(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id = self.cfg["blog_id"]
        if not blog_id:
            return "Error: BLOGGER_BLOG_ID environment variable is not set.", True

        title = str(args.get("title", ""))
        html_content = str(args.get("html_content", ""))
        labels = args.get("labels")
        publish_date_iso = args.get("publish_date_iso")

        token = self._get_access_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        body: Dict[str, Any] = {"kind": "blogger#post", "title": title, "content": html_content}
        if labels:
            body["labels"] = labels

        url = f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts?isDraft=true"
        status, text = http_request("POST", url, headers=headers, data=json.dumps(body).encode("utf-8"))
        if status not in (200, 201):
            return f"Blogger draft creation error ({status}): {text}", True

        post = json.loads(text)
        post_id = post["id"]
        edit_url = f"https://www.blogger.com/blog/post/edit/{blog_id}/{post_id}"

        if publish_date_iso:
            pub_q = urllib.parse.quote(str(publish_date_iso), safe="")
            pub_url = f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts/{post_id}/publish?publishDate={pub_q}"
            p_status, p_text = http_request("POST", pub_url, headers={"Authorization": f"Bearer {token}"}, data=b"")
            if p_status not in (200, 201):
                return (
                    f"Draft created (ID: {post_id}, Edit URL: {edit_url}), "
                    f"but scheduling failed ({p_status}): {p_text}"
                ), True
            scheduled = json.loads(p_text)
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
        blog_id = self.cfg["blog_id"]
        if not blog_id:
            return "Error: BLOGGER_BLOG_ID environment variable is not set.", True

        post_id = str(args.get("post_id", "")).strip()
        publish_date_iso = str(args.get("publish_date_iso", "")).strip()
        if not post_id or not publish_date_iso:
            return "Error: Both 'post_id' and 'publish_date_iso' are required.", True

        token = self._get_access_token()
        pub_q = urllib.parse.quote(publish_date_iso, safe="")
        pub_url = f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts/{post_id}/publish?publishDate={pub_q}"
        status, text = http_request("POST", pub_url, headers={"Authorization": f"Bearer {token}"}, data=b"")
        if status not in (200, 201):
            return f"Schedule error ({status}): {text}", True

        scheduled = json.loads(text)
        return (
            "Draft scheduled successfully!\n"
            f"Post ID: {post_id}\n"
            f"Scheduled Time: {publish_date_iso}\n"
            f"URL: {scheduled.get('url', 'N/A')}"
        ), False

    def tool_list_recent_posts(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        blog_id = self.cfg["blog_id"]
        if not blog_id:
            return "Error: BLOGGER_BLOG_ID environment variable is not set.", True

        max_results = int(args.get("max_results", 5))
        token = self._get_access_token()
        url = (
            f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts"
            f"?maxResults={max_results}&status=LIVE&status=DRAFT&status=SCHEDULED"
        )
        status, text = http_request("GET", url, headers={"Authorization": f"Bearer {token}"})
        if status != 200:
            return f"Blogger list error ({status}): {text}", True

        items = json.loads(text).get("items", [])
        if not items:
            return "No posts found.", False
        lines = [
            f"- [{p.get('status')}] {p.get('title')} (ID: {p.get('id')}, Date: {p.get('published', 'Draft')}, URL: {p.get('url', 'N/A')})"
            for p in items
        ]
        return "\n".join(lines), False

    def tool_get_unshared_fb_posts(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        if not self.cfg["blog_id"]:
            return "Error: BLOGGER_BLOG_ID environment variable is not set.", True

        limit = max(1, min(int(args.get("limit", 50)), 100))
        status_filter = str(args.get("status_filter", "ALL")).upper()
        if status_filter == "LIVE":
            status_query = "status=LIVE"
        elif status_filter == "SCHEDULED":
            status_query = "status=SCHEDULED"
        else:
            status_query = "status=LIVE&status=SCHEDULED"

        shared = self._load_fb_shared()
        all_items = self._fetch_all_blogger_posts(status_query=status_query, fetch_bodies=True, max_pages=10)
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
        if not self.cfg["blog_id"]:
            return "Error: BLOGGER_BLOG_ID environment variable is not set.", True

        urls = args.get("urls") or []
        if not isinstance(urls, list) or not urls:
            return "Error: Provide a non-empty list of URLs in 'urls'.", True

        active_items = self._fetch_all_blogger_posts(
            status_query="status=LIVE&status=SCHEDULED", fetch_bodies=False, max_pages=15
        )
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
                http_status, body = http_request(
                    "GET",
                    clean_u,
                    headers={"User-Agent": f"msa-blogger-mcp/{__version__}"},
                    timeout=15,
                )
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
            except Exception as err:
                results.append({
                    "input_url": raw_u,
                    "action": "REVIEW_MANUALLY",
                    "reason": f"Verification failed ({err}); do not delete automatically.",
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
        image_url = str(args.get("image_url", "")).strip()
        filename = str(args.get("filename", "")).strip()
        if not image_url.startswith(("http://", "https://")):
            return "Error: A valid http/https 'image_url' is required.", True

        fb_tmp_dir: Path = self.cfg["fb_tmp_dir"]
        fb_tmp_dir.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(image_url, headers={"User-Agent": f"msa-blogger-mcp/{__version__}"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw_bytes = resp.read()
                ctype = resp.headers.get("Content-Type", "").lower()
        except Exception as err:
            return f"Image download failed: {err}", True

        if (
            "svg" in ctype
            or image_url.split("?", 1)[0].lower().endswith(".svg")
            or raw_bytes.lstrip().startswith(b"<svg")
        ):
            return (
                "Error: Image is in SVG format. Social platforms require raster JPG/PNG/WebP images. "
                "Convert the SVG to JPG/PNG or provide a raster image URL."
            ), True

        if not filename:
            url_base = Path(urllib.parse.urlparse(image_url).path).name or "fb_cover.jpg"
            filename = url_base
        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "-", Path(filename).name)
        if not re.search(r"\.(jpg|jpeg|png|webp)$", safe_name, re.IGNORECASE):
            ext = ".png" if "png" in ctype else (".webp" if "webp" in ctype else ".jpg")
            safe_name += ext

        clean_bytes = strip_image_metadata(raw_bytes)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        local_path = fb_tmp_dir / f"{timestamp}_{safe_name}"
        local_path.write_bytes(clean_bytes)

        return str(local_path), False

    def tool_mark_fb_shared(self, args: Dict[str, Any]) -> Tuple[str, bool]:
        post_id = str(args.get("post_id", "")).strip()
        if not post_id:
            return "Error: 'post_id' is required.", True

        shared = self._load_fb_shared()
        shared[post_id] = {
            "title": str(args.get("title", "")),
            "blog_url": str(args.get("blog_url", "")),
            "fb_scheduled_time": str(args.get("fb_scheduled_time", "")),
            "marked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._save_fb_shared(shared)

        cleanup_note = ""
        cleanup_path = str(args.get("cleanup_image_path", "")).strip()
        if cleanup_path:
            cp = Path(cleanup_path).expanduser()
            if cp.is_file():
                try:
                    cp.unlink()
                    cleanup_note = " Temporary local image deleted."
                except OSError as err:
                    cleanup_note = f" (Warning: could not delete temp image: {err})"

        return f"Post ID {post_id} recorded as shared (total shared: {len(shared)}).{cleanup_note}", False


TOOLS = [
    {
        "name": "upload_image",
        "description": "Strip C2PA/JUMBF, XMP, and EXIF metadata from a local PNG/JPEG/WebP/SVG image, upload it to GitHub, return its jsDelivr CDN URL, and optionally delete the local file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "Absolute or relative path to the local image file."},
                "delete_after_upload": {
                    "type": "boolean",
                    "default": True,
                    "description": "Delete the local source image after a successful upload.",
                },
            },
            "required": ["image_path"],
        },
    },
    {
        "name": "upload_svg_diagram",
        "description": "Clean comments and <metadata> from raw SVG markup, upload it to GitHub, and return a fast jsDelivr CDN URL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "svg_code": {"type": "string", "description": "Raw <svg>...</svg> markup."},
                "filename": {"type": "string", "description": "Target SVG filename (e.g., diagram.svg)."},
            },
            "required": ["svg_code", "filename"],
        },
    },
    {
        "name": "read_blog_memory",
        "description": "Read the persistent blog memory Markdown file (BLOGGER_MEMORY.md).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "append_blog_memory",
        "description": "Append a timestamped update entry to BLOGGER_MEMORY.md.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entry": {"type": "string", "description": "Markdown text entry to append."},
            },
            "required": ["entry"],
        },
    },
    {
        "name": "update_blog_memory",
        "description": "Replace BLOGGER_MEMORY.md with new content (automatically saves a .bak backup of the previous file).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "Full Markdown content to write."},
            },
            "required": ["content"],
        },
    },
    {
        "name": "create_blogger_post",
        "description": "Create a new Google Blogger draft post (or immediately schedule it with publish_date_iso) and return Post ID and Edit URL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Post title."},
                "html_content": {"type": "string", "description": "Complete HTML body of the post."},
                "labels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of Blogger labels/tags.",
                },
                "publish_date_iso": {
                    "type": "string",
                    "description": "Optional RFC 3339 ISO-8601 timestamp (e.g., 2026-12-15T10:00:00+06:00) to schedule immediately.",
                },
            },
            "required": ["title", "html_content"],
        },
    },
    {
        "name": "schedule_blogger_post",
        "description": "Schedule an existing Blogger draft post for a specific future ISO-8601 timestamp.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string", "description": "Blogger numeric Post ID."},
                "publish_date_iso": {
                    "type": "string",
                    "description": "RFC 3339 ISO-8601 schedule timestamp (e.g., 2026-12-15T10:00:00+06:00).",
                },
            },
            "required": ["post_id", "publish_date_iso"],
        },
    },
    {
        "name": "list_recent_posts",
        "description": "List recent LIVE, DRAFT, and SCHEDULED Blogger posts with Post ID, date, URL, and status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_results": {"type": "integer", "default": 5, "description": "Maximum number of posts to return."},
            },
        },
    },
    {
        "name": "get_unshared_fb_posts",
        "description": "Fetch LIVE and/or SCHEDULED Blogger posts not yet recorded in fb_shared.json, sorted chronologically with featured image URL and excerpt.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 50, "description": "Maximum number of unshared posts to return (1-100)."},
                "status_filter": {
                    "type": "string",
                    "enum": ["ALL", "LIVE", "SCHEDULED"],
                    "default": "ALL",
                    "description": "Filter by Blogger post status.",
                },
            },
        },
    },
    {
        "name": "audit_fb_blogger_urls",
        "description": "Audit a list of social post URLs against active Blogger posts and live HTTP 404/410 checks to distinguish active posts (KEEP_ACTIVE_BLOGGER), dead/deleted posts (DELETE_DEAD_BLOGGER_POST), and non-blog URLs (KEEP_NON_BLOGGER).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "urls": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of URLs extracted from social media posts to verify.",
                },
            },
            "required": ["urls"],
        },
    },
    {
        "name": "download_image_for_fb",
        "description": "Download a raster featured image (JPG/PNG/WebP), strip its metadata, and save it to the local fb_tmp directory for native social photo posting.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "image_url": {"type": "string", "description": "Public http/https URL of the raster image."},
                "filename": {"type": "string", "description": "Optional local filename override."},
            },
            "required": ["image_url"],
        },
    },
    {
        "name": "mark_fb_shared",
        "description": "Record a shared/scheduled Blogger Post ID in fb_shared.json to prevent duplicate sharing and optionally delete its temporary local image.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "post_id": {"type": "string", "description": "Blogger numeric Post ID."},
                "title": {"type": "string", "description": "Post title."},
                "blog_url": {"type": "string", "description": "Canonical Blogger post URL."},
                "fb_scheduled_time": {"type": "string", "description": "Scheduled or published social timestamp."},
                "cleanup_image_path": {"type": "string", "description": "Optional temporary local image path to delete."},
            },
            "required": ["post_id"],
        },
    },
]

RESOURCES = [
    {
        "uri": "blogger://memory",
        "name": "Blogger Master Memory",
        "description": "Persistent blog guidelines, HTML/CSS templates, automation rules, and post log",
        "mimeType": "text/markdown",
    }
]


def _send(obj: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def serve_stdio() -> None:
    srv = BloggerMCPServer()
    dispatch = {
        "upload_image": srv.tool_upload_image,
        "upload_svg_diagram": srv.tool_upload_svg_diagram,
        "read_blog_memory": srv.tool_read_blog_memory,
        "append_blog_memory": srv.tool_append_blog_memory,
        "update_blog_memory": srv.tool_update_blog_memory,
        "create_blogger_post": srv.tool_create_blogger_post,
        "schedule_blogger_post": srv.tool_schedule_blogger_post,
        "list_recent_posts": srv.tool_list_recent_posts,
        "get_unshared_fb_posts": srv.tool_get_unshared_fb_posts,
        "audit_fb_blogger_urls": srv.tool_audit_fb_blogger_urls,
        "download_image_for_fb": srv.tool_download_image_for_fb,
        "mark_fb_shared": srv.tool_mark_fb_shared,
    }

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if req_id is None:
            continue

        if method == "initialize":
            ver = params.get("protocolVersion", "2024-11-05")
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": ver,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {"name": "msa-blogger-mcp", "version": __version__},
                },
            })
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "resources/list":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"resources": RESOURCES}})
        elif method == "resources/read":
            uri = params.get("uri", "")
            if uri == "blogger://memory":
                srv._reload_cfg()
                text, _ = srv.tool_read_blog_memory({})
                _send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "contents": [{"uri": uri, "mimeType": "text/markdown", "text": text}]
                    },
                })
            else:
                _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": f"Unknown resource: {uri}"}})
        elif method == "prompts/list":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}})
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            srv._reload_cfg()
            handler = dispatch.get(name)
            try:
                if handler is None:
                    out, is_err = f"Unknown tool: {name}", True
                else:
                    out, is_err = handler(args)
            except Exception as err:
                out, is_err = f"Error: {err}", True
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": str(out)}], "isError": is_err},
            })
        else:
            _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="msa-blogger-mcp",
        description="Model Context Protocol (MCP) stdio server for Google Blogger automation.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.parse_args()
    serve_stdio()


if __name__ == "__main__":
    main()
