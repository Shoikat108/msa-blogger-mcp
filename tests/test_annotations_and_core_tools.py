from __future__ import annotations

import base64
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from msa_blogger_mcp.config import secure_write_file  # noqa: E402
from msa_blogger_mcp.server import BloggerMCPServer  # noqa: E402


def _make_png_with_metadata() -> bytes:
    def chunk(ctype: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + ctype + payload + b"\x00\x00\x00\x00"

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", b"\x00" * 13)
        + chunk(b"tEXt", b"Author\x00SecretMetadata")
        + chunk(b"eXIf", b"MM\x00*")
        + chunk(b"IDAT", b"\x78\x9c\x03\x00\x00\x00\x00\x01")
        + chunk(b"IEND", b"")
    )


class _FakeResponse:
    def __init__(self, status: int, body: bytes | str, headers: dict[str, str] | None = None):
        self.status = status
        self._body = body.encode("utf-8") if isinstance(body, str) else body
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestAnnotationsAndCore12Tools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.tok_path = self.data_dir / "token.json"
        secure_write_file(
            self.tok_path,
            json.dumps({
                "access_token": "mock-access-token",
                "refresh_token": "mock-refresh-token",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "mock-client-id.apps.googleusercontent.com",
                "client_secret": "mock-client-secret",
                "expires_at": 4102444800,
            }),
        )
        self.env_patcher = mock.patch.dict(
            os.environ,
            {
                "BLOGGER_DATA_DIR": str(self.data_dir),
                "BLOGGER_BLOG_ID": "999888777",
                "BLOGGER_TOKEN_PATH": str(self.tok_path),
                "BLOGGER_BLOG_DOMAINS": "myblog.example.com,myblog.blogspot.com",
                "GITHUB_REPO": "octocat/mock-blog-images",
                "GITHUB_TOKEN": "mock_github_token_value",
                "GITHUB_BRANCH": "main",
                "IMAGE_GITHUB_REPO": "",
                "IMAGE_GITHUB_TOKEN": "",
                "IMAGE_GITHUB_BRANCH": "",
            },
            clear=False,
        )
        self.env_patcher.start()
        self.srv = BloggerMCPServer(max_retries=1, base_delay=0.001, sleep_fn=lambda _: None)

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

    def test_tool_annotations(self):
        resp = self.srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert resp is not None
        tools = resp["result"]["tools"]
        by_name = {t["name"]: t for t in tools}

        expected_core_12 = {
            "read_blog_memory": (True, False, True, False),
            "list_recent_posts": (True, False, True, True),
            "get_unshared_fb_posts": (True, False, True, True),
            "audit_fb_blogger_urls": (True, False, True, True),
            "append_blog_memory": (False, False, False, False),
            "update_blog_memory": (False, True, True, False),
            "create_blogger_post": (False, False, False, True),
            "schedule_blogger_post": (False, False, True, True),
            "download_image_for_fb": (False, False, True, True),
            "upload_image": (False, True, False, True),
            "upload_svg_diagram": (False, False, False, True),
            "mark_fb_shared": (False, True, True, False),
        }

        # Every declared tool across the server must carry all 4 strict bool MCP hints
        self.assertGreaterEqual(len(tools), 12)
        for tool in tools:
            name = tool["name"]
            ann = tool.get("annotations")
            self.assertIsInstance(ann, dict, f"Tool '{name}' is missing annotations dict")
            for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIn(key, ann, f"Tool '{name}' is missing annotation '{key}'")
                self.assertIs(type(ann[key]), bool, f"Tool '{name}' annotation '{key}' must be strictly bool")

        # Verify all 12 core tools exist and match real handler behavior
        for tool_name, expected_tuple in expected_core_12.items():
            self.assertIn(tool_name, by_name, f"Expected core tool '{tool_name}' missing from tools/list")
            ann = by_name[tool_name]["annotations"]
            actual_tuple = (
                ann["readOnlyHint"],
                ann["destructiveHint"],
                ann["idempotentHint"],
                ann["openWorldHint"],
            )
            self.assertEqual(actual_tuple, expected_tuple, f"Annotation mismatch for '{tool_name}'")

    @mock.patch("urllib.request.urlopen")
    def test_upload_image(self, mock_urlopen):
        # Missing file error
        err_txt, is_err = self._call("upload_image", {"image_path": str(self.data_dir / "missing.png")})
        self.assertTrue(is_err)
        self.assertIn("not found", err_txt)

        # Default preserves local file; deletion requires BOTH delete_local=True and confirm_delete=True
        local_img = self.data_dir / "diagram 01.png"
        local_img.write_bytes(_make_png_with_metadata())
        mock_urlopen.return_value = _FakeResponse(201, json.dumps({"content": {"path": "images/diagram-01.png"}}))

        out_default, err_default = self._call("upload_image", {"image_path": str(local_img)})
        self.assertFalse(err_default, out_default)
        self.assertIn("https://cdn.jsdelivr.net/gh/octocat/mock-blog-images@main/images/", out_default)
        self.assertTrue(local_img.exists())

        sent_payload = json.loads(mock_urlopen.call_args[0][0].data.decode("utf-8"))
        uploaded_bytes = base64.b64decode(sent_payload["content"])
        self.assertNotIn(b"SecretMetadata", uploaded_bytes)
        self.assertNotIn(b"eXIf", uploaded_bytes)

        # Explicit delete_local=True + confirm_delete=True deletes the local file
        out_del, err_del = self._call(
            "upload_image",
            {"image_path": str(local_img), "delete_local": True, "confirm_delete": True},
        )
        self.assertFalse(err_del, out_del)
        self.assertIn("deleted after upload", out_del)
        self.assertFalse(local_img.exists())

        # Keep local file when delete_local=False
        local_img2 = self.data_dir / "keep_me.png"
        local_img2.write_bytes(_make_png_with_metadata())
        out2, is_err2 = self._call("upload_image", {"image_path": str(local_img2), "delete_local": False})
        self.assertFalse(is_err2, out2)
        self.assertTrue(local_img2.exists())

    @mock.patch("urllib.request.urlopen")
    def test_upload_svg_diagram(self, mock_urlopen):
        # Reject invalid non-SVG input
        bad_txt, bad_err = self._call("upload_svg_diagram", {"svg_code": "<div>not an svg diagram</div>", "filename": "x.svg"})
        self.assertTrue(bad_err)
        self.assertIn("<svg>", bad_txt)

        # Clean comments & metadata and upload SVG
        mock_urlopen.return_value = _FakeResponse(201, json.dumps({"content": {"path": "images/arch.svg"}}))
        raw_svg = "<!-- private comment --><svg viewBox='0 0 100 100'><metadata>secret</metadata><rect width='10' height='10'/></svg>"
        out, is_err = self._call("upload_svg_diagram", {"svg_code": raw_svg, "filename": "arch"})
        self.assertFalse(is_err, out)
        self.assertIn("https://cdn.jsdelivr.net/gh/octocat/mock-blog-images@main/images/", out)
        self.assertTrue(out.endswith(".svg"))

        sent_b64 = json.loads(mock_urlopen.call_args[0][0].data.decode("utf-8"))["content"]
        decoded_svg = base64.b64decode(sent_b64).decode("utf-8")
        self.assertNotIn("private comment", decoded_svg)
        self.assertNotIn("<metadata>", decoded_svg)
        self.assertIn('xmlns="http://www.w3.org/2000/svg"', decoded_svg)

    def test_read_append_and_update_blog_memory(self):
        # 1. read_blog_memory when file does not exist yet
        init_txt, init_err = self._call("read_blog_memory")
        self.assertFalse(init_err)
        self.assertIn("does not exist yet", init_txt)

        # 2. append_blog_memory creates file and appends timestamped entries
        app1, err1 = self._call("append_blog_memory", {"entry": "Rule 1: Use clean H2 headings."})
        self.assertFalse(err1)
        self.assertIn("Appended memory entry", app1)

        app2, err2 = self._call("append_blog_memory", {"entry": "Rule 2: Keep descriptions under 150 chars."})
        self.assertFalse(err2)

        mem_txt, mem_err = self._call("read_blog_memory")
        self.assertFalse(mem_err)
        self.assertIn("Rule 1: Use clean H2 headings.", mem_txt)
        self.assertIn("Rule 2: Keep descriptions under 150 chars.", mem_txt)

        # 3. update_blog_memory replaces file content and writes .bak backup
        upd_txt, upd_err = self._call("update_blog_memory", {"content": "# Master Rules\nFresh replacement content."})
        self.assertFalse(upd_err)
        self.assertIn("backed up", upd_txt)

        replaced_txt, _ = self._call("read_blog_memory")
        self.assertIn("Fresh replacement content.", replaced_txt)
        self.assertNotIn("Rule 1:", replaced_txt)

        bak_file = self.data_dir / "BLOGGER_MEMORY.md.bak"
        self.assertTrue(bak_file.is_file())
        self.assertIn("Rule 1: Use clean H2 headings.", bak_file.read_text(encoding="utf-8"))

    @mock.patch("urllib.request.urlopen")
    def test_create_blogger_post(self, mock_urlopen):
        # 1. dry_run makes zero network calls
        dry_txt, dry_err = self._call(
            "create_blogger_post",
            {"title": "Preview Only", "html_content": "<p>Body</p>", "dry_run": True},
        )
        self.assertFalse(dry_err)
        self.assertTrue(json.loads(dry_txt)["dry_run"])
        mock_urlopen.assert_not_called()

        # 2. Draft creation without publish_date_iso
        mock_urlopen.return_value = _FakeResponse(200, json.dumps({"id": "5001", "status": "DRAFT"}))
        d_txt, d_err = self._call(
            "create_blogger_post",
            {"title": "Draft Guide", "html_content": "<p>Tutorial</p>", "labels": ["CAD"]},
        )
        self.assertFalse(d_err)
        self.assertIn("Draft saved successfully!", d_txt)
        self.assertIn("Post ID: 5001", d_txt)
        self.assertIn("https://www.blogger.com/blog/post/edit/999888777/5001", d_txt)

        # 3. Immediate scheduling when publish_date_iso is supplied
        mock_urlopen.side_effect = [
            _FakeResponse(200, json.dumps({"id": "5002", "status": "DRAFT"})),
            _FakeResponse(200, json.dumps({"id": "5002", "status": "SCHEDULED", "url": "https://myblog.example.com/2026/12/scheduled.html"})),
        ]
        s_txt, s_err = self._call(
            "create_blogger_post",
            {
                "title": "Scheduled Guide",
                "html_content": "<p>Future</p>",
                "publish_date_iso": "2026-12-25T10:00:00+06:00",
            },
        )
        self.assertFalse(s_err)
        self.assertIn("Post scheduled successfully!", s_txt)
        self.assertIn("2026-12-25T10:00:00+06:00", s_txt)

    @mock.patch("urllib.request.urlopen")
    def test_schedule_blogger_post(self, mock_urlopen):
        mock_urlopen.return_value = _FakeResponse(
            200,
            json.dumps({"id": "6001", "status": "SCHEDULED", "url": "https://myblog.example.com/2026/12/post.html"}),
        )
        txt, is_err = self._call(
            "schedule_blogger_post",
            {"post_id": "6001", "publish_date_iso": "2026-12-28T10:00:00+06:00"},
        )
        self.assertFalse(is_err)
        self.assertIn("Draft scheduled successfully!", txt)
        self.assertIn("Post ID: 6001", txt)
        req = mock_urlopen.call_args[0][0]
        self.assertEqual(req.get_method(), "POST")
        self.assertIn("/posts/6001/publish?publishDate=", req.full_url)

    @mock.patch("urllib.request.urlopen")
    def test_list_recent_posts(self, mock_urlopen):
        # Non-empty response
        mock_urlopen.return_value = _FakeResponse(
            200,
            json.dumps({
                "items": [
                    {"id": "10", "status": "LIVE", "title": "First Post", "published": "2026-12-01", "url": "https://myblog.example.com/1"},
                    {"id": "11", "status": "DRAFT", "title": "Second Post"},
                ]
            }),
        )
        txt, is_err = self._call("list_recent_posts", {"max_results": 2})
        self.assertFalse(is_err)
        self.assertIn("[LIVE] First Post (ID: 10", txt)
        self.assertIn("[DRAFT] Second Post (ID: 11", txt)

        # Empty response
        mock_urlopen.return_value = _FakeResponse(200, json.dumps({"items": []}))
        empty_txt, empty_err = self._call("list_recent_posts")
        self.assertFalse(empty_err)
        self.assertEqual(empty_txt, "No posts found.")

    @mock.patch("urllib.request.urlopen")
    def test_get_unshared_fb_posts_and_mark_fb_shared(self, mock_urlopen):
        # Pre-mark post "100" as already shared and verify cleanup_image_path deletion strictly inside fb_tmp
        fb_tmp = self.data_dir / "fb_tmp"
        fb_tmp.mkdir(parents=True, exist_ok=True)
        temp_img = fb_tmp / "temp_cover.png"
        temp_img.write_bytes(_make_png_with_metadata())
        m_txt, m_err = self._call(
            "mark_fb_shared",
            {
                "post_id": "100",
                "title": "Already Shared",
                "blog_url": "https://myblog.example.com/2026/12/shared.html",
                "fb_scheduled_time": "2026-12-10 19:00",
                "cleanup_image_path": str(temp_img),
            },
        )
        self.assertFalse(m_err, m_txt)
        self.assertIn("recorded as shared", m_txt)
        self.assertIn("Temporary local image deleted.", m_txt)
        self.assertFalse(temp_img.exists())

        # Fetch unshared posts -> post 100 skipped; 102 sorted before 101 chronologically
        mock_urlopen.return_value = _FakeResponse(
            200,
            json.dumps({
                "items": [
                    {
                        "id": "100",
                        "status": "LIVE",
                        "title": "Already Shared",
                        "published": "2026-12-01T10:00:00+06:00",
                        "url": "https://myblog.example.com/2026/12/shared.html",
                        "content": "<p>Done</p>",
                    },
                    {
                        "id": "101",
                        "status": "SCHEDULED",
                        "title": "Later Scheduled",
                        "published": "2026-12-20T10:00:00+06:00",
                        "url": "https://myblog.example.com/2026/12/later.html",
                        "labels": ["AutoCAD"],
                        "content": '<img src="https://cdn.example.com/cover.svg"/><p>Vector diagram guide.</p>',
                    },
                    {
                        "id": "102",
                        "status": "LIVE",
                        "title": "Earlier Live",
                        "published": "2026-12-05T10:00:00+06:00",
                        "url": "https://myblog.example.com/2026/12/earlier.html",
                        "labels": ["SEO"],
                        "content": '<img src="https://cdn.example.com/hero.png"/><p>Actionable SEO tips.</p>',
                    },
                ]
            }),
        )
        u_txt, u_err = self._call("get_unshared_fb_posts", {"limit": 10, "status_filter": "ALL"})
        self.assertFalse(u_err)
        data = json.loads(u_txt)
        self.assertEqual(data["total_already_shared"], 1)
        self.assertEqual(data["unshared_count_returned"], 2)
        self.assertEqual(data["live_count"], 1)
        self.assertEqual(data["scheduled_count"], 1)
        self.assertEqual([p["post_id"] for p in data["posts"]], ["102", "101"])
        self.assertFalse(data["posts"][0]["featured_image_is_svg"])
        self.assertTrue(data["posts"][1]["featured_image_is_svg"])

    @mock.patch("msa_blogger_mcp.server.safe_http_fetch")
    @mock.patch("urllib.request.urlopen")
    def test_audit_fb_blogger_urls(self, mock_urlopen, mock_safe_fetch):
        mock_urlopen.return_value = _FakeResponse(
            200,
            json.dumps({
                "items": [
                    {
                        "id": "201",
                        "title": "Active Tutorial",
                        "status": "LIVE",
                        "published": "2026-12-01",
                        "url": "https://myblog.example.com/2026/12/active-post.html",
                    }
                ]
            }),
        )
        mock_safe_fetch.side_effect = [
            (404, b"Not Found", {"content-type": "text/html"}, "https://myblog.example.com/2026/12/deleted-post.html"),
            (200, b"<html><body>Still alive page</body></html>", {"content-type": "text/html"}, "https://myblog.example.com/2026/12/mystery-post.html"),
        ]

        txt, is_err = self._call(
            "audit_fb_blogger_urls",
            {
                "urls": [
                    "https://github.com/Shoikat108/msa-blogger-mcp",
                    "https://myblog.example.com/p/about.html",
                    "https://myblog.example.com/2026/12/active-post.html?m=1",
                    "https://myblog.example.com/2026/12/deleted-post.html",
                    "https://myblog.example.com/2026/12/mystery-post.html",
                ]
            },
        )
        self.assertFalse(is_err, txt)
        report = json.loads(txt)
        actions = [r["action"] for r in report["results"]]
        self.assertEqual(
            actions,
            [
                "KEEP_NON_BLOGGER",
                "KEEP_STATIC_OR_HOME",
                "KEEP_ACTIVE_BLOGGER",
                "DELETE_DEAD_BLOGGER_POST",
                "REVIEW_MANUALLY",
            ],
        )
        self.assertEqual(report["delete_dead_blogger_count"], 1)
        self.assertEqual(report["keep_active_blogger_count"], 1)
        self.assertEqual(report["keep_non_blogger_count"], 2)

    @mock.patch("msa_blogger_mcp.server.safe_http_fetch")
    def test_download_image_for_fb(self, mock_safe_fetch):
        # 1. Reject invalid scheme
        bad_txt, bad_err = self._call("download_image_for_fb", {"image_url": "ftp://example.com/pic.png"})
        self.assertTrue(bad_err)
        self.assertIn("http/https", bad_txt)

        # 2. Reject SVG image
        mock_safe_fetch.return_value = (
            200,
            b"<svg><rect/></svg>",
            {"content-type": "image/svg+xml"},
            "https://cdn.example.com/banner.svg",
        )
        svg_txt, svg_err = self._call("download_image_for_fb", {"image_url": "https://cdn.example.com/banner.svg"})
        self.assertTrue(svg_err)
        self.assertIn("SVG", svg_txt)

        # 3. Download raster PNG, strip metadata, save cleanly to fb_tmp
        mock_safe_fetch.return_value = (
            200,
            _make_png_with_metadata(),
            {"content-type": "image/png"},
            "https://cdn.example.com/hero.png",
        )
        out_path_str, dl_err = self._call(
            "download_image_for_fb",
            {"image_url": "https://cdn.example.com/hero.png", "filename": "fb_hero.png"},
        )
        self.assertFalse(dl_err, out_path_str)
        saved_file = Path(out_path_str)
        self.assertTrue(saved_file.is_file())
        saved_bytes = saved_file.read_bytes()
        self.assertNotIn(b"SecretMetadata", saved_bytes)
        self.assertNotIn(b"eXIf", saved_bytes)
        self.assertIn(b"IHDR", saved_bytes)


if __name__ == "__main__":
    unittest.main()
