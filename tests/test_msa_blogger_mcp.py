from __future__ import annotations

import base64
import email.message
import io
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from msa_blogger_mcp import __version__  # noqa: E402
from msa_blogger_mcp.auth_setup import _extract_code_from_input  # noqa: E402
from msa_blogger_mcp.backup_bulk import PathSecurityError, safe_resolve_output_dir  # noqa: E402
from msa_blogger_mcp.client import format_google_api_error  # noqa: E402
from msa_blogger_mcp.config import secure_write_file  # noqa: E402
from msa_blogger_mcp.content_engine import (  # noqa: E402
    audit_post_html_content,
    html_to_markdown,
    markdown_to_blogger_html,
    sanitize_blogger_html,
)
from msa_blogger_mcp.server import (  # noqa: E402
    TOOLS,
    BloggerMCPServer,
    clean_svg_code,
    strip_image_metadata,
)
from msa_blogger_mcp.validation import ValidationError, validate_tool_Input  # noqa: E402


def _make_minimal_png(extra_text: bytes = b"") -> bytes:
    def png_chunk(ctype: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + ctype + payload + b"\x00\x00\x00\x00"

    chunks = [png_chunk(b"IHDR", b"\x00" * 13)]
    if extra_text:
        chunks.append(png_chunk(b"tEXt", b"Author\x00" + extra_text))
        chunks.append(png_chunk(b"eXIf", b"MM\x00*"))
    chunks.append(png_chunk(b"IDAT", b"\x78\x9c\x03\x00\x00\x00\x00\x01"))
    chunks.append(png_chunk(b"IEND", b""))
    return b"\x89PNG\r\n\x1a\n" + b"".join(chunks)


class _FakeHTTPResponse:
    def __init__(self, status: int, body: str, headers: dict | None = None):
        self.status = status
        self._body = body.encode("utf-8")
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_http_error(code: int, body: str, headers: dict | None = None) -> urllib.error.HTTPError:
    msg = email.message.Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    return urllib.error.HTTPError(
        url="https://www.googleapis.com/blogger/v3/test",
        code=code,
        msg=f"HTTP {code}",
        hdrs=msg,
        fp=io.BytesIO(body.encode("utf-8")),
    )


class TestSchemaValidation(unittest.TestCase):
    def setUp(self):
        self.schemas = {t["name"]: t["inputSchema"] for t in TOOLS}

    def test_all_36_tools_have_annotations_and_strict_schemas(self):
        self.assertEqual(len(TOOLS), 36)
        seen = set()
        for tool in TOOLS:
            name = tool["name"]
            self.assertNotIn(name, seen)
            seen.add(name)
            ann = tool.get("annotations")
            self.assertIsInstance(ann, dict, f"Missing annotations on {name}")
            for key in ("title", "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIn(key, ann, f"Missing {key} on {name}")
            self.assertIs(tool["inputSchema"].get("additionalProperties"), False, f"{name} must disallow extra props")

    def test_create_post_defaults_and_iso8601_validation(self):
        schema = self.schemas["create_post"]
        out = validate_tool_Input("create_post", schema, {"title": "Hello", "html_content": "<p>World</p>"})
        self.assertTrue(out["is_draft"])
        self.assertFalse(out["dry_run"])
        self.assertEqual(out["content_format"], "html")

        # Valid ISO-8601 timestamps & camelCase contentFormat
        out_tz = validate_tool_Input(
            "create_post",
            schema,
            {
                "title": "T",
                "html_content": "## Heading",
                "contentFormat": "markdown",
                "publish_date_iso": "2026-12-20T10:00:00+06:00",
            },
        )
        self.assertEqual(out_tz["publish_date_iso"], "2026-12-20T10:00:00+06:00")
        self.assertEqual(out_tz["contentFormat"], "markdown")

        # Bulk tools strictly default to dry_run=True
        bulk_lb = validate_tool_Input("bulk_manage_labels", self.schemas["bulk_manage_labels"], {"add_labels": ["SEO"]})
        self.assertTrue(bulk_lb["dry_run"])
        bulk_fr = validate_tool_Input(
            "bulk_find_replace", self.schemas["bulk_find_replace"], {"find": "http://old", "replace": "https://new"}
        )
        self.assertTrue(bulk_fr["dry_run"])

        # Invalid timestamp rejected
        with self.assertRaises(ValidationError):
            validate_tool_Input(
                "create_post",
                schema,
                {"title": "T", "html_content": "<p>B</p>", "publish_date_iso": "next-friday-10am"},
            )

    def test_rejects_unknown_fields_missing_required_and_bad_ranges(self):
        with self.assertRaises(ValidationError):
            validate_tool_Input("list_posts", self.schemas["list_posts"], {"unexpected_flag": True})

        with self.assertRaises(ValidationError):
            validate_tool_Input("search_posts", self.schemas["search_posts"], {})

        with self.assertRaises(ValidationError):
            validate_tool_Input("list_posts", self.schemas["list_posts"], {"max_results": 0})

        with self.assertRaises(ValidationError):
            validate_tool_Input("list_posts", self.schemas["list_posts"], {"max_results": 100})

        with self.assertRaises(ValidationError):
            validate_tool_Input("list_posts", self.schemas["list_posts"], {"status": "archived"})


class _BaseMockedServerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.tok_path = self.data_dir / "token.json"
        secure_write_file(
            self.tok_path,
            json.dumps({
                "access_token": "valid-access-token",
                "refresh_token": "valid-refresh-token",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "cid.apps.googleusercontent.com",
                "client_secret": "csecret",
                "expires_at": 4102444800,  # Year 2100
            }),
        )
        self.base_env = {
            "BLOGGER_DATA_DIR": str(self.data_dir),
            "BLOGGER_BLOG_ID": "999888777",
            "BLOGGER_TOKEN_PATH": str(self.tok_path),
            "BLOGGER_BLOG_ALIASES": '{"main":"999888777","docs":"111222333"}',
            "IMAGE_GITHUB_REPO": "",
            "IMAGE_GITHUB_TOKEN": "",
            "GITHUB_REPO": "",
            "GITHUB_TOKEN": "",
            "IMGBB_API_KEY": "",
            "BLOGGER_BACKUP_ROOT": "",
        }
        self.env_patcher = mock.patch.dict(os.environ, self.base_env, clear=False)
        self.env_patcher.start()
        self.srv = BloggerMCPServer(max_retries=2, base_delay=0.001, sleep_fn=lambda _: None)

    def tearDown(self):
        self.env_patcher.stop()
        self.tmp.cleanup()

    def _call(self, name: str, arguments: dict | None = None) -> tuple[str, bool]:
        resp = self.srv.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        })
        assert resp is not None
        res = resp["result"]
        return res["content"][0]["text"], bool(res.get("isError"))


class TestSafetyGuardrailsAndBloggerTools(_BaseMockedServerTestCase):
    @mock.patch("urllib.request.urlopen")
    def test_create_post_defaults_to_draft_and_dry_run_makes_zero_network_calls(self, mock_urlopen):
        txt, is_err = self._call("create_post", {"title": "Draft Title", "html_content": "<p>Safe</p>", "dry_run": True})
        self.assertFalse(is_err)
        preview = json.loads(txt)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["effective_status"], "DRAFT")
        mock_urlopen.assert_not_called()

        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"id": "101", "status": "DRAFT", "title": "Draft Title", "content": "<p>Safe</p>"}),
        )
        txt2, is_err2 = self._call("create_post", {"title": "Draft Title", "html_content": "<p>Safe</p>"})
        self.assertFalse(is_err2)
        called_req = mock_urlopen.call_args[0][0]
        self.assertIn("isDraft=true", called_req.full_url)
        self.assertEqual(json.loads(txt2)["status"], "DRAFT")

    @mock.patch("urllib.request.urlopen")
    def test_delete_post_and_delete_page_require_explicit_confirm(self, mock_urlopen):
        txt, is_err = self._call("delete_post", {"post_id": "555"})
        self.assertTrue(is_err)
        self.assertIn("confirm: true", txt)
        mock_urlopen.assert_not_called()

        txt_pg, is_err_pg = self._call("delete_page", {"page_id": "777"})
        self.assertTrue(is_err_pg)
        self.assertIn("confirm: true", txt_pg)
        mock_urlopen.assert_not_called()

        dry_txt, dry_err = self._call("delete_post", {"post_id": "555", "dry_run": True})
        self.assertFalse(dry_err)
        self.assertTrue(json.loads(dry_txt)["dry_run"])
        mock_urlopen.assert_not_called()

        mock_urlopen.return_value = _FakeHTTPResponse(204, "")
        del_txt, del_err = self._call("delete_post", {"post_id": "555", "confirm": True, "use_trash": True})
        self.assertFalse(del_err)
        self.assertTrue(json.loads(del_txt)["deleted"])
        req = mock_urlopen.call_args[0][0]
        self.assertEqual(req.get_method(), "DELETE")
        self.assertIn("useTrash=true", req.full_url)

    @mock.patch("urllib.request.urlopen")
    def test_update_post_sends_safe_partial_patch_only(self, mock_urlopen):
        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"id": "202", "status": "LIVE", "title": "Original", "labels": ["AutoCAD", "SEO"]}),
        )
        txt, is_err = self._call("update_post", {"post_id": "202", "labels": ["AutoCAD", "SEO"]})
        self.assertFalse(is_err)
        req = mock_urlopen.call_args[0][0]
        self.assertEqual(req.get_method(), "PATCH")
        sent_payload = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent_payload, {"labels": ["AutoCAD", "SEO"]})
        self.assertNotIn("title", sent_payload)
        self.assertNotIn("content", sent_payload)
        self.assertEqual(json.loads(txt)["labels"], ["AutoCAD", "SEO"])

    @mock.patch("urllib.request.urlopen")
    def test_discovery_posts_pages_labels_and_comments_tools(self, mock_urlopen):
        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"items": [{"id": "999888777", "name": "Engineering Hub", "url": "https://example.com", "posts": {"totalItems": 12}, "pages": {"totalItems": 3}}]}),
        )
        t_blogs, e1 = self._call("list_blogs")
        self.assertFalse(e1)
        self.assertEqual(json.loads(t_blogs)["blogs"][0]["posts_count"], 12)

        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"id": "999888777", "name": "Engineering Hub", "posts": {"totalItems": 12}, "pages": {"totalItems": 3}}),
        )
        t_info, e2 = self._call("get_blog_info")
        self.assertFalse(e2)
        self.assertEqual(json.loads(t_info)["name"], "Engineering Hub")

        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({
                "items": [{"id": "1", "status": "LIVE", "title": "CAD Guide", "content": "<p>Clean CAD workflow</p>", "labels": ["CAD", "Guide"]}],
                "nextPageToken": "tok_page_2",
            }),
        )
        t_posts, e3 = self._call("list_posts", {"status": "live", "max_results": 5})
        self.assertFalse(e3)
        p_data = json.loads(t_posts)
        self.assertEqual(p_data["next_page_token"], "tok_page_2")
        self.assertNotIn("html_content", p_data["posts"][0])
        self.assertIn("Clean CAD workflow", p_data["posts"][0]["excerpt"])

        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({
                "items": [
                    {"id": "1", "labels": ["AutoCAD", "Engineering"]},
                    {"id": "2", "labels": ["AutoCAD", "Math"]},
                ]
            }),
        )
        t_labels, e4 = self._call("list_labels")
        self.assertFalse(e4)
        lb_data = json.loads(t_labels)
        self.assertEqual(lb_data["labels"][0], {"label": "AutoCAD", "post_count": 2})

        mock_urlopen.return_value = _FakeHTTPResponse(200, json.dumps({"id": "p1", "status": "DRAFT", "title": "About"}))
        t_cpage, e5 = self._call("create_page", {"title": "About", "html_content": "<p>About us</p>"})
        self.assertFalse(e5)
        self.assertIn("isDraft=true", mock_urlopen.call_args[0][0].full_url)
        self.assertEqual(json.loads(t_cpage)["title"], "About")

        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"items": [{"id": "c1", "status": "LIVE", "author": {"displayName": "Reader"}, "content": "Great tutorial!"}]}),
        )
        t_comm, e6 = self._call("list_comments", {"post_id": "1"})
        self.assertFalse(e6)
        self.assertEqual(json.loads(t_comm)["comments"][0]["author"], "Reader")

    @mock.patch("urllib.request.urlopen")
    def test_transparent_401_token_refresh_and_429_503_retry(self, mock_urlopen):
        mock_urlopen.side_effect = [
            _make_http_error(401, json.dumps({"error": {"code": 401, "message": "Invalid Credentials"}})),
            _FakeHTTPResponse(200, json.dumps({"access_token": "refreshed-token-xyz", "expires_in": 3600})),
            _make_http_error(429, json.dumps({"error": {"code": 429, "message": "Rate Limit"}}), {"Retry-After": "0"}),
            _make_http_error(503, json.dumps({"error": {"code": 503, "message": "Backend Error"}})),
            _FakeHTTPResponse(200, json.dumps({"id": "999888777", "name": "Recovered Blog"})),
        ]

        stderr_buf = io.StringIO()
        with mock.patch("sys.stderr", stderr_buf):
            txt, is_err = self._call("get_blog_info")

        self.assertFalse(is_err, f"Expected recovery, got error: {txt}")
        self.assertEqual(json.loads(txt)["name"], "Recovered Blog")
        self.assertEqual(mock_urlopen.call_count, 5)
        saved_tok = json.loads(self.tok_path.read_text(encoding="utf-8"))
        self.assertEqual(saved_tok["access_token"], "refreshed-token-xyz")
        self.assertIn("401", stderr_buf.getvalue())
        self.assertIn("429", stderr_buf.getvalue())

    def test_actionable_google_error_messages(self):
        msg_disabled = format_google_api_error(
            403,
            json.dumps({"error": {"message": "Blogger API has not been used in project 123", "errors": [{"reason": "accessNotConfigured"}]}}),
        )
        self.assertIn("console.cloud.google.com/apis/library/blogger.googleapis.com", msg_disabled)

        msg_grant = format_google_api_error(400, json.dumps({"error": "invalid_grant", "error_description": "Token expired"}))
        self.assertIn("msa-blogger-mcp auth", msg_grant)

        msg_404 = format_google_api_error(404, json.dumps({"error": {"code": 404, "message": "Not Found"}}), context="Get blog info")
        self.assertIn("list_blogs", msg_404)


class TestContentEngineeringAndImageBridge(_BaseMockedServerTestCase):
    def test_markdown_to_blogger_html_and_html_sanitization(self):
        md = (
            "## Layer Setup\n\n"
            "### Layer Setup\n\n"
            "Configure **bold** and `LTSCALE` safely. [Docs](https://example.com) and [Bad](javascript:alert(1)).\n\n"
            "| Layer | Weight |\n"
            "| :--- | ---: |\n"
            "| A-WALL | 0.50 mm |\n\n"
            "```python\n"
            "x = '<script>alert(1)</script>'\n"
            "```\n\n"
            "<script>evil()</script>\n"
        )
        rendered = markdown_to_blogger_html(md)
        # Heading TOC IDs with deterministic deduplication
        self.assertIn('<h2 id="layer-setup">Layer Setup</h2>', rendered)
        self.assertIn('<h3 id="layer-setup-2">Layer Setup</h3>', rendered)
        # Responsive horizontal scroll table wrapper
        self.assertIn('class="msa-table-scroll"', rendered)
        self.assertIn("overflow-x:auto", rendered)
        self.assertIn("A-WALL", rendered)
        # Fenced code block escapes <script>
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", rendered)
        # Embedded <script> and javascript: link stripped
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("javascript:", rendered)

        # Direct HTML sanitizer closes unclosed tags and strips event handlers / iframes
        dirty_html = (
            '<div class="wrap" onclick="steal()"><p>Unclosed paragraph'
            '<a href="javascript:void(0)">Click</a>'
            '<iframe src="https://evil.test"></iframe>'
            '<style>.wrap p { color: #111; }</style>'
        )
        clean_html = sanitize_blogger_html(dirty_html)
        self.assertNotIn("onclick", clean_html)
        self.assertNotIn("javascript:", clean_html)
        self.assertNotIn("<iframe", clean_html)
        self.assertIn(".wrap p { color: #111; }", clean_html)
        self.assertTrue(clean_html.endswith("</div>"))

    @mock.patch("urllib.request.urlopen")
    def test_create_update_and_preview_with_markdown_pipeline(self, mock_urlopen):
        # 1. preview_formatted_html works offline with SEO audit
        prev_txt, prev_err = self._call(
            "preview_formatted_html",
            {"content": "## Clean Section\n\nHello **world** with ![Diagram](https://example.com/a.png).", "contentFormat": "markdown"},
        )
        self.assertFalse(prev_err)
        prev_obj = json.loads(prev_txt)
        self.assertIn('<h2 id="clean-section">Clean Section</h2>', prev_obj["html_content"])
        self.assertTrue(prev_obj["seo_audit"]["passed"])
        mock_urlopen.assert_not_called()

        # 2. create_post with contentFormat="markdown" converts Markdown before POST
        mock_urlopen.return_value = _FakeHTTPResponse(
            200, json.dumps({"id": "303", "status": "DRAFT", "title": "MD Post"})
        )
        _, c_err = self._call(
            "create_post",
            {
                "title": "MD Post",
                "html_content": "## Intro\n\n| Col1 | Col2 |\n| --- | --- |\n| 1 | 2 |",
                "contentFormat": "markdown",
            },
        )
        self.assertFalse(c_err)
        sent_create = json.loads(mock_urlopen.call_args[0][0].data.decode("utf-8"))
        self.assertIn('<h2 id="intro">Intro</h2>', sent_create["content"])
        self.assertIn("msa-table-scroll", sent_create["content"])

        # 3. update_post with content_format="markdown" converts Markdown before PATCH
        mock_urlopen.return_value = _FakeHTTPResponse(
            200, json.dumps({"id": "303", "status": "DRAFT", "title": "MD Post"})
        )
        _, u_err = self._call(
            "update_post",
            {"post_id": "303", "html_content": "## Updated Heading\n\nSafe text.", "content_format": "markdown"},
        )
        self.assertFalse(u_err)
        sent_patch = json.loads(mock_urlopen.call_args[0][0].data.decode("utf-8"))
        self.assertIn('<h2 id="updated-heading">Updated Heading</h2>', sent_patch["content"])

    @mock.patch("urllib.request.urlopen")
    def test_audit_post_html_seo_and_css_scoping_rules(self, mock_urlopen):
        flawed_html = (
            "<style>p { font-size: 18px; } li { margin: 4px; } .safe-scope h2 { color: navy; }</style>"
            "<h1>First H1</h1><h1>Second H1</h1>"
            "<h4>Skipped From H1 to H4</h4>"
            '<img src="http://insecure.example.com/pic.png" />'
            '<a href="http://insecure.example.com/page">Old Link</a>'
            '<a href=""></a>'
            "<p>Word one two three four five.</p>"
        )
        report = audit_post_html_content(flawed_html, title="Test Audit", custom_meta_data="x" * 160)
        self.assertFalse(report["passed"])
        rules = {w["rule"] for w in report["warnings"]}
        self.assertIn("multiple_h1", rules)
        self.assertIn("skipped_heading_level", rules)
        self.assertIn("missing_img_alt", rules)
        self.assertIn("insecure_http_image", rules)
        self.assertIn("insecure_http_link", rules)
        self.assertIn("empty_anchor_tag", rules)
        self.assertIn("unscoped_inline_style", rules)
        self.assertIn("meta_summary_too_long", rules)
        self.assertGreater(report["metrics"]["word_count"], 5)
        self.assertEqual(report["metrics"]["estimated_reading_time_minutes"], 1)

        # Scoped CSS + clean H2/H3 + alt + https passes 100%
        clean_post_html = (
            "<style>.msa-guide-wrap p { line-height: 1.7; }</style>"
            '<div class="msa-guide-wrap">'
            "<h2>Step 1</h2><h3>Details</h3>"
            '<img src="https://cdn.example.com/diagram.svg" alt="Vector architecture diagram" />'
            '<a href="https://www.example.com/guide">Read guide</a>'
            "<p>Clear technical writing with zero theme conflicts.</p>"
            "</div>"
        )
        clean_rep = audit_post_html_content(clean_post_html, custom_meta_data="A" * 145)
        self.assertTrue(clean_rep["passed"])
        self.assertEqual(clean_rep["seo_health_score"], 100)

        # Tool call via post_id fetches post from Blogger API
        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"id": "901", "title": "Fetched Post", "content": clean_post_html}),
        )
        t_aud, e_aud = self._call("audit_post_html", {"post_id": "901"})
        self.assertFalse(e_aud)
        aud_json = json.loads(t_aud)
        self.assertEqual(aud_json["post_id"], "901")
        self.assertTrue(aud_json["passed"])

    @mock.patch("urllib.request.urlopen")
    def test_upload_image_asset_unconfigured_github_and_imgbb_providers(self, mock_urlopen):
        img_file = self.data_dir / "chart.png"
        img_file.write_bytes(_make_minimal_png(extra_text=b"PrivateAuthor"))

        # 1. Unconfigured -> helpful setup message, zero crashes, zero network calls
        msg_unconf, err_unconf = self._call("upload_image_asset", {"image_path": str(img_file)})
        self.assertTrue(err_unconf)
        self.assertIn("IMAGE_GITHUB_REPO", msg_unconf)
        self.assertIn("IMGBB_API_KEY", msg_unconf)
        mock_urlopen.assert_not_called()

        # 2. Provider A: GitHub + jsDelivr CDN (auto-selected when IMAGE_GITHUB_* set)
        with mock.patch.dict(
            os.environ,
            {
                "IMAGE_GITHUB_REPO": "octocat/blog-cdn",
                "IMAGE_GITHUB_TOKEN": "test_token_placeholder",
                "IMAGE_GITHUB_BRANCH": "assets",
            },
        ):
            mock_urlopen.return_value = _FakeHTTPResponse(201, json.dumps({"content": {"path": "images/chart.png"}}))
            gh_txt, gh_err = self._call(
                "upload_image_asset",
                {"image_path": str(img_file), "alt_text": "Performance chart"},
            )
            self.assertFalse(gh_err, gh_txt)
            gh_res = json.loads(gh_txt)
            self.assertEqual(gh_res["provider"], "github_jsdelivr")
            self.assertIn("https://cdn.jsdelivr.net/gh/octocat/blog-cdn@assets/images/", gh_res["url"])
            self.assertIn('alt="Performance chart"', gh_res["html_snippet"])
            # Verify metadata was stripped before upload
            put_req = mock_urlopen.call_args[0][0]
            uploaded_b64 = json.loads(put_req.data.decode("utf-8"))["content"]
            self.assertNotIn(b"PrivateAuthor", base64.b64decode(uploaded_b64))

        # 3. Provider B: ImgBB API (via base64 input)
        with mock.patch.dict(os.environ, {"IMGBB_API_KEY": "fake_imgbb_key"}):
            mock_urlopen.return_value = _FakeHTTPResponse(
                200,
                json.dumps({
                    "data": {
                        "url": "https://i.ibb.co/xyz123/chart.png",
                        "display_url": "https://i.ibb.co/xyz123/chart.png",
                        "width": 1200,
                        "height": 675,
                    },
                    "success": True,
                }),
            )
            b64_png = base64.b64encode(_make_minimal_png()).decode("utf-8")
            ib_txt, ib_err = self._call(
                "upload_image_asset",
                {"image_base64": b64_png, "filename": "cover.png", "provider": "imgbb", "alt_text": "Cover"},
            )
            self.assertFalse(ib_err, ib_txt)
            ib_res = json.loads(ib_txt)
            self.assertEqual(ib_res["provider"], "imgbb")
            self.assertEqual(ib_res["url"], "https://i.ibb.co/xyz123/chart.png")
            self.assertEqual(ib_res["width"], 1200)

            # SVG rejected cleanly on ImgBB with actionable advice
            svg_b64 = base64.b64encode(b'<svg viewBox="0 0 10 10"><rect/></svg>').decode("utf-8")
            svg_txt, svg_err = self._call(
                "upload_image_asset", {"image_base64": svg_b64, "filename": "vec.svg", "provider": "imgbb"}
            )
            self.assertTrue(svg_err)
            self.assertIn("raster images", svg_txt)


class TestMCPResourcesAndPrompts(_BaseMockedServerTestCase):
    @mock.patch("urllib.request.urlopen")
    def test_resources_list_templates_and_read_endpoints(self, mock_urlopen):
        # 1. initialize advertises tools, resources & prompts
        init_resp = self.srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert init_resp is not None
        caps = init_resp["result"]["capabilities"]
        self.assertIn("tools", caps)
        self.assertIn("resources", caps)
        self.assertIn("prompts", caps)

        # 2. resources/list & resources/templates/list
        r_list = self.srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "resources/list"})
        assert r_list is not None
        uris = {r["uri"] for r in r_list["result"]["resources"]}
        self.assertIn("blogger://memory", uris)
        self.assertIn("blogger://blogs", uris)
        self.assertIn("blogger://blog/docs/recent-posts", uris)
        self.assertIn("blogger://blog/docs/labels", uris)

        rt_list = self.srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 3, "method": "resources/templates/list"})
        assert rt_list is not None
        tpls = {t["uriTemplate"] for t in rt_list["result"]["resourceTemplates"]}
        self.assertIn("blogger://blog/{blogId}/recent-posts", tpls)
        self.assertIn("blogger://blog/{blogId}/labels", tpls)

        # 3. resources/read -> blogger://blogs
        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"items": [{"id": "111222333", "name": "Docs Blog", "url": "https://docs.example.com", "posts": {"totalItems": 7}}]}),
        )
        read_blogs = self.srv.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "resources/read",
            "params": {"uri": "blogger://blogs"},
        })
        assert read_blogs is not None
        blogs_data = json.loads(read_blogs["result"]["contents"][0]["text"])
        self.assertEqual(blogs_data["blogs"][0]["id"], "111222333")
        self.assertEqual(blogs_data["configured_aliases"]["docs"], "111222333")

        # 4. resources/read -> blogger://blog/docs/recent-posts (resolves 'docs' alias -> 111222333)
        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"items": [{"id": "p10", "title": "API Intro", "status": "LIVE", "labels": ["API"], "url": "https://docs.example.com/1", "updated": "2026-12-01"}]}),
        )
        read_recent = self.srv.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "resources/read",
            "params": {"uri": "blogger://blog/docs/recent-posts"},
        })
        assert read_recent is not None
        self.assertIn("/blogs/111222333/posts", mock_urlopen.call_args[0][0].full_url)
        recent_data = json.loads(read_recent["result"]["contents"][0]["text"])
        self.assertEqual(recent_data["blog_id"], "111222333")
        self.assertEqual(recent_data["posts"][0]["title"], "API Intro")

        # 5. resources/read -> blogger://blog/docs/labels
        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"items": [{"id": "1", "labels": ["CAD", "BIM"]}, {"id": "2", "labels": ["CAD"]}]}),
        )
        read_labels = self.srv.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "resources/read",
            "params": {"uri": "blogger://blog/docs/labels"},
        })
        assert read_labels is not None
        labels_data = json.loads(read_labels["result"]["contents"][0]["text"])
        self.assertEqual(labels_data["labels"][0], {"label": "CAD", "post_count": 2})

        # 6. Unknown URI returns -32602 JSON-RPC error
        bad_res = self.srv.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 7,
            "method": "resources/read",
            "params": {"uri": "blogger://unknown/thing"},
        })
        assert bad_res is not None
        self.assertEqual(bad_res["error"]["code"], -32602)

    def test_prompts_list_and_get_workflows(self):
        p_list = self.srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 10, "method": "prompts/list"})
        assert p_list is not None
        names = {p["name"] for p in p_list["result"]["prompts"]}
        self.assertEqual(names, {"draft_seo_article", "audit_and_optimize_post", "content_gap_planner"})

        p1 = self.srv.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 11,
            "method": "prompts/get",
            "params": {
                "name": "draft_seo_article",
                "arguments": {"topic": "AutoCAD Dynamic Blocks", "target_audience": "structural drafters", "language": "English"},
            },
        })
        assert p1 is not None
        msg1 = p1["result"]["messages"][0]["content"]["text"]
        self.assertIn("AutoCAD Dynamic Blocks", msg1)
        self.assertIn("is_draft=True", msg1)
        self.assertIn("audit_post_html", msg1)

        p2 = self.srv.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 12,
            "method": "prompts/get",
            "params": {"name": "audit_and_optimize_post", "arguments": {"post_id": "445566"}},
        })
        assert p2 is not None
        self.assertIn("445566", p2["result"]["messages"][0]["content"]["text"])

        p3 = self.srv.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 13,
            "method": "prompts/get",
            "params": {"name": "content_gap_planner", "arguments": {"blog_id": "docs"}},
        })
        assert p3 is not None
        self.assertIn("blog_id='docs'", p3["result"]["messages"][0]["content"]["text"])

        # Missing required prompt argument returns -32602 error
        missing_arg = self.srv.handle_jsonrpc({
            "jsonrpc": "2.0",
            "id": 14,
            "method": "prompts/get",
            "params": {"name": "draft_seo_article", "arguments": {"topic": "Only Topic"}},
        })
        assert missing_arg is not None
        self.assertEqual(missing_arg["error"]["code"], -32602)


class TestAliasesBackupsAndBulkOps(_BaseMockedServerTestCase):
    @mock.patch("urllib.request.urlopen")
    def test_multi_blog_alias_resolution_and_unknown_alias_guard(self, mock_urlopen):
        mock_urlopen.return_value = _FakeHTTPResponse(200, json.dumps({"id": "111222333", "name": "Docs Portal"}))
        txt, is_err = self._call("get_blog_info", {"blog_id": "docs"})
        self.assertFalse(is_err)
        self.assertIn("/blogs/111222333", mock_urlopen.call_args[0][0].full_url)
        self.assertEqual(json.loads(txt)["blog_id"], "111222333")

        # Unknown non-numeric alias fails safely without calling network
        mock_urlopen.reset_mock()
        bad_txt, bad_err = self._call("get_blog_info", {"blog_id": "nonexistent_alias"})
        self.assertTrue(bad_err)
        self.assertIn("Unknown blog alias", bad_txt)
        mock_urlopen.assert_not_called()

    def test_path_traversal_protection_on_backup_dirs(self):
        with self.assertRaises(PathSecurityError):
            safe_resolve_output_dir("../escape-folder")
        with self.assertRaises(PathSecurityError):
            safe_resolve_output_dir("/etc/blogger-evil")
        with self.assertRaises(PathSecurityError):
            safe_resolve_output_dir("bad\x00path")

        # Enforces BLOGGER_BACKUP_ROOT containment
        allowed = self.data_dir / "allowed_backups"
        allowed.mkdir()
        outside = self.data_dir / "outside_dir"
        with self.assertRaises(PathSecurityError):
            safe_resolve_output_dir(str(outside), allowed_root=str(allowed))

        valid_sub = safe_resolve_output_dir("december", allowed_root=str(allowed))
        self.assertEqual(valid_sub, (allowed / "december").resolve())

        # Tool-level rejection
        t_err, is_err = self._call("backup_blog", {"output_dir": "../../etc/passwd"})
        self.assertTrue(is_err)
        self.assertIn("Security Error", t_err)

    @mock.patch("urllib.request.urlopen")
    def test_export_post_to_markdown_and_paginated_backup_blog(self, mock_urlopen):
        sample_post = {
            "id": "778899",
            "status": "LIVE",
            "title": "AutoCAD Scale Guide",
            "published": "2026-12-05T10:00:00+06:00",
            "updated": "2026-12-05T11:00:00+06:00",
            "url": "https://blog.example.com/2026/12/autocad-scale-guide.html",
            "labels": ["AutoCAD", "Engineering"],
            "content": '<h2>Viewport Scale</h2><p>Set <strong>1:100</strong> in <a href="https://blog.example.com">CAD</a>.</p><pre><code class="language-lisp">(command "ZOOM")</code></pre>',
        }

        # Direct html_to_markdown round-trip check
        md_only = html_to_markdown(sample_post["content"])
        self.assertIn("## Viewport Scale", md_only)
        self.assertIn("**1:100**", md_only)
        self.assertIn("```lisp", md_only)

        # 1. export_post_to_markdown to disk
        export_dir = self.data_dir / "single_export"
        mock_urlopen.return_value = _FakeHTTPResponse(200, json.dumps(sample_post))
        exp_txt, exp_err = self._call(
            "export_post_to_markdown", {"blog_id": "docs", "post_id": "778899", "output_dir": str(export_dir)}
        )
        self.assertFalse(exp_err, exp_txt)
        exp_info = json.loads(exp_txt)
        saved_md = Path(exp_info["saved_path"]).read_text(encoding="utf-8")
        self.assertTrue(saved_md.startswith("---\n"))
        self.assertIn('title: "AutoCAD Scale Guide"', saved_md)
        self.assertIn('post_id: "778899"', saved_md)
        self.assertIn('blog_id: "111222333"', saved_md)
        self.assertIn('labels: ["AutoCAD", "Engineering"]', saved_md)
        self.assertIn("## Viewport Scale", saved_md)

        # 2. backup_blog paginates across nextPageToken and writes backup-index.json
        backup_dir = self.data_dir / "full_backup"
        page1 = {"items": [sample_post], "nextPageToken": "page_2_tok"}
        page2 = {
            "items": [{
                "id": "778900",
                "status": "DRAFT",
                "title": "Second Post",
                "published": "",
                "labels": ["Drafts"],
                "content": "<p>Draft body</p>",
            }]
        }
        mock_urlopen.side_effect = [
            _FakeHTTPResponse(200, json.dumps(page1)),
            _FakeHTTPResponse(200, json.dumps(page2)),
        ]
        bk_txt, bk_err = self._call(
            "backup_blog", {"blog_id": "main", "output_dir": str(backup_dir), "format": "markdown"}
        )
        self.assertFalse(bk_err, bk_txt)
        bk_res = json.loads(bk_txt)
        self.assertEqual(bk_res["total_posts_exported"], 2)
        manifest = json.loads((backup_dir / "backup-index.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["total_posts"], 2)
        self.assertEqual(len(list(backup_dir.glob("*.md"))), 2)

    @mock.patch("urllib.request.urlopen")
    def test_bulk_manage_labels_and_bulk_find_replace_enforce_dry_run_first(self, mock_urlopen):
        posts_payload = {
            "items": [
                {
                    "id": "p1",
                    "title": "Post One",
                    "status": "LIVE",
                    "labels": ["OldTag", "CAD"],
                    "content": '<p>Visit <a href="http://legacy.example.com/doc">doc</a></p>',
                },
                {
                    "id": "p2",
                    "title": "Post Two",
                    "status": "DRAFT",
                    "labels": ["CAD", "NewTag"],
                    "content": "<p>No legacy link here.</p>",
                },
            ]
        }

        # 1. bulk_manage_labels default dry_run=True -> 1 GET, 0 PATCH
        mock_urlopen.return_value = _FakeHTTPResponse(200, json.dumps(posts_payload))
        lb_dry_txt, lb_dry_err = self._call(
            "bulk_manage_labels", {"add_labels": ["NewTag"], "remove_labels": ["OldTag"]}
        )
        self.assertFalse(lb_dry_err)
        lb_dry = json.loads(lb_dry_txt)
        self.assertTrue(lb_dry["dry_run"])
        self.assertEqual(lb_dry["posts_matching_change"], 1)
        self.assertEqual(lb_dry["items"][0]["after_labels"], ["CAD", "NewTag"])
        self.assertEqual(mock_urlopen.call_count, 1)  # Strictly GET only!

        # Apply with dry_run=False -> 1 GET + 1 PATCH
        mock_urlopen.reset_mock()
        mock_urlopen.side_effect = [
            _FakeHTTPResponse(200, json.dumps(posts_payload)),
            _FakeHTTPResponse(200, json.dumps({"id": "p1", "labels": ["CAD", "NewTag"]})),
        ]
        lb_apply_txt, lb_apply_err = self._call(
            "bulk_manage_labels", {"add_labels": ["NewTag"], "remove_labels": ["OldTag"], "dry_run": False}
        )
        self.assertFalse(lb_apply_err)
        self.assertEqual(json.loads(lb_apply_txt)["applied_ok"], 1)
        self.assertEqual(mock_urlopen.call_count, 2)
        self.assertEqual(mock_urlopen.call_args[0][0].get_method(), "PATCH")

        # 2. bulk_find_replace default dry_run=True -> previews snippet diff, 0 PATCH calls
        mock_urlopen.reset_mock()
        mock_urlopen.side_effect = None
        mock_urlopen.return_value = _FakeHTTPResponse(200, json.dumps(posts_payload))
        fr_dry_txt, fr_dry_err = self._call(
            "bulk_find_replace",
            {"find": "http://legacy.example.com", "replace": "https://modern.example.com"},
        )
        self.assertFalse(fr_dry_err)
        fr_dry = json.loads(fr_dry_txt)
        self.assertTrue(fr_dry["dry_run"])
        self.assertEqual(fr_dry["posts_with_matches"], 1)
        self.assertIn("https://modern.example.com", fr_dry["items"][0]["sample_diffs"][0]["after"])
        self.assertEqual(mock_urlopen.call_count, 1)

        # Apply regex replacement with dry_run=False
        mock_urlopen.reset_mock()
        mock_urlopen.side_effect = [
            _FakeHTTPResponse(200, json.dumps(posts_payload)),
            _FakeHTTPResponse(200, json.dumps({"id": "p1"})),
        ]
        fr_app_txt, fr_app_err = self._call(
            "bulk_find_replace",
            {
                "find": r"http://legacy\.example\.com/([a-z]+)",
                "replace": r"https://modern.example.com/\1",
                "is_regex": True,
                "dry_run": False,
            },
        )
        self.assertFalse(fr_app_err)
        self.assertEqual(json.loads(fr_app_txt)["applied_ok"], 1)
        patched_html = json.loads(mock_urlopen.call_args[0][0].data.decode("utf-8"))["content"]
        self.assertIn("https://modern.example.com/doc", patched_html)


class TestMediaSanitizationStdioAndStreamableHTTP(unittest.TestCase):
    def test_png_metadata_stripping_and_svg_cleaning(self):
        raw_png = _make_minimal_png(extra_text=b"SecretName")
        cleaned_png = strip_image_metadata(raw_png)
        self.assertNotIn(b"SecretName", cleaned_png)
        self.assertNotIn(b"eXIf", cleaned_png)
        self.assertIn(b"IHDR", cleaned_png)
        self.assertIn(b"IDAT", cleaned_png)

        cleaned_svg = clean_svg_code("<!-- secret --><svg viewBox='0 0 10 10'><metadata>author</metadata><rect/></svg>")
        self.assertNotIn("secret", cleaned_svg)
        self.assertNotIn("<metadata>", cleaned_svg)
        self.assertIn('xmlns="http://www.w3.org/2000/svg"', cleaned_svg)

    def test_oauth_code_extraction_from_redirect_url(self):
        code = _extract_code_from_input("http://127.0.0.1:54321/?state=xyz&code=4/0AVGzR1_testCode&scope=https://www.googleapis.com/auth/blogger")
        self.assertEqual(code, "4/0AVGzR1_testCode")
        self.assertEqual(_extract_code_from_input("raw-code-123"), "raw-code-123")

    def test_subprocess_stdio_pure_jsonrpc_framing_and_cli_auth_help(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["PYTHONPATH"] = str(SRC_DIR)
            env["BLOGGER_DATA_DIR"] = tmp
            env["BLOGGER_BLOG_ID"] = "123456"

            auth_help = subprocess.run(
                [sys.executable, "-m", "msa_blogger_mcp", "auth", "--help"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(auth_help.returncode, 0)
            self.assertIn("--manual", auth_help.stdout)

            rpc_lines = [
                "not-json-line-that-must-only-log-to-stderr",
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                json.dumps({
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "create_post", "arguments": {"title": "Test", "html_content": "<p>Hi</p>", "dry_run": True}},
                }),
            ]
            proc = subprocess.run(
                [sys.executable, "-m", "msa_blogger_mcp"],
                env=env,
                input="\n".join(rpc_lines) + "\n",
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0)
            stdout_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            self.assertEqual(len(stdout_lines), 3)
            parsed = [json.loads(ln) for ln in stdout_lines]
            self.assertEqual(parsed[0]["result"]["serverInfo"]["version"], __version__)
            self.assertEqual(len(parsed[1]["result"]["tools"]), 36)
            dry_preview = json.loads(parsed[2]["result"]["content"][0]["text"])
            self.assertTrue(dry_preview["dry_run"])
            self.assertIn("Ignored malformed JSON-RPC", proc.stderr)

    def test_streamable_http_transport_and_bearer_auth_guard(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["PYTHONPATH"] = str(SRC_DIR)
            env["BLOGGER_DATA_DIR"] = tmp
            env["BLOGGER_BLOG_ID"] = "123456"
            env["MCP_HTTP_AUTH_TOKEN"] = "local-test-secret-token"

            proc = subprocess.Popen(
                [sys.executable, "-m", "msa_blogger_mcp", "--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                base_url = f"http://127.0.0.1:{port}"
                health_data = None
                auth_headers = {"Authorization": "Bearer local-test-secret-token"}
                for _ in range(40):
                    try:
                        h_req = urllib.request.Request(f"{base_url}/health", headers=auth_headers)
                        with urllib.request.urlopen(h_req, timeout=2) as resp:
                            health_data = json.loads(resp.read().decode("utf-8"))
                            break
                    except Exception:
                        time.sleep(0.1)

                self.assertIsNotNone(health_data, "Streamable HTTP server did not become healthy in time")
                assert health_data is not None
                self.assertEqual(health_data["version"], __version__)
                self.assertEqual(health_data["tools"], 36)
                self.assertEqual(health_data["prompts"], 3)

                # Unauthenticated GET /health must return 401
                with self.assertRaises(urllib.error.HTTPError) as ctx_h401:
                    urllib.request.urlopen(f"{base_url}/health", timeout=5)
                self.assertEqual(ctx_h401.exception.code, 401)
                ctx_h401.exception.close()

                # Unauthenticated POST /mcp must return 401
                unauth_req = urllib.request.Request(
                    f"{base_url}/mcp",
                    data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_401:
                    urllib.request.urlopen(unauth_req, timeout=5)
                self.assertEqual(ctx_401.exception.code, 401)
                ctx_401.exception.close()

                # Authenticated POST /mcp with Bearer token returns 200 + Mcp-Session-Id
                auth_req = urllib.request.Request(
                    f"{base_url}/mcp",
                    data=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "prompts/list"}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer local-test-secret-token",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(auth_req, timeout=5) as auth_resp:
                    self.assertEqual(auth_resp.status, 200)
                    self.assertTrue(auth_resp.headers.get("Mcp-Session-Id"))
                    rpc_out = json.loads(auth_resp.read().decode("utf-8"))
                    self.assertEqual(len(rpc_out["result"]["prompts"]), 3)
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
