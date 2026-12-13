"""Local Markdown/JSON blog backup exporter and dry-run-first bulk operations."""

import json
import re
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .content_engine import html_to_markdown, sanitize_blogger_html
from .security import FileSecurityError, assert_no_symlink_in_path, atomic_write_no_symlink


class PathSecurityError(ValueError):
    """Raised when an output directory path attempts path traversal or targets a forbidden root."""


def safe_resolve_output_dir(raw_output_dir: str, allowed_root: str = "") -> Path:
    """
    Validate and resolve an export/backup directory while blocking path traversal attacks:
    - Rejects null bytes and raw '..' parent-traversal path segments.
    - Blocks writing directly into critical OS system directories (/etc, /bin, /sbin, /usr, /proc, /sys, C:\\Windows).
    - If BLOGGER_BACKUP_ROOT (allowed_root) is configured, strictly enforces target stays inside allowed_root.
    """
    if not raw_output_dir or not raw_output_dir.strip():
        raise PathSecurityError("output_dir cannot be empty.")
    if "\x00" in raw_output_dir:
        raise PathSecurityError("Invalid null byte in output_dir.")

    norm_parts = re.split(r"[\\/]+", raw_output_dir.strip())
    if ".." in norm_parts:
        raise PathSecurityError(
            f"Path traversal ('..') is not allowed in output_dir: {raw_output_dir!r}. Provide a direct clean directory path."
        )

    expanded = Path(raw_output_dir.strip()).expanduser()
    try:
        if allowed_root and allowed_root.strip():
            base_expanded = Path(allowed_root.strip()).expanduser()
            assert_no_symlink_in_path(base_expanded, check_target=True)
            base_root = base_expanded.resolve()
            candidate = (base_root / expanded) if not expanded.is_absolute() else expanded
            assert_no_symlink_in_path(candidate, check_target=True)
            target = candidate.resolve()
            try:
                target.relative_to(base_root)
            except ValueError as exc:
                raise PathSecurityError(
                    f"output_dir {str(target)!r} escapes configured BLOGGER_BACKUP_ROOT {str(base_root)!r}."
                ) from exc
        else:
            assert_no_symlink_in_path(expanded, check_target=True)
            target = expanded.resolve()
    except FileSecurityError as sec_err:
        raise PathSecurityError(str(sec_err)) from sec_err

    raw_posix = expanded.as_posix().lower().rstrip("/") or "/"
    posix_str = target.as_posix().lower().rstrip("/") or "/"
    forbidden_prefixes = (
        "/etc", "/private/etc", "/system", "/bin", "/sbin", "/proc", "/sys", "/dev", "/boot",
        "c:/windows", "c:/system32",
    )
    for candidate in (raw_posix, posix_str):
        for fp in forbidden_prefixes:
            if candidate == fp or candidate.startswith(fp + "/"):
                raise PathSecurityError(f"Refusing to write backup files into protected system path: {target}")

    return target


def safe_post_filename(post: Dict[str, Any], ext: str = ".md") -> str:
    """Build a deterministic, traversal-proof filename (<YYYY-MM-DD>-<slug>-<id>.<ext>)."""
    pid = re.sub(r"[^A-Za-z0-9_-]", "", str(post.get("id", "post"))) or "post"
    pub = str(post.get("published") or post.get("updated") or "")[:10]
    date_prefix = pub if re.match(r"^\d{4}-\d{2}-\d{2}$", pub) else "draft"
    raw_title = str(post.get("title") or "untitled").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", raw_title).strip("-")[:60] or "untitled"
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    return f"{date_prefix}-{slug}-{pid}{clean_ext}"


def format_post_as_markdown_with_frontmatter(post: Dict[str, Any], blog_id: str = "") -> str:
    """Render a Blogger post dict as YAML frontmatter + clean Markdown body."""
    def _yaml_str(val: str) -> str:
        escaped = str(val or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
        return f'"{escaped}"'

    labels = [str(lb).strip() for lb in (post.get("labels") or []) if str(lb).strip()]
    labels_yaml = "[" + ", ".join(_yaml_str(lb) for lb in labels) + "]"
    bid = str((post.get("blog") or {}).get("id") or blog_id or "")

    fm_lines = [
        "---",
        f"title: {_yaml_str(post.get('title', ''))}",
        f"post_id: {_yaml_str(str(post.get('id', '')))}",
        f"blog_id: {_yaml_str(bid)}",
        f"status: {_yaml_str(post.get('status', 'LIVE'))}",
        f"date: {_yaml_str(post.get('published', ''))}",
        f"updated: {_yaml_str(post.get('updated', ''))}",
        f"url: {_yaml_str(post.get('url', ''))}",
        f"labels: {labels_yaml}",
        "---",
        "",
    ]
    md_body = html_to_markdown(post.get("content", "") or "")
    return "\n".join(fm_lines) + md_body


def run_backup_blog(
    blog_id: str,
    api_fn: Callable[[str, str, Optional[Dict[str, Any]], str], Tuple[Optional[Dict[str, Any]], Optional[str]]],
    output_dir_raw: str,
    allowed_root: str = "",
    status_filter: str = "all",
    export_format: str = "markdown",
    max_posts: int = 200,
    page_delay_seconds: float = 0.1,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Tuple[str, bool]:
    """Paginate through Blogger posts safely and write individual files + backup-index.json."""
    try:
        out_dir = safe_resolve_output_dir(output_dir_raw, allowed_root=allowed_root)
    except PathSecurityError as err:
        return f"Security Error: {err}", True

    out_dir.mkdir(parents=True, exist_ok=True)
    st = (status_filter or "all").lower()
    statuses = ["LIVE", "DRAFT", "SCHEDULED"] if st == "all" else [st.upper()]
    status_qs = "&".join(f"status={s}" for s in statuses)

    collected: List[Dict[str, Any]] = []
    page_token: Optional[str] = None

    while len(collected) < max_posts:
        batch_size = min(50, max_posts - len(collected))
        path = (
            f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts"
            f"?maxResults={batch_size}&fetchBodies=true&{status_qs}&view=ADMIN"
        )
        if page_token:
            path += f"&pageToken={urllib.parse.quote(page_token, safe='')}"

        data, err = api_fn("GET", path, None, "Backup blog posts")
        if err:
            return err, True
        assert data is not None
        items = data.get("items") or []
        collected.extend(items)
        page_token = data.get("nextPageToken")
        if not page_token or not items:
            break
        if page_delay_seconds > 0:
            sleep_fn(page_delay_seconds)

    fmt = (export_format or "markdown").lower()
    ext = ".md" if fmt == "markdown" else ".json"
    manifest_files: List[Dict[str, Any]] = []

    for p in collected[:max_posts]:
        fname = safe_post_filename(p, ext=ext)
        dest = out_dir / fname
        # Double-lock: reject symlinks and guarantee dest sits inside out_dir
        try:
            assert_no_symlink_in_path(dest, check_target=True)
            dest.resolve().relative_to(out_dir)
            file_body = (
                format_post_as_markdown_with_frontmatter(p, blog_id=blog_id)
                if fmt == "markdown"
                else json.dumps(p, indent=2, ensure_ascii=False) + "\n"
            )
            atomic_write_no_symlink(dest, file_body)
        except (FileSecurityError, ValueError) as sec_err:
            return f"Security Error: {sec_err}", True

        manifest_files.append({
            "post_id": str(p.get("id", "")),
            "title": p.get("title", ""),
            "status": p.get("status", ""),
            "published": p.get("published", ""),
            "labels": p.get("labels", []),
            "url": p.get("url", ""),
            "file": fname,
        })

    manifest = {
        "blog_id": blog_id,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "status_filter": status_filter,
        "format": fmt,
        "total_posts": len(manifest_files),
        "output_dir": str(out_dir),
        "files": manifest_files,
    }
    index_path = out_dir / "backup-index.json"
    try:
        atomic_write_no_symlink(index_path, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    except FileSecurityError as sec_err:
        return f"Security Error: {sec_err}", True

    return json.dumps({
        "success": True,
        "blog_id": blog_id,
        "format": fmt,
        "total_posts_exported": len(manifest_files),
        "output_dir": str(out_dir),
        "manifest_path": str(index_path),
        "sample_files": [f["file"] for f in manifest_files[:10]],
    }, indent=2, ensure_ascii=False), False


def run_bulk_manage_labels(
    blog_id: str,
    api_fn: Callable[[str, str, Optional[Dict[str, Any]], str], Tuple[Optional[Dict[str, Any]], Optional[str]]],
    filter_label: str = "",
    status_filter: str = "all",
    add_labels: Optional[List[str]] = None,
    remove_labels: Optional[List[str]] = None,
    max_posts: int = 20,
    dry_run: bool = True,
) -> Tuple[str, bool]:
    """Batch-add or remove labels across matching posts (defaults strictly to dry_run=True)."""
    to_add = [str(x).strip() for x in (add_labels or []) if str(x).strip()]
    to_rem_lower = {str(x).strip().lower() for x in (remove_labels or []) if str(x).strip()}
    if not to_add and not to_rem_lower:
        return "Error: Provide at least one label in 'add_labels' or 'remove_labels'.", True

    st = (status_filter or "all").lower()
    statuses = ["LIVE", "DRAFT", "SCHEDULED"] if st == "all" else [st.upper()]
    q_parts = [f"maxResults={min(50, max(1, max_posts))}", "fetchBodies=false", "view=ADMIN"]
    for s in statuses:
        q_parts.append(f"status={s}")
    if filter_label and filter_label.strip():
        q_parts.append(f"labels={urllib.parse.quote(filter_label.strip(), safe=',')}")

    data, err = api_fn("GET", f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts?" + "&".join(q_parts), None, "Bulk list posts")
    if err:
        return err, True
    assert data is not None
    posts = (data.get("items") or [])[:max_posts]

    changes: List[Dict[str, Any]] = []
    unchanged_count = 0

    for p in posts:
        pid = str(p.get("id", ""))
        old_labels = [str(x).strip() for x in (p.get("labels") or []) if str(x).strip()]
        kept = [lb for lb in old_labels if lb.lower() not in to_rem_lower]
        existing_lower = {lb.lower() for lb in kept}
        for new_lb in to_add:
            if new_lb.lower() not in existing_lower:
                kept.append(new_lb)
                existing_lower.add(new_lb.lower())

        if kept == old_labels:
            unchanged_count += 1
            continue

        entry: Dict[str, Any] = {
            "post_id": pid,
            "title": p.get("title", ""),
            "before_labels": old_labels,
            "after_labels": kept,
        }
        if not dry_run:
            _, p_err = api_fn(
                "PATCH",
                f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(pid, safe='')}",
                {"labels": kept},
                f"Bulk update labels on {pid}",
            )
            entry["applied"] = p_err is None
            if p_err:
                entry["error"] = p_err
        changes.append(entry)

    report = {
        "dry_run": dry_run,
        "blog_id": blog_id,
        "posts_inspected": len(posts),
        "posts_matching_change": len(changes),
        "posts_already_matching": unchanged_count,
        "applied_ok": 0 if dry_run else sum(1 for c in changes if c.get("applied")),
        "failed": 0 if dry_run else sum(1 for c in changes if not c.get("applied")),
        "items": changes,
    }
    return json.dumps(report, indent=2, ensure_ascii=False), False


def run_bulk_find_replace(
    blog_id: str,
    api_fn: Callable[[str, str, Optional[Dict[str, Any]], str], Tuple[Optional[Dict[str, Any]], Optional[str]]],
    find_pattern: str,
    replace_with: str,
    is_regex: bool = False,
    status_filter: str = "all",
    filter_label: str = "",
    max_posts: int = 20,
    dry_run: bool = True,
) -> Tuple[str, bool]:
    """Safely preview or apply find-and-replace diffs across post HTML bodies (defaults strictly to dry_run=True)."""
    if not find_pattern:
        return "Error: 'find' pattern cannot be empty.", True

    if is_regex:
        try:
            compiled = re.compile(find_pattern)
        except re.error as err:
            return f"Error: Invalid regular expression in 'find': {err}", True
    else:
        compiled = re.compile(re.escape(find_pattern))

    st = (status_filter or "all").lower()
    statuses = ["LIVE", "DRAFT", "SCHEDULED"] if st == "all" else [st.upper()]
    q_parts = [f"maxResults={min(50, max(1, max_posts))}", "fetchBodies=true", "view=ADMIN"]
    for s in statuses:
        q_parts.append(f"status={s}")
    if filter_label and filter_label.strip():
        q_parts.append(f"labels={urllib.parse.quote(filter_label.strip(), safe=',')}")

    data, err = api_fn("GET", f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts?" + "&".join(q_parts), None, "Bulk find/replace scan")
    if err:
        return err, True
    assert data is not None
    posts = (data.get("items") or [])[:max_posts]

    diffs: List[Dict[str, Any]] = []
    for p in posts:
        pid = str(p.get("id", ""))
        content = p.get("content", "") or ""
        matches = list(compiled.finditer(content))
        if not matches:
            continue

        # Literal mode uses a lambda replacement so backslashes (e.g. C:\new\test\1) are never parsed as regex escapes
        repl_arg: Any = replace_with if is_regex else (lambda _m: replace_with)
        new_content, count = compiled.subn(repl_arg, content)
        if new_content == content:
            continue

        snippets = []
        for m in matches[:3]:
            start = max(0, m.start() - 35)
            end = min(len(content), m.end() + 35)
            before_snip = content[start:end].replace("\n", " ")
            after_snip = compiled.sub(repl_arg, before_snip, count=1)
            snippets.append({"before": before_snip, "after": after_snip})

        item: Dict[str, Any] = {
            "post_id": pid,
            "title": p.get("title", ""),
            "status": p.get("status", ""),
            "replacements_count": count,
            "sample_diffs": snippets,
        }
        if not dry_run:
            safe_new_content = sanitize_blogger_html(new_content)
            _, p_err = api_fn(
                "PATCH",
                f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts/{urllib.parse.quote(pid, safe='')}",
                {"content": safe_new_content},
                f"Bulk replace on post {pid}",
            )
            item["applied"] = p_err is None
            if p_err:
                item["error"] = p_err
        diffs.append(item)

    report = {
        "dry_run": dry_run,
        "blog_id": blog_id,
        "is_regex": is_regex,
        "posts_scanned": len(posts),
        "posts_with_matches": len(diffs),
        "total_replacements": sum(d["replacements_count"] for d in diffs),
        "applied_ok": 0 if dry_run else sum(1 for d in diffs if d.get("applied")),
        "failed": 0 if dry_run else sum(1 for d in diffs if not d.get("applied")),
        "items": diffs,
    }
    return json.dumps(report, indent=2, ensure_ascii=False), False
