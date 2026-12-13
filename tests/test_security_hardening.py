from __future__ import annotations

import base64
import email.message
import hashlib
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
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from msa_blogger_mcp.auth_setup import (  # noqa: E402
    build_authorization_url,
    exchange_code_for_tokens,
    extract_verified_code_from_redirect,
    validate_oauth_callback_params,
)
from msa_blogger_mcp.config import secure_write_file  # noqa: E402
from msa_blogger_mcp.content_engine import sanitize_blogger_html, sanitize_svg_xml  # noqa: E402
from msa_blogger_mcp.security import (  # noqa: E402
    OAuthSecurityError,
    SSRFError,
    generate_oauth_state,
    generate_pkce_pair,
    is_public_ip,
    safe_http_fetch,
    validate_google_auth_uri,
    validate_google_token_uri,
    validate_public_url_and_resolve,
)
from msa_blogger_mcp.server import BloggerMCPServer  # noqa: E402


def _make_png() -> bytes:
    def chunk(ctype: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + ctype + payload + b"\x00\x00\x00\x00"

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", b"\x00" * 13)
        + chunk(b"IDAT", b"\x78\x9c\x03\x00\x00\x00\x00\x01")
        + chunk(b"IEND", b"")
    )


class _FakeResp:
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


def _http_err(code: int, body: str = "") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://www.googleapis.com/blogger/v3/test",
        code=code,
        msg=f"HTTP {code}",
        hdrs=email.message.Message(),
        fp=io.BytesIO(body.encode("utf-8")),
    )


def _try_symlink(target: Path, link_path: Path, testcase: unittest.TestCase) -> None:
    try:
        os.symlink(str(target), str(link_path))
    except (OSError, NotImplementedError) as err:
        testcase.skipTest(f"Symlink creation unavailable on this OS/user: {err}")


class TestSecurityHardeningAll9Findings(unittest.TestCase):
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
                "expires_at": 4102444800,
            }),
        )
        self.env_patcher = mock.patch.dict(
            os.environ,
            {
                "BLOGGER_DATA_DIR": str(self.data_dir),
                "BLOGGER_BLOG_ID": "999888777",
                "BLOGGER_TOKEN_PATH": str(self.tok_path),
                "GITHUB_REPO": "octocat/test-cdn",
                "GITHUB_TOKEN": "mock_github_token",
                "GITHUB_BRANCH": "main",
                "IMAGE_GITHUB_REPO": "",
                "IMAGE_GITHUB_TOKEN": "",
                "IMGBB_API_KEY": "",
                "BLOGGER_BACKUP_ROOT": "",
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

    # --- Finding 1: HTTP/SSE Fail-Closed Auth, All Routes Authenticated & Strict CORS ---
    def test_01_http_transport_fail_closed_auth_all_routes_and_cors(self):
        # 1. Fails closed immediately at startup when MCP_HTTP_AUTH_TOKEN is missing
        with tempfile.TemporaryDirectory() as empty_dir:
            env_no_tok = os.environ.copy()
            env_no_tok["PYTHONPATH"] = str(SRC_DIR)
            env_no_tok["BLOGGER_DATA_DIR"] = empty_dir
            env_no_tok.pop("MCP_HTTP_AUTH_TOKEN", None)
            env_no_tok.pop("MCP_API_KEY", None)
            fail_proc = subprocess.run(
                [sys.executable, "-m", "msa_blogger_mcp", "--transport", "http", "--host", "127.0.0.1", "--port", "0"],
                env=env_no_tok,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(fail_proc.returncode, 0)
            self.assertIn("MCP_HTTP_AUTH_TOKEN", fail_proc.stderr)

        # 2. Starts cleanly with token + strict CORS allowlist (never wildcard '*')
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        env_ok = os.environ.copy()
        env_ok["PYTHONPATH"] = str(SRC_DIR)
        env_ok["BLOGGER_DATA_DIR"] = str(self.data_dir)
        env_ok["MCP_HTTP_AUTH_TOKEN"] = "super-secret-http-token-99"
        env_ok["MCP_CORS_ORIGINS"] = "https://allowed.example.com"

        proc = subprocess.Popen(
            [sys.executable, "-m", "msa_blogger_mcp", "--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
            env=env_ok,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            auth_h = {"Authorization": "Bearer super-secret-http-token-99"}
            ready = False
            for _ in range(40):
                try:
                    req = urllib.request.Request(f"{base}/health", headers=auth_h)
                    with urllib.request.urlopen(req, timeout=2) as r:
                        if r.status == 200:
                            ready = True
                            break
                except Exception:
                    time.sleep(0.1)
            self.assertTrue(ready, "Authenticated HTTP server failed to start")

            # Unauthenticated GET /health, GET /, DELETE /mcp, POST /mcp MUST ALL return 401
            for method, path in [("GET", "/health"), ("GET", "/"), ("DELETE", "/mcp"), ("POST", "/mcp")]:
                req = urllib.request.Request(
                    f"{base}{path}",
                    data=b'{"jsonrpc":"2.0","id":1,"method":"ping"}' if method == "POST" else None,
                    headers={"Content-Type": "application/json"} if method == "POST" else {},
                    method=method,
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 401, f"{method} {path} must require auth")
                self.assertIsNone(ctx.exception.headers.get("Access-Control-Allow-Origin"))
                ctx.exception.close()

            # Authenticated DELETE /mcp succeeds (204)
            del_req = urllib.request.Request(f"{base}/mcp", headers=auth_h, method="DELETE")
            with urllib.request.urlopen(del_req, timeout=5) as del_resp:
                self.assertEqual(del_resp.status, 204)
                self.assertNotEqual(del_resp.headers.get("Access-Control-Allow-Origin"), "*")

            # Disallowed CORS Origin on OPTIONS returns 403 and no ACAO header
            bad_opt = urllib.request.Request(
                f"{base}/mcp", headers={"Origin": "https://evil.example.com"}, method="OPTIONS"
            )
            with self.assertRaises(urllib.error.HTTPError) as opt_ctx:
                urllib.request.urlopen(bad_opt, timeout=5)
            self.assertEqual(opt_ctx.exception.code, 403)
            self.assertIsNone(opt_ctx.exception.headers.get("Access-Control-Allow-Origin"))
            opt_ctx.exception.close()

            # Allowed CORS Origin receives exact origin echo + Vary: Origin (never '*')
            good_opt = urllib.request.Request(
                f"{base}/mcp", headers={"Origin": "https://allowed.example.com"}, method="OPTIONS"
            )
            with urllib.request.urlopen(good_opt, timeout=5) as good_resp:
                self.assertEqual(good_resp.status, 204)
                self.assertEqual(good_resp.headers.get("Access-Control-Allow-Origin"), "https://allowed.example.com")
                self.assertEqual(good_resp.headers.get("Vary"), "Origin")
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

    # --- Finding 2: Image Upload Magic-Byte, Symlink, Size-Cap & confirm_delete ---
    @mock.patch("urllib.request.urlopen")
    def test_02_image_upload_magic_bytes_symlink_size_and_safe_delete_defaults(self, mock_urlopen):
        # 1. Fake .png with non-image content rejected without calling network
        fake_png = self.data_dir / "disguised.png"
        fake_png.write_text("<html>not a real png image</html>", encoding="utf-8")
        err_txt, is_err = self._call("upload_image", {"image_path": str(fake_png)})
        self.assertTrue(is_err)
        self.assertIn("magic bytes", err_txt.lower())
        mock_urlopen.assert_not_called()

        # 2. Oversized file (> 10 MB) rejected
        big_png = self.data_dir / "huge.png"
        big_png.write_bytes(_make_png() + (b"\x00" * (10 * 1024 * 1024 + 64)))
        big_txt, big_err = self._call("upload_image", {"image_path": str(big_png)})
        self.assertTrue(big_err)
        self.assertIn("10 MB", big_txt)
        mock_urlopen.assert_not_called()

        # 3. Valid PNG preserved by default AND preserved when delete_local=True without confirm_delete=True
        good_png = self.data_dir / "good.png"
        good_png.write_bytes(_make_png())
        mock_urlopen.return_value = _FakeResp(201, json.dumps({"content": {"path": "images/good.png"}}))

        txt1, err1 = self._call("upload_image", {"image_path": str(good_png)})
        self.assertFalse(err1, txt1)
        self.assertTrue(good_png.exists())

        txt2, err2 = self._call("upload_image", {"image_path": str(good_png), "delete_local": True})
        self.assertFalse(err2, txt2)
        self.assertTrue(good_png.exists())
        self.assertIn("confirm_delete=true", txt2)

        txt3, err3 = self._call("upload_image", {"image_path": str(good_png), "delete_local": True, "confirm_delete": True})
        self.assertFalse(err3, txt3)
        self.assertFalse(good_png.exists())

        # 4. Symlink image rejected cleanly
        real_img = self.data_dir / "real.png"
        real_img.write_bytes(_make_png())
        sym_img = self.data_dir / "link.png"
        _try_symlink(real_img, sym_img, self)
        mock_urlopen.reset_mock()
        sym_txt, sym_err = self._call("upload_image", {"image_path": str(sym_img)})
        self.assertTrue(sym_err)
        self.assertIn("symlink", sym_txt.lower())
        mock_urlopen.assert_not_called()

    # --- Finding 3: Restrict mark_fb_shared File Cleanup Strictly to fb_tmp ---
    def test_03_mark_fb_shared_cleanup_restricted_to_fb_tmp(self):
        fb_tmp = self.data_dir / "fb_tmp"
        fb_tmp.mkdir()

        # 1. File outside fb_tmp cannot be deleted
        outside_img = self.data_dir / "important_photo.png"
        outside_img.write_bytes(_make_png())
        txt_out, err_out = self._call("mark_fb_shared", {"post_id": "1", "cleanup_image_path": str(outside_img)})
        self.assertTrue(err_out)
        self.assertIn("fb_tmp", txt_out)
        self.assertTrue(outside_img.exists())

        # 2. Traversal '..' rejected
        txt_trav, err_trav = self._call("mark_fb_shared", {"post_id": "2", "cleanup_image_path": str(fb_tmp / ".." / "important_photo.png")})
        self.assertTrue(err_trav)
        self.assertIn("traversal", txt_trav.lower())
        self.assertTrue(outside_img.exists())

        # 3. Non-image file inside fb_tmp rejected
        non_img = fb_tmp / "notes.txt"
        non_img.write_text("do not delete text files", encoding="utf-8")
        txt_non, err_non = self._call("mark_fb_shared", {"post_id": "3", "cleanup_image_path": str(non_img)})
        self.assertTrue(err_non)
        self.assertIn("non-image", txt_non.lower())
        self.assertTrue(non_img.exists())

        # 4. Symlink inside fb_tmp pointing outside rejected
        sym_inside = fb_tmp / "escape.png"
        _try_symlink(outside_img, sym_inside, self)
        txt_sym, err_sym = self._call("mark_fb_shared", {"post_id": "4", "cleanup_image_path": str(sym_inside)})
        self.assertTrue(err_sym)
        self.assertIn("symlink", txt_sym.lower())
        self.assertTrue(outside_img.exists())

    # --- Finding 4: Prevent Symlink Overwrites in Backup Writer ---
    @mock.patch("urllib.request.urlopen")
    def test_04_backup_writer_protects_backup_index_symlink_canary(self, mock_urlopen):
        canary = self.data_dir / "canary_secret.txt"
        canary.write_text("DO_NOT_OVERWRITE_CANARY", encoding="utf-8")

        backup_dir = self.data_dir / "safe_backup"
        backup_dir.mkdir()
        index_link = backup_dir / "backup-index.json"
        _try_symlink(canary, index_link, self)

        mock_urlopen.return_value = _FakeResp(
            200,
            json.dumps({"items": [{"id": "55", "title": "Post 55", "status": "LIVE", "content": "<p>Hi</p>"}]}),
        )
        txt, is_err = self._call("backup_blog", {"output_dir": str(backup_dir), "format": "markdown"})
        self.assertTrue(is_err)
        self.assertIn("Security Error", txt)
        self.assertEqual(canary.read_text(encoding="utf-8"), "DO_NOT_OVERWRITE_CANARY")

        # Symlinked backup directory itself is also rejected
        real_dir = self.data_dir / "real_target_dir"
        real_dir.mkdir()
        sym_dir = self.data_dir / "symlink_backup_dir"
        _try_symlink(real_dir, sym_dir, self)
        txt2, err2 = self._call("backup_blog", {"output_dir": str(sym_dir)})
        self.assertTrue(err2)
        self.assertIn("symlink", txt2.lower())

    # --- Finding 5: Prevent SSRF (Private/Loopback/Link-Local/CGNAT/Redirects/Size Cap) ---
    def test_05_ssrf_blocks_private_ips_redirects_and_oversized_streams(self):
        # IP range checks
        for blocked_ip in ("127.0.0.1", "10.0.0.5", "172.16.5.4", "192.168.1.10", "169.254.169.254", "100.64.0.1", "::1", "fe80::1", "fc00::1"):
            self.assertFalse(is_public_ip(blocked_ip), f"Expected {blocked_ip} to be blocked")
        self.assertTrue(is_public_ip("93.184.216.34"))
        self.assertTrue(is_public_ip("1.1.1.1"))

        # Scheme blocking
        with self.assertRaises(SSRFError):
            validate_public_url_and_resolve("file:///etc/passwd")

        # DNS returning mixed public + private IP must be blocked
        with mock.patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443)),
        ]):
            with self.assertRaises(SSRFError):
                validate_public_url_and_resolve("https://dual-homed.example.com/img.png")

        # Redirect from public host to cloud metadata IP 169.254.169.254 must be blocked on hop 2
        def _fake_dns(host, port, type=0):
            if host == "public.example.com":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

        with mock.patch("socket.getaddrinfo", side_effect=_fake_dns):
            with mock.patch(
                "msa_blogger_mcp.security._pinned_single_request",
                return_value=(302, b"", {"location": "http://169.254.169.254/latest/meta-data/"}),
            ):
                with self.assertRaises(SSRFError):
                    safe_http_fetch("https://public.example.com/redirect")

        # Exceeding max redirect hops blocked
        with mock.patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]):
            with mock.patch(
                "msa_blogger_mcp.security._pinned_single_request",
                return_value=(302, b"", {"location": "https://public.example.com/loop"}),
            ):
                with self.assertRaises(SSRFError):
                    safe_http_fetch("https://public.example.com/loop", max_redirects=3)

        # Streaming byte-size cap blocks oversized chunked response without buffering unbounded memory
        class _OversizedConn:
            def __init__(self, *args, **kwargs):
                self._reads = 0

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                class _BigResp:
                    status = 200

                    def getheaders(self):
                        return [("Content-Type", "image/png")]

                    def read(self, n=-1):
                        return b"A" * 1024

                return _BigResp()

            def close(self):
                pass

        with mock.patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))]):
            with mock.patch("http.client.HTTPConnection", _OversizedConn):
                with self.assertRaises(SSRFError):
                    safe_http_fetch("http://public.example.com/huge.png", max_bytes=512)

        # Tool-level download_image_for_fb blocks loopback/metadata URLs
        dl_txt, dl_err = self._call("download_image_for_fb", {"image_url": "http://169.254.169.254/latest/meta-data/"})
        self.assertTrue(dl_err)
        self.assertIn("SSRF", dl_txt)

    # --- Finding 6: Harden OAuth Endpoint Allowlist, No-Redirect, State & PKCE (S256) ---
    def test_06_oauth_allowlist_state_pkce_and_no_redirects(self):
        # 1. Allowlist accepts official Google HTTPS endpoints and rejects custom/HTTP URLs
        self.assertEqual(validate_google_token_uri("https://oauth2.googleapis.com/token"), "https://oauth2.googleapis.com/token")
        self.assertEqual(validate_google_auth_uri("https://accounts.google.com/o/oauth2/v2/auth"), "https://accounts.google.com/o/oauth2/v2/auth")

        for bad_uri in (
            "http://oauth2.googleapis.com/token",
            "https://evil.example.com/token",
            "https://oauth2.googleapis.com.evil.com/token",
            "https://oauth2.googleapis.com/token?next=https://evil.com",
        ):
            with self.assertRaises(OAuthSecurityError):
                validate_google_token_uri(bad_uri)

        # 2. Tampered token.json token_uri rejected before sending refresh_token anywhere
        secure_write_file(
            self.tok_path,
            json.dumps({
                "access_token": "",
                "refresh_token": "secret-refresh-token",
                "token_uri": "https://attacker.example.com/steal",
                "client_id": "cid",
                "client_secret": "csec",
                "expires_at": 0,
            }),
        )
        with mock.patch("urllib.request.urlopen") as mock_urlopen:
            err_txt, is_err = self._call("list_blogs")
            self.assertTrue(is_err)
            self.assertIn("Rejected", err_txt)
            mock_urlopen.assert_not_called()

        # 3. PKCE S256 & cryptographic state in authorization URL
        state = generate_oauth_state()
        verifier, challenge = generate_pkce_pair()
        expected_challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        self.assertEqual(challenge, expected_challenge)

        auth_url = build_authorization_url("cid", "http://127.0.0.1:8085", "https://accounts.google.com/o/oauth2/v2/auth", state, challenge)
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(auth_url).query)
        self.assertEqual(qs["state"][0], state)
        self.assertEqual(qs["code_challenge"][0], challenge)
        self.assertEqual(qs["code_challenge_method"][0], "S256")

        # 4. State validation rejects missing or mismatched state, accepts exact match
        with self.assertRaises(OAuthSecurityError):
            validate_oauth_callback_params({"code": ["abc"]}, state)
        with self.assertRaises(OAuthSecurityError):
            validate_oauth_callback_params({"code": ["abc"], "state": ["wrong-state"]}, state)
        with self.assertRaises(OAuthSecurityError):
            extract_verified_code_from_redirect("http://127.0.0.1:8085/?code=abc", state)
        self.assertEqual(
            extract_verified_code_from_redirect(f"http://127.0.0.1:8085/?code=abc123&state={state}", state),
            "abc123",
        )

        # 5. Token exchange sends code_verifier and blocks 302 redirects
        with mock.patch("urllib.request.urlopen", return_value=_FakeResp(302, "", {"Location": "https://evil.test"})):
            with self.assertRaises(OAuthSecurityError):
                exchange_code_for_tokens("https://oauth2.googleapis.com/token", "abc", "cid", "csec", "http://127.0.0.1:8085", verifier)

        with mock.patch("urllib.request.urlopen", return_value=_FakeResp(200, json.dumps({"access_token": "tok"}))) as m_ex:
            tok_out = exchange_code_for_tokens("https://oauth2.googleapis.com/token", "abc", "cid", "csec", "http://127.0.0.1:8085", verifier)
            self.assertEqual(tok_out["access_token"], "tok")
            sent_form = m_ex.call_args[0][0].data.decode("utf-8")
            self.assertIn(f"code_verifier={urllib.parse.quote(verifier, safe='')}", sent_form)

    # --- Finding 7: Allowlist HTML & SVG Sanitization Across ALL Write Paths ---
    @mock.patch("urllib.request.urlopen")
    def test_07_allowlist_html_and_svg_sanitization_on_all_write_paths(self, mock_urlopen):
        malicious_html = (
            '<div class="msa-wrap" onclick="steal()">'
            '<h2>Safe Heading</h2>'
            '<script>alert("xss")</script>'
            '<iframe src="https://evil.example.com"></iframe>'
            '<object data="evil.swf"></object>'
            '<embed src="evil.swf" />'
            '<img src="https://cdn.example.com/ok.png" alt="ok" onerror="pwn()" />'
            '<img src="data:image/svg+xml;base64,PHN2Zy8+" alt="badsvg" />'
            '<a href="javascript:alert(1)">Bad JS Link</a>'
            '<a href="vbscript:msgbox(1)">Bad VB Link</a>'
            '<a href="https://example.com/good">Good Link</a>'
            '<svg viewBox="0 0 10 10" onload="svgxss()"><script>bad()</script><animate onbegin="x()"/><foreignObject>f</foreignObject><rect width="10" height="10"/></svg>'
            '</div>'
        )
        cleaned = sanitize_blogger_html(malicious_html)
        for forbidden in ("<script", "<iframe", "<object", "<embed", "onclick", "onerror", "onload", "onbegin", "javascript:", "vbscript:", "data:image/svg+xml", "<animate", "<foreignobject"):
            self.assertNotIn(forbidden, cleaned.lower())
        self.assertIn("<h2>Safe Heading</h2>", cleaned)
        self.assertIn('href="https://example.com/good"', cleaned)
        self.assertIn("<rect", cleaned)

        # Every post & page create/update tool sanitizes raw HTML before sending
        mock_urlopen.return_value = _FakeResp(200, json.dumps({"id": "77", "status": "DRAFT", "title": "T"}))
        for tool_name, args in [
            ("create_post", {"title": "T", "html_content": malicious_html}),
            ("update_post", {"post_id": "77", "html_content": malicious_html}),
            ("create_blogger_post", {"title": "T", "html_content": malicious_html}),
            ("create_page", {"title": "P", "html_content": malicious_html}),
            ("update_page", {"page_id": "77", "html_content": malicious_html}),
        ]:
            _, is_err = self._call(tool_name, args)
            self.assertFalse(is_err, f"{tool_name} failed")
            sent_body = json.loads(mock_urlopen.call_args[0][0].data.decode("utf-8"))["content"]
            self.assertNotIn("<script", sent_body.lower(), f"{tool_name} leaked <script>")
            self.assertNotIn("onerror", sent_body.lower(), f"{tool_name} leaked onerror")
            self.assertNotIn("javascript:", sent_body.lower(), f"{tool_name} leaked javascript:")

        # Standalone SVG sanitizer rejects DOCTYPE/ENTITY and strips active SVG tags/handlers
        with self.assertRaises(ValueError):
            sanitize_svg_xml('<!DOCTYPE svg [<!ENTITY xxe "boom">]><svg>&xxe;</svg>')
        clean_svg = sanitize_svg_xml(
            '<svg viewBox="0 0 100 100" onload="evil()"><script>x()</script><animate attributeName="x"/><foreignObject><div>hi</div></foreignObject><rect width="10" height="10" onclick="y()"/></svg>'
        )
        self.assertNotIn("onload", clean_svg)
        self.assertNotIn("onclick", clean_svg)
        self.assertNotIn("script", clean_svg.lower())
        self.assertNotIn("animate", clean_svg.lower())
        self.assertNotIn("foreignobject", clean_svg.lower())
        self.assertIn("<rect", clean_svg)

    # --- Finding 8: Prevent Duplicate Writes on Non-Idempotent POST Creation ---
    @mock.patch("urllib.request.urlopen")
    def test_08_no_automatic_retries_on_non_idempotent_post_creation(self, mock_urlopen):
        # 1. POST create_post on 503 MUST NOT retry (strictly 1 call -> no duplicate posts!)
        mock_urlopen.side_effect = [_http_err(503, "Backend Error"), _FakeResp(200, json.dumps({"id": "dup"}))]
        txt, is_err = self._call("create_post", {"title": "No Dup", "html_content": "<p>Safe</p>"})
        self.assertTrue(is_err)
        self.assertEqual(mock_urlopen.call_count, 1)

        # 2. POST create_page on TimeoutError MUST NOT retry
        mock_urlopen.reset_mock()
        mock_urlopen.side_effect = [TimeoutError("timed out"), _FakeResp(200, json.dumps({"id": "dup2"}))]
        txt2, is_err2 = self._call("create_page", {"title": "No Dup Page", "html_content": "<p>Safe</p>"})
        self.assertTrue(is_err2)
        self.assertEqual(mock_urlopen.call_count, 1)

        # 3. Safe GET (get_blog_info) STILL retries 503 and recovers cleanly
        mock_urlopen.reset_mock()
        mock_urlopen.side_effect = [_http_err(503, "Transient"), _FakeResp(200, json.dumps({"id": "999888777", "name": "OK"}))]
        txt3, is_err3 = self._call("get_blog_info")
        self.assertFalse(is_err3, txt3)
        self.assertEqual(mock_urlopen.call_count, 2)

    # --- Finding 9: Preserve Literal Backslashes in bulk_find_replace ---
    @mock.patch("urllib.request.urlopen")
    def test_09_bulk_find_replace_literal_preserves_windows_backslashes(self, mock_urlopen):
        win_path = r"C:\new\test\1\tab\g<0>"
        posts_payload = {
            "items": [{
                "id": "p99",
                "title": "Windows Guide",
                "status": "LIVE",
                "content": "<p>Install path: OLD_DIR</p>",
            }]
        }

        # 1. dry_run=True preview preserves backslashes verbatim
        mock_urlopen.return_value = _FakeResp(200, json.dumps(posts_payload))
        dry_txt, dry_err = self._call(
            "bulk_find_replace",
            {"find": "OLD_DIR", "replace": win_path, "is_regex": False, "dry_run": True},
        )
        self.assertFalse(dry_err, dry_txt)
        dry_data = json.loads(dry_txt)
        self.assertIn(win_path, dry_data["items"][0]["sample_diffs"][0]["after"])

        # 2. dry_run=False PATCH sends exact literal backslashes with zero corruption
        mock_urlopen.side_effect = [
            _FakeResp(200, json.dumps(posts_payload)),
            _FakeResp(200, json.dumps({"id": "p99"})),
        ]
        app_txt, app_err = self._call(
            "bulk_find_replace",
            {"find": "OLD_DIR", "replace": win_path, "is_regex": False, "dry_run": False},
        )
        self.assertFalse(app_err, app_txt)
        patched_html = json.loads(mock_urlopen.call_args[0][0].data.decode("utf-8"))["content"]
        self.assertEqual(patched_html, f"<p>Install path: {win_path}</p>")


if __name__ == "__main__":
    unittest.main()
