"""Optional pluggable image upload bridge (GitHub + jsDelivr CDN or ImgBB) with magic-byte & symlink validation."""

import base64
import json
import re
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from . import __version__
from .client import http_request_with_retry
from .security import (
    MAX_IMAGE_BYTES,
    FileSecurityError,
    detect_image_format,
    read_validated_local_image,
)

_EXT_BY_FORMAT = {
    "png": ".png",
    "jpeg": ".jpg",
    "webp": ".webp",
    "gif": ".gif",
    "svg": ".svg",
}


def upload_via_pluggable_bridge(
    cfg: Dict[str, Any],
    strip_image_fn: Callable[[bytes], bytes],
    clean_svg_fn: Callable[[str], str],
    image_path: str = "",
    image_base64: str = "",
    filename: str = "",
    provider: str = "auto",
    alt_text: str = "",
    delete_after_upload: bool = False,
    confirm_delete: bool = False,
    max_retries: int = 3,
    base_delay: float = 0.6,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Tuple[str, bool]:
    """
    Upload a validated image asset to the user's configured backend:
    - Validates magic bytes (PNG/JPEG/WebP/GIF) or strict sanitized SVG XML (never trusts file extensions alone).
    - Rejects symlinks and enforces a 10 MB file size cap.
    - Preserves local source file by default; requires explicit confirm_delete=True alongside delete_after_upload=True.
    - Provider A ('github'): GitHub Repository + jsDelivr CDN (IMAGE_GITHUB_REPO, IMAGE_GITHUB_TOKEN, IMAGE_GITHUB_BRANCH)
    - Provider B ('imgbb'): ImgBB API (IMGBB_API_KEY)
    """
    gh_repo = str(cfg.get("image_github_repo") or cfg.get("github_repo") or "").strip()
    gh_token = str(cfg.get("image_github_token") or cfg.get("github_token") or "").strip()
    gh_branch = str(cfg.get("image_github_branch") or cfg.get("github_branch") or "main").strip() or "main"
    imgbb_key = str(cfg.get("imgbb_api_key") or "").strip()

    has_github = bool(gh_repo and gh_token)
    has_imgbb = bool(imgbb_key)

    chosen = (provider or "auto").strip().lower()
    if chosen == "auto":
        if has_github:
            chosen = "github"
        elif has_imgbb:
            chosen = "imgbb"
        else:
            return (
                "Image upload bridge is not configured yet (Blogger API v3 does not provide a native image upload endpoint).\n"
                "Enable one of the two supported providers in your MCP environment or ~/.config/msa-blogger-mcp/.env:\n"
                "  Option A (Free GitHub + jsDelivr CDN):\n"
                "    IMAGE_GITHUB_REPO=your-username/blog-images\n"
                "    IMAGE_GITHUB_TOKEN=your_github_personal_access_token_here\n"
                "    IMAGE_GITHUB_BRANCH=main\n"
                "  Option B (ImgBB API):\n"
                "    IMGBB_API_KEY=your_imgbb_api_key  (from https://api.imgbb.com/)"
            ), True

    if chosen == "github" and not has_github:
        return (
            "Provider 'github' selected, but IMAGE_GITHUB_REPO and IMAGE_GITHUB_TOKEN (or GITHUB_REPO/GITHUB_TOKEN) "
            "are not set. Configure both environment variables and retry."
        ), True

    if chosen == "imgbb" and not has_imgbb:
        return (
            "Provider 'imgbb' selected, but IMGBB_API_KEY is not set. "
            "Get a free API key from https://api.imgbb.com/ and set IMGBB_API_KEY in your environment."
        ), True

    # Load and strictly validate raw bytes from image_path or image_base64
    src_file: Optional[Path] = None
    if image_path and image_path.strip():
        try:
            src_file, raw_bytes, detected_fmt = read_validated_local_image(image_path, max_bytes=MAX_IMAGE_BYTES)
        except FileNotFoundError:
            return f"Error: Local image file not found: {image_path}", True
        except FileSecurityError as sec_err:
            return f"Security Error: {sec_err}", True
        default_name = src_file.name
    elif image_base64 and image_base64.strip():
        b64_txt = image_base64.strip()
        if "," in b64_txt and b64_txt.lower().startswith("data:"):
            b64_txt = b64_txt.split(",", 1)[1]
        if len(b64_txt) > int(MAX_IMAGE_BYTES * 1.4):
            return f"Security Error: Base64 image exceeds maximum allowed size of {MAX_IMAGE_BYTES // (1024 * 1024)} MB.", True
        try:
            raw_bytes = base64.b64decode(b64_txt, validate=False)
        except Exception as err:
            return f"Error: Invalid base64 image payload: {err}", True
        if len(raw_bytes) > MAX_IMAGE_BYTES:
            return f"Security Error: Image exceeds maximum allowed size of {MAX_IMAGE_BYTES // (1024 * 1024)} MB.", True
        detected_fmt = detect_image_format(raw_bytes) or ""
        if not detected_fmt:
            return (
                "Security Error: Unsupported or invalid image content. "
                "Magic bytes must match PNG, JPEG, WebP, GIF, or valid SVG XML."
            ), True
        default_name = f"asset{_EXT_BY_FORMAT[detected_fmt]}"
    else:
        return "Error: Provide either 'image_path' (local file) or 'image_base64'.", True

    raw_name = (filename or default_name).strip()
    safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "-", Path(raw_name).stem) or "asset"
    safe_name = f"{safe_stem}{_EXT_BY_FORMAT[detected_fmt]}"
    is_svg = detected_fmt == "svg"

    if is_svg:
        try:
            clean_bytes = clean_svg_fn(raw_bytes.decode("utf-8")).encode("utf-8")
        except Exception as svg_err:
            return f"Security Error: SVG validation/sanitization failed: {svg_err}", True
    else:
        clean_bytes = strip_image_fn(raw_bytes)

    if chosen == "github":
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        remote_path = f"images/{timestamp}_{safe_name}"
        api_url = f"https://api.github.com/repos/{gh_repo}/contents/{remote_path}"
        headers = {
            "Authorization": f"Bearer {gh_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": f"msa-blogger-mcp/{__version__}",
        }
        payload = json.dumps({
            "message": f"Upload blog asset: {safe_name}",
            "content": base64.b64encode(clean_bytes).decode("utf-8"),
            "branch": gh_branch,
        }).encode("utf-8")

        status, text, _ = http_request_with_retry(
            "PUT",
            api_url,
            headers=headers,
            data=payload,
            max_retries=max_retries,
            base_delay=base_delay,
            sleep_fn=sleep_fn,
            idempotent=False,
            allow_redirects=False,
        )
        if status not in (200, 201):
            return f"GitHub upload failed (HTTP {status}): {text[:300]}", True

        cdn_url = f"https://cdn.jsdelivr.net/gh/{gh_repo}@{gh_branch}/{remote_path}"
        deleted = _maybe_cleanup_local(src_file, delete_after_upload and confirm_delete)
        result = {
            "provider": "github_jsdelivr",
            "format": detected_fmt,
            "url": cdn_url,
            "filename": safe_name,
            "bytes": len(clean_bytes),
            "html_snippet": _build_img_tag(cdn_url, alt_text or safe_name),
            "local_deleted": deleted,
        }
        return json.dumps(result, indent=2, ensure_ascii=False), False

    # Provider B: ImgBB
    if is_svg:
        return (
            "Error: ImgBB only accepts raster images (JPG, PNG, GIF, WebP), not SVG. "
            "Use the GitHub + jsDelivr provider (IMAGE_GITHUB_REPO / IMAGE_GITHUB_TOKEN) for SVG diagrams, "
            "or convert the SVG to PNG/JPG first."
        ), True

    stem = Path(safe_name).stem or "blog-asset"
    form_body = urllib.parse.urlencode({
        "key": imgbb_key,
        "image": base64.b64encode(clean_bytes).decode("utf-8"),
        "name": stem,
    }).encode("utf-8")

    status, text, _ = http_request_with_retry(
        "POST",
        "https://api.imgbb.com/1/upload",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": f"msa-blogger-mcp/{__version__}",
        },
        data=form_body,
        max_retries=max_retries,
        base_delay=base_delay,
        sleep_fn=sleep_fn,
        idempotent=False,
        allow_redirects=False,
    )
    if status not in (200, 201):
        return f"ImgBB upload failed (HTTP {status}): {text[:300]}", True

    try:
        parsed = json.loads(text)
        data = parsed.get("data") or {}
        img_url = str(data.get("url") or data.get("display_url") or "")
    except Exception as err:
        return f"ImgBB returned invalid JSON: {err}", True

    if not img_url:
        return f"ImgBB upload response did not include an image URL: {text[:300]}", True

    deleted = _maybe_cleanup_local(src_file, delete_after_upload and confirm_delete)
    result = {
        "provider": "imgbb",
        "format": detected_fmt,
        "url": img_url,
        "display_url": data.get("display_url", img_url),
        "width": data.get("width"),
        "height": data.get("height"),
        "bytes": len(clean_bytes),
        "html_snippet": _build_img_tag(img_url, alt_text or stem),
        "local_deleted": deleted,
    }
    return json.dumps(result, indent=2, ensure_ascii=False), False


def _maybe_cleanup_local(src_file: Optional[Path], allow_delete: bool) -> bool:
    if allow_delete and src_file is not None and src_file.is_file() and not src_file.is_symlink():
        try:
            src_file.unlink()
            return True
        except OSError:
            return False
    return False


def _build_img_tag(url: str, alt: str) -> str:
    safe_alt = alt.replace('"', "&quot;")
    return f'<img src="{url}" alt="{safe_alt}" loading="lazy" style="max-width:100%;height:auto;" />'
