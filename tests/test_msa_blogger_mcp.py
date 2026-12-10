from __future__ import annotations

import email.message
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from msa_blogger_mcp import __version__  # noqa: E402
from msa_blogger_mcp.auth_setup import _extract_code_from_input  # noqa: E402
from msa_blogger_mcp.client import (  # noqa: E402
    format_google_api_error,
    http_request_with_retry,
)
from msa_blogger_mcp.config import secure_write_file  # noqa: E402
from msa_blogger_mcp.server import (  # noqa: E402
    TOOLS,
    BloggerMCPServer,
    clean_svg_code,
    strip_image_metadata,
)
from msa_blogger_mcp.validation import ValidationError, validate_tool_Input  # noqa: E402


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

    def test_all_tools_have_annotations_and_strict_schemas(self):
        self.assertGreaterEqual(len(TOOLS), 29)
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

        # Valid ISO-8601 timestamps
        out_tz = validate_tool_Input(
            "create_post",
            schema,
            {"title": "T", "html_content": "<p>B</p>", "publish_date_iso": "2026-12-20T10:00:00+06:00"},
        )
        self.assertEqual(out_tz["publish_date_iso"], "2026-12-20T10:00:00+06:00")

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


class TestSafetyGuardrailsAndBloggerTools(unittest.TestCase):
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
        self.env_patcher = mock.patch.dict(
            os.environ,
            {
                "BLOGGER_DATA_DIR": str(self.data_dir),
                "BLOGGER_BLOG_ID": "999888777",
                "BLOGGER_TOKEN_PATH": str(self.tok_path),
            },
            clear=False,
        )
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

    @mock.patch("urllib.request.urlopen")
    def test_create_post_defaults_to_draft_and_dry_run_makes_zero_network_calls(self, mock_urlopen):
        # 1. dry_run=True -> zero network calls
        txt, is_err = self._call("create_post", {"title": "Draft Title", "html_content": "<p>Safe</p>", "dry_run": True})
        self.assertFalse(is_err)
        preview = json.loads(txt)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["effective_status"], "DRAFT")
        mock_urlopen.assert_not_called()

        # 2. Live call without is_draft -> defaults to isDraft=true in URL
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
        # Blocked without confirm=True
        txt, is_err = self._call("delete_post", {"post_id": "555"})
        self.assertTrue(is_err)
        self.assertIn("confirm: true", txt)
        mock_urlopen.assert_not_called()

        txt_pg, is_err_pg = self._call("delete_page", {"page_id": "777"})
        self.assertTrue(is_err_pg)
        self.assertIn("confirm: true", txt_pg)
        mock_urlopen.assert_not_called()

        # Allowed on dry_run=True without network calls
        dry_txt, dry_err = self._call("delete_post", {"post_id": "555", "dry_run": True})
        self.assertFalse(dry_err)
        self.assertTrue(json.loads(dry_txt)["dry_run"])
        mock_urlopen.assert_not_called()

        # Allowed with confirm=True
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
        # 1. list_blogs
        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"items": [{"id": "999888777", "name": "Engineering Hub", "url": "https://example.com", "posts": {"totalItems": 12}, "pages": {"totalItems": 3}}]}),
        )
        t_blogs, e1 = self._call("list_blogs")
        self.assertFalse(e1)
        self.assertEqual(json.loads(t_blogs)["blogs"][0]["posts_count"], 12)

        # 2. get_blog_info
        mock_urlopen.return_value = _FakeHTTPResponse(
            200,
            json.dumps({"id": "999888777", "name": "Engineering Hub", "posts": {"totalItems": 12}, "pages": {"totalItems": 3}}),
        )
        t_info, e2 = self._call("get_blog_info")
        self.assertFalse(e2)
        self.assertEqual(json.loads(t_info)["name"], "Engineering Hub")

        # 3. list_posts (token-efficient excerpt without raw html_content)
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

        # 4. list_labels aggregation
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

        # 5. Pages & Comments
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
        # Sequence:
        # 1st GET -> 401 Unauthorized
        # 2nd POST oauth2 token -> 200 fresh access token
        # 3rd GET -> 429 Rate Limit
        # 4th GET -> 503 Service Unavailable
        # 5th GET -> 200 OK!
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
        # Verify persisted refreshed token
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


class TestMediaSanitizationAndStdioFraming(unittest.TestCase):
    def test_png_metadata_stripping_and_svg_cleaning(self):
        def png_chunk(ctype: bytes, payload: bytes) -> bytes:
            return struct.pack(">I", len(payload)) + ctype + payload + b"\x00\x00\x00\x00"

        raw_png = (
            b"\x89PNG\r\n\x1a\n"
            + png_chunk(b"IHDR", b"\x00" * 13)
            + png_chunk(b"tEXt", b"Author\x00SecretName")
            + png_chunk(b"eXIf", b"MM\x00*")
            + png_chunk(b"IDAT", b"\x78\x9c\x03\x00\x00\x00\x00\x01")
            + png_chunk(b"IEND", b"")
        )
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

            # 1. Verify `msa-blogger-mcp auth --help` works cleanly
            auth_help = subprocess.run(
                [sys.executable, "-m", "msa_blogger_mcp", "auth", "--help"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(auth_help.returncode, 0)
            self.assertIn("--manual", auth_help.stdout)

            # 2. Verify pure JSON-RPC framing on stdout even when malformed input triggers stderr log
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
            # Every single line on stdout MUST be valid JSON-RPC!
            stdout_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
            self.assertEqual(len(stdout_lines), 3)
            parsed = [json.loads(ln) for ln in stdout_lines]
            self.assertEqual(parsed[0]["result"]["serverInfo"]["version"], __version__)
            self.assertGreaterEqual(len(parsed[1]["result"]["tools"]), 29)
            dry_preview = json.loads(parsed[2]["result"]["content"][0]["text"])
            self.assertTrue(dry_preview["dry_run"])
            # Malformed warning went strictly to stderr
            self.assertIn("Ignored malformed JSON-RPC", proc.stderr)


if __name__ == "__main__":
    unittest.main()
