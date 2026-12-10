#!/usr/bin/env python3
"""Interactive 2-minute OAuth 2.0 setup CLI for msa-blogger-mcp (Windows, macOS, Linux & Termux)."""

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import __version__
from .client import format_google_api_error
from .config import get_default_os_config_dir, load_settings, secure_write_file

SCOPE = "https://www.googleapis.com/auth/blogger"
DEFAULT_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"


def _extract_code_from_input(raw_input: str) -> str:
    text = raw_input.strip()
    if not text:
        return ""
    if "code=" in text:
        parsed = urllib.parse.urlparse(text)
        qs = urllib.parse.parse_qs(parsed.query or text.split("?", 1)[-1])
        if "code" in qs and qs["code"]:
            return qs["code"][0].strip()
    return text


def _load_or_prompt_client_credentials(
    credentials_path: Path,
    client_id_arg: str = "",
    client_secret_arg: str = "",
    interactive: bool = True,
) -> Tuple[str, str, str, str]:
    if client_id_arg.strip() and client_secret_arg.strip():
        return client_id_arg.strip(), client_secret_arg.strip(), DEFAULT_AUTH_URI, DEFAULT_TOKEN_URI

    if credentials_path.is_file():
        cfg = json.loads(credentials_path.read_text(encoding="utf-8"))
        client = cfg.get("installed") or cfg.get("web")
        if not client or "client_id" not in client or "client_secret" not in client:
            raise ValueError(f"Invalid Google OAuth JSON format in {credentials_path}")
        return (
            str(client["client_id"]).strip(),
            str(client["client_secret"]).strip(),
            str(client.get("auth_uri", DEFAULT_AUTH_URI)),
            str(client.get("token_uri", DEFAULT_TOKEN_URI)),
        )

    if not interactive or not sys.stdin.isatty():
        raise FileNotFoundError(
            f"OAuth credentials file not found at {credentials_path}. "
            "Pass --credentials /path/to/credentials.json, or --client-id and --client-secret, "
            "or run interactively in a terminal."
        )

    sys.stderr.write(
        "\n=== msa-blogger-mcp: 2-Minute Google Blogger OAuth2 Setup ===\n"
        "1. Open https://console.cloud.google.com/apis/library/blogger.googleapis.com and click Enable.\n"
        "2. Go to APIs & Services -> Credentials -> Create Credentials -> OAuth client ID (Desktop app).\n"
        "3. Paste the path to downloaded credentials.json OR press Enter to type Client ID & Secret directly.\n\n"
    )
    sys.stderr.flush()

    path_in = input("Path to credentials.json (or press Enter to paste Client ID): ").strip().strip('"').strip("'")
    if path_in:
        p = Path(path_in).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"File not found: {p}")
        cfg = json.loads(p.read_text(encoding="utf-8"))
        client = cfg.get("installed") or cfg.get("web")
        if not client or "client_id" not in client or "client_secret" not in client:
            raise ValueError(f"Invalid Google OAuth JSON format in {p}")
        return (
            str(client["client_id"]).strip(),
            str(client["client_secret"]).strip(),
            str(client.get("auth_uri", DEFAULT_AUTH_URI)),
            str(client.get("token_uri", DEFAULT_TOKEN_URI)),
        )

    cid = input("Google OAuth Client ID: ").strip()
    csec = input("Google OAuth Client Secret: ").strip()
    if not cid or not csec:
        raise ValueError("Both Client ID and Client Secret are required.")
    return cid, csec, DEFAULT_AUTH_URI, DEFAULT_TOKEN_URI


def _discover_blogs(access_token: str) -> List[Dict[str, str]]:
    req = urllib.request.Request(
        "https://www.googleapis.com/blogger/v3/users/self/blogs",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            items = data.get("items") or []
            return [
                {
                    "id": str(b.get("id", "")),
                    "name": str(b.get("name", "Untitled")),
                    "url": str(b.get("url", "")),
                }
                for b in items
                if b.get("id")
            ]
    except Exception:
        return []


def run_oauth_flow(
    credentials_path: Path,
    token_path: Path,
    open_browser: bool = True,
    manual_only: bool = False,
    client_id: str = "",
    client_secret: str = "",
    print_env: bool = False,
) -> int:
    try:
        cid, csec, auth_uri, token_uri = _load_or_prompt_client_credentials(
            credentials_path=credentials_path,
            client_id_arg=client_id,
            client_secret_arg=client_secret,
            interactive=True,
        )
    except Exception as err:
        sys.stderr.write(f"Setup error: {err}\n")
        return 1

    result: Dict[str, Optional[str]] = {"code": None, "error": None}
    server: Optional[HTTPServer] = None

    if manual_only:
        redirect_uri = "http://127.0.0.1:8085"
    else:
        class OAuthCallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if "code" in qs:
                    result["code"] = qs["code"][0]
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(
                        b"<h2>msa-blogger-mcp: Authorization successful!</h2>"
                        b"<p>You can close this browser tab and return to your terminal.</p>"
                    )
                elif "error" in qs:
                    result["error"] = qs["error"][0]
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"Authorization failed.")
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, fmt, *args):
                return

        server = HTTPServer(("127.0.0.1", 0), OAuthCallbackHandler)
        server.timeout = 0.5
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}"

    params = urllib.parse.urlencode({
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
    })
    auth_url = f"{auth_uri}?{params}"

    sys.stderr.write(
        "\nStep 1: Open this URL in your browser and approve Google Blogger access:\n\n"
        f"  {auth_url}\n\n"
    )
    sys.stderr.flush()

    if open_browser and not manual_only:
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass

    if manual_only:
        sys.stderr.write(
            "Headless / Manual mode: After approving in any browser, copy the full redirected URL\n"
            "(even if the browser says 'This site can't be reached' at 127.0.0.1) and paste it below:\n"
        )
        sys.stderr.flush()
        pasted = input("Paste redirect URL or authorization code: ")
        result["code"] = _extract_code_from_input(pasted)
    else:
        sys.stderr.write(
            "Waiting for browser callback on 127.0.0.1...\n"
            "(Headless / Termux tip: If you opened the link on another device, paste the redirected "
            "http://127.0.0.1:... URL here and press Enter.)\n"
        )
        sys.stderr.flush()

        if sys.stdin.isatty():
            def _stdin_listener():
                try:
                    line = sys.stdin.readline()
                    code = _extract_code_from_input(line)
                    if code and result["code"] is None:
                        result["code"] = code
                except Exception:
                    return

            t = threading.Thread(target=_stdin_listener, daemon=True)
            t.start()

        assert server is not None
        try:
            while result["code"] is None and result["error"] is None:
                server.handle_request()
        except KeyboardInterrupt:
            server.server_close()
            sys.stderr.write("\nSetup cancelled.\n")
            return 130
        server.server_close()

    if result["error"]:
        sys.stderr.write(f"Authorization failed: {result['error']}\n")
        return 1
    if not result["code"]:
        sys.stderr.write("Error: No authorization code received.\n")
        return 1

    body = urllib.parse.urlencode({
        "code": result["code"],
        "client_id": cid,
        "client_secret": csec,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode("utf-8")

    req = urllib.request.Request(token_uri, data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            tok = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="ignore")
        sys.stderr.write(format_google_api_error(err.code, err_body, context="Token exchange") + "\n")
        return 1

    refresh_tok = tok.get("refresh_token", "")
    token_data = {
        "access_token": tok["access_token"],
        "refresh_token": refresh_tok,
        "token_uri": token_uri,
        "client_id": cid,
        "client_secret": csec,
        "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60,
    }

    secure_write_file(token_path, json.dumps(token_data, indent=2) + "\n")
    sys.stderr.write(f"\nSaved OAuth token securely (0600) to: {token_path}\n")

    blogs = _discover_blogs(tok["access_token"])
    chosen_blog_id = ""
    if blogs:
        sys.stderr.write("\nDiscovered Google Blogger blogs on your account:\n")
        for idx, b in enumerate(blogs, 1):
            sys.stderr.write(f"  [{idx}] {b['name']}  (BLOGGER_BLOG_ID={b['id']}, URL={b['url']})\n")
        chosen_blog_id = blogs[0]["id"]
        if len(blogs) > 1 and sys.stdin.isatty() and not manual_only:
            choice = input(f"Select default blog [1-{len(blogs)}] (default 1): ").strip()
            if choice.isdigit() and 1 <= int(choice) <= len(blogs):
                chosen_blog_id = blogs[int(choice) - 1]["id"]

        cfg_env_path = token_path.parent / "config.env"
        if not cfg_env_path.is_file():
            secure_write_file(cfg_env_path, f"BLOGGER_BLOG_ID={chosen_blog_id}\n")
            sys.stderr.write(f"Saved default BLOGGER_BLOG_ID={chosen_blog_id} to: {cfg_env_path}\n")

    if print_env:
        sys.stdout.write(
            "\n# Copy-paste .env / MCP environment snippet:\n"
            f"BLOGGER_BLOG_ID={chosen_blog_id or 'YOUR_NUMERIC_BLOG_ID'}\n"
            f"BLOGGER_CLIENT_ID={cid}\n"
            f"BLOGGER_CLIENT_SECRET={csec}\n"
            f"BLOGGER_REFRESH_TOKEN={refresh_tok}\n"
        )
        sys.stdout.flush()
    else:
        sys.stderr.write(
            "\nSetup complete! Pass `--print-env` anytime if you also want a standalone `.env` snippet.\n"
        )
    sys.stderr.flush()
    return 0


def build_auth_arg_parser(prog: str = "msa-blogger-mcp auth") -> argparse.ArgumentParser:
    settings = load_settings()
    default_cfg_dir = get_default_os_config_dir()
    default_tok = default_cfg_dir / "token.json"
    default_creds = settings["credentials_file"]
    if not Path(default_creds).is_file():
        default_creds = default_cfg_dir / "credentials.json"

    parser = argparse.ArgumentParser(
        prog=prog,
        description="Guided 2-minute Google Blogger OAuth2 setup (saves 0600 credentials in ~/.config/msa-blogger-mcp/).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--credentials",
        type=Path,
        default=default_creds,
        help=f"Path to Google OAuth credentials.json (default: {default_creds})",
    )
    parser.add_argument(
        "--token",
        type=Path,
        default=default_tok,
        help=f"Destination path for token.json with 0600 permissions (default: {default_tok})",
    )
    parser.add_argument("--client-id", default="", help="Google OAuth Client ID (optional alternative to credentials.json).")
    parser.add_argument("--client-secret", default="", help="Google OAuth Client Secret (optional alternative to credentials.json).")
    parser.add_argument("--no-browser", action="store_true", help="Do not launch a browser automatically.")
    parser.add_argument(
        "--manual",
        action="store_true",
        help="Headless / Termux copy-paste mode (paste redirect URL from any browser).",
    )
    parser.add_argument(
        "--print-env",
        action="store_true",
        help="Print ready-to-copy .env / MCP environment variable lines after login.",
    )
    return parser


def main(argv: Optional[List[str]] = None, prog: str = "msa-blogger-mcp-auth") -> None:
    parser = build_auth_arg_parser(prog=prog)
    args = parser.parse_args(argv)
    rc = run_oauth_flow(
        credentials_path=args.credentials.expanduser().resolve(),
        token_path=args.token.expanduser().resolve(),
        open_browser=not args.no_browser,
        manual_only=args.manual,
        client_id=args.client_id,
        client_secret=args.client_secret,
        print_env=args.print_env,
    )
    sys.exit(rc)


if __name__ == "__main__":
    main()
