"""Native MCP Resources, Resource Templates, and Reusable MCP Prompts for msa-blogger-mcp."""

import json
import re
import urllib.parse
from collections import Counter
from typing import Any, Callable, Dict, List, Optional, Tuple

RESOURCE_TEMPLATES: List[Dict[str, Any]] = [
    {
        "uriTemplate": "blogger://blog/{blogId}/recent-posts",
        "name": "Recent Posts Summary (15)",
        "description": "Lightweight JSON summary of the 15 most recent Blogger posts (id, title, status, labels, url, updated) for deduplication and internal linking. Accepts numeric blogId or configured alias.",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "blogger://blog/{blogId}/labels",
        "name": "Blog Label Taxonomy",
        "description": "Deduplicated JSON list of all active labels on the blog with post counts for consistent SEO categorization. Accepts numeric blogId or configured alias.",
        "mimeType": "application/json",
    },
]

PROMPTS: List[Dict[str, Any]] = [
    {
        "name": "draft_seo_article",
        "description": "Check existing blog posts and labels first, draft an SEO-structured Blogger article (H2/H3 hierarchy, meta summary, lint check), and save safely as a draft.",
        "arguments": [
            {"name": "topic", "description": "Primary article topic or tutorial title.", "required": True},
            {"name": "target_audience", "description": "Intended reader persona (e.g. civil engineers, Python beginners).", "required": True},
            {"name": "language", "description": "Output language for the article (default: English).", "required": False},
            {"name": "blog_id", "description": "Optional numeric Blog ID or configured alias.", "required": False},
        ],
    },
    {
        "name": "audit_and_optimize_post",
        "description": "Fetch an existing Blogger post, run SEO/HTML linting (headings, alt text, links, CSS scoping, labels), and propose a clean diff before patching.",
        "arguments": [
            {"name": "post_id", "description": "Numeric Blogger Post ID to audit and optimize.", "required": True},
            {"name": "blog_id", "description": "Optional numeric Blog ID or configured alias.", "required": False},
        ],
    },
    {
        "name": "content_gap_planner",
        "description": "Analyze recent Blogger posts and label distribution to propose 5 high-value follow-up article topics with internal linking anchors.",
        "arguments": [
            {"name": "blog_id", "description": "Optional numeric Blog ID or configured alias.", "required": False},
        ],
    },
]


def build_resources_list(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build static + discovered concrete resources for resources/list."""
    resources: List[Dict[str, Any]] = [
        {
            "uri": "blogger://memory",
            "name": "Blogger Master Memory",
            "description": "Persistent blog guidelines, HTML/CSS templates, automation rules, and post log",
            "mimeType": "text/markdown",
        },
        {
            "uri": "blogger://blogs",
            "name": "Accessible Blogger Blogs",
            "description": "JSON list of accessible Google Blogger blogs with numeric IDs, names, URLs, and configured aliases",
            "mimeType": "application/json",
        },
    ]

    default_bid = str(cfg.get("blog_id") or "").strip()
    if default_bid:
        resources.append({
            "uri": f"blogger://blog/{default_bid}/recent-posts",
            "name": f"Recent Posts ({default_bid})",
            "description": "15 most recent posts (id, title, status, labels, url, updated) on the default blog",
            "mimeType": "application/json",
        })
        resources.append({
            "uri": f"blogger://blog/{default_bid}/labels",
            "name": f"Active Labels ({default_bid})",
            "description": "Deduplicated label taxonomy with post counts on the default blog",
            "mimeType": "application/json",
        })

    aliases: Dict[str, str] = cfg.get("blog_aliases") or {}
    for alias_name, target_id in sorted(aliases.items()):
        if alias_name and target_id:
            resources.append({
                "uri": f"blogger://blog/{alias_name}/recent-posts",
                "name": f"Recent Posts (alias: {alias_name})",
                "description": f"15 most recent posts for blog alias '{alias_name}' ({target_id})",
                "mimeType": "application/json",
            })
            resources.append({
                "uri": f"blogger://blog/{alias_name}/labels",
                "name": f"Active Labels (alias: {alias_name})",
                "description": f"Label taxonomy for blog alias '{alias_name}' ({target_id})",
                "mimeType": "application/json",
            })

    return resources


def read_mcp_resource(
    uri: str,
    cfg: Dict[str, Any],
    resolve_blog_id_fn: Callable[[Dict[str, Any]], Tuple[str, Optional[str]]],
    read_memory_fn: Callable[[], str],
    api_fn: Callable[[str, str, Optional[Dict[str, Any]], str], Tuple[Optional[Dict[str, Any]], Optional[str]]],
    fetch_all_posts_fn: Callable[[str, str, bool, int], Tuple[List[Dict[str, Any]], Optional[str]]],
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Resolve and read an MCP resource URI.
    Returns (result_payload_dict, jsonrpc_error_dict).
    """
    clean_uri = (uri or "").strip()

    if clean_uri == "blogger://memory":
        text = read_memory_fn()
        return {"contents": [{"uri": clean_uri, "mimeType": "text/markdown", "text": text}]}, None

    if clean_uri == "blogger://blogs":
        data, err = api_fn("GET", "/users/self/blogs", None, "Read blogger://blogs")
        if err:
            return None, {"code": -32000, "message": err}
        assert data is not None
        blogs = [
            {
                "id": str(b.get("id", "")),
                "name": b.get("name", ""),
                "url": b.get("url", ""),
                "status": b.get("status", ""),
                "posts_count": int((b.get("posts") or {}).get("totalItems", 0) or 0),
                "pages_count": int((b.get("pages") or {}).get("totalItems", 0) or 0),
            }
            for b in (data.get("items") or [])
        ]
        payload = {
            "count": len(blogs),
            "configured_default_blog_id": cfg.get("blog_id") or None,
            "configured_aliases": cfg.get("blog_aliases") or {},
            "blogs": blogs,
        }
        return {
            "contents": [{"uri": clean_uri, "mimeType": "application/json", "text": json.dumps(payload, indent=2, ensure_ascii=False)}]
        }, None

    m_recent = re.match(r"^blogger://blog/([^/]+)/recent-posts$", clean_uri)
    if m_recent:
        raw_bid = urllib.parse.unquote(m_recent.group(1))
        arg_map = {} if raw_bid == "default" else {"blog_id": raw_bid}
        blog_id, b_err = resolve_blog_id_fn(arg_map)
        if b_err:
            return None, {"code": -32602, "message": b_err}
        path = (
            f"/blogs/{urllib.parse.quote(blog_id, safe='')}/posts"
            "?maxResults=15&fetchBodies=false&status=LIVE&status=DRAFT&status=SCHEDULED&view=ADMIN"
        )
        data, err = api_fn("GET", path, None, f"Read recent posts for {blog_id}")
        if err:
            return None, {"code": -32000, "message": err}
        assert data is not None
        posts = [
            {
                "id": str(p.get("id", "")),
                "title": p.get("title", ""),
                "status": p.get("status", ""),
                "labels": p.get("labels", []),
                "url": p.get("url", ""),
                "updated": p.get("updated", ""),
            }
            for p in (data.get("items") or [])[:15]
        ]
        payload = {"blog_id": blog_id, "count": len(posts), "posts": posts}
        return {
            "contents": [{"uri": clean_uri, "mimeType": "application/json", "text": json.dumps(payload, indent=2, ensure_ascii=False)}]
        }, None

    m_labels = re.match(r"^blogger://blog/([^/]+)/labels$", clean_uri)
    if m_labels:
        raw_bid = urllib.parse.unquote(m_labels.group(1))
        arg_map = {} if raw_bid == "default" else {"blog_id": raw_bid}
        blog_id, b_err = resolve_blog_id_fn(arg_map)
        if b_err:
            return None, {"code": -32602, "message": b_err}
        items, err = fetch_all_posts_fn(blog_id, "status=LIVE&status=SCHEDULED", False, 10)
        if err:
            return None, {"code": -32000, "message": err}
        counts: Counter[str] = Counter()
        for p in items:
            for lb in (p.get("labels") or []):
                s = str(lb).strip()
                if s:
                    counts[s] += 1
        ranked = [{"label": k, "post_count": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))]
        payload = {"blog_id": blog_id, "unique_labels_count": len(ranked), "labels": ranked}
        return {
            "contents": [{"uri": clean_uri, "mimeType": "application/json", "text": json.dumps(payload, indent=2, ensure_ascii=False)}]
        }, None

    return None, {"code": -32602, "message": f"Unknown resource URI: {clean_uri}"}


def get_mcp_prompt(name: str, arguments: Optional[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Build an MCP prompt response for prompts/get, validating required arguments."""
    args = arguments if isinstance(arguments, dict) else {}

    if name == "draft_seo_article":
        topic = str(args.get("topic") or "").strip()
        audience = str(args.get("target_audience") or "").strip()
        if not topic or not audience:
            return None, {"code": -32602, "message": "Prompt 'draft_seo_article' requires 'topic' and 'target_audience'."}
        language = str(args.get("language") or "English").strip() or "English"
        blog_id = str(args.get("blog_id") or "").strip()
        blog_clause = f" for blog '{blog_id}'" if blog_id else ""

        instruction = (
            f"Draft a comprehensive, SEO-structured Blogger article{blog_clause} on the topic: \"{topic}\"\n"
            f"- Target Audience: {audience}\n"
            f"- Language: {language}\n\n"
            "Follow this exact workflow using msa-blogger-mcp tools:\n"
            "1. Context & Deduplication: Call `list_labels` and `list_posts(max_results=15)` (and `read_blog_memory` if used) "
            "to match existing category taxonomy, avoid duplicate angles, and identify 2-3 internal links to existing live posts.\n"
            "2. Structure & Formatting: Write clean Blogger-safe HTML (or Markdown with `content_format='markdown'`) starting body "
            "sections at `<h2>` and `<h3>` (never duplicate `<h1>` in body because Blogger renders the post title as `<h1>`). "
            "Wrap any wide comparison tables in responsive horizontal scroll containers and add descriptive `alt` attributes on every `<img>`.\n"
            "3. Pre-Publish Quality Gate: Run `audit_post_html` on your HTML draft and fix all warnings (heading hierarchy, alt attributes, "
            "HTTPS links, scoped `<style>` selectors, and a 140-149 character SEO `custom_meta_data` summary).\n"
            "4. Safe Draft Save: Call `create_post` with `is_draft=True` (never auto-publish live without my explicit confirmation) "
            "and share the Draft Post ID, Blogger Edit URL, chosen labels, and SEO audit score."
        )
        return {
            "description": f"Draft SEO-optimized Blogger article on '{topic}' for {audience}",
            "messages": [{"role": "user", "content": {"type": "text", "text": instruction}}],
        }, None

    if name == "audit_and_optimize_post":
        post_id = str(args.get("post_id") or "").strip()
        if not post_id:
            return None, {"code": -32602, "message": "Prompt 'audit_and_optimize_post' requires 'post_id'."}
        blog_id = str(args.get("blog_id") or "").strip()
        blog_hint = f", blog_id='{blog_id}'" if blog_id else ""

        instruction = (
            f"Audit and optimize existing Blogger post ID `{post_id}`:\n"
            f"1. Fetch the full post via `get_post(post_id='{post_id}', include_body=True, verbose=True{blog_hint})`.\n"
            f"2. Run `audit_post_html(post_id='{post_id}'{blog_hint})` and `list_labels({blog_hint.lstrip(', ')})`.\n"
            "3. Evaluate and report:\n"
            "   - Heading hierarchy (`<h1>` conflicts or skipped heading levels)\n"
            "   - Missing or generic `<img>` alt texts\n"
            "   - Unsecured `http://` links or empty anchor tags\n"
            "   - Unscoped inline `<style>` CSS selectors risking Blogger theme conflicts\n"
            "   - Label consistency and a 140-149 character Search Description suggestion\n"
            "4. Propose a clear, minimal before/after diff and run `update_post(..., dry_run=True)` first. "
            "Wait for my confirmation before applying the live `PATCH`."
        )
        return {
            "description": f"Audit and optimize Blogger post {post_id}",
            "messages": [{"role": "user", "content": {"type": "text", "text": instruction}}],
        }, None

    if name == "content_gap_planner":
        blog_id = str(args.get("blog_id") or "").strip()
        blog_arg = f"blog_id='{blog_id}'" if blog_id else ""

        instruction = (
            "Analyze our Blogger content library and build a 5-article content gap roadmap:\n"
            f"1. Call `list_posts({blog_arg + ', ' if blog_arg else ''}status='all', max_results=25)` and `list_labels({blog_arg})`.\n"
            "2. Identify strong topic clusters, underserved categories, and missing beginner-to-advanced bridges.\n"
            "3. Propose 5 high-value follow-up tutorial ideas. For each idea provide:\n"
            "   - Recommended SEO Title & URL slug\n"
            "   - Target search intent & 145-character meta description\n"
            "   - Exact existing labels to reuse\n"
            "   - 2 concrete internal linking opportunities pointing to/from our existing post URLs."
        )
        return {
            "description": "Generate 5 data-backed follow-up Blogger article ideas with internal links",
            "messages": [{"role": "user", "content": {"type": "text", "text": instruction}}],
        }, None

    return None, {"code": -32602, "message": f"Unknown prompt: {name}"}
