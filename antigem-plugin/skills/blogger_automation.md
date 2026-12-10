---
name: Blogger Publishing & Social Automation
description: Publish and schedule SEO-ready Blogger posts with metadata-free GitHub/jsDelivr SVG & image hosting, persistent memory, and social cross-post deduplication.
---

# Blogger Publishing & Social Automation

Use this workflow whenever publishing new posts or syncing posts to social media with **MSA Blogger MCP**.

## Publishing Workflow

1. **Check Context & Deduplicate:** Call `read_blog_memory` and `list_recent_posts({ "max_results": 20 })` so you follow the blog's formatting rules and avoid duplicate topics.
2. **Host Visuals Cleanly:**
   - For vector diagrams: call `upload_svg_diagram({ "svg_code": "<svg ...>...</svg>", "filename": "cover.svg" })` sequentially to avoid GitHub commit conflicts.
   - For local raster photos: call `upload_image({ "image_path": "~/path/to/photo.jpg" })` to strip EXIF/XMP/C2PA metadata automatically and receive a fast `cdn.jsdelivr.net` URL.
3. **Create Draft:** Call `create_blogger_post({ "title": "...", "html_content": "...", "labels": [...] })` without `publish_date_iso` if you want to set Custom Permalink and Search Description in Blogger first, or pass `publish_date_iso` (RFC 3339, e.g. `2026-12-15T10:00:00+06:00`) to schedule immediately.
4. **Schedule Draft:** Once ready, call `schedule_blogger_post({ "post_id": "...", "publish_date_iso": "..." })`.
5. **Log to Memory:** Call `append_blog_memory({ "entry": "..." })` with Title, Post ID, URL, Labels, Publish Date, and CDN image links.

## Social Cross-Post Deduplication & Audit

1. Call `get_unshared_fb_posts({ "limit": 50, "status_filter": "ALL" })` to fetch only LIVE/SCHEDULED posts not yet recorded in the local shared registry.
2. To audit existing social posts for broken links, pass extracted URLs to `audit_fb_blogger_urls({ "urls": [...] })`. Only treat `DELETE_DEAD_BLOGGER_POST` (HTTP 404/410) as dead links; never touch `KEEP_NON_BLOGGER` or `KEEP_STATIC_OR_HOME`.
3. For raster covers, call `download_image_for_fb({ "image_url": "..." })` to save a metadata-free local copy.
4. Immediately after publishing or scheduling on social media, call `mark_fb_shared({ "post_id": "...", "title": "...", "blog_url": "...", "fb_scheduled_time": "..." })` to lock the post against duplicates.
