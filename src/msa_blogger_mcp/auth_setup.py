#!/usr/bin/env python3
"""Interactive OAuth 2.0 setup helper for msa-blogger-mcp (Google Blogger API v3)."""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from . import __version__
from .config import load_settings

SCOPE = "https://www.googleapis.com/auth/blogger"


def run_oauth_flow(credentials_path: Path, token_path: Path, open_browser: bool = True) -> int:
    if not credentials_path.is_file():
        print(
            f"Error: OAuth client file not found at: {credentials_path}\n"
            "Download your Google Cloud OAuth Desktop client JSON (credentials.json) and pass "
            "--credentials /path/to/credentials.json or place it in your BLOGGER_DATA_DIR.",
            file=sys.stderr,
            flush=True,
        )
        return 1

    with credentials_path.open("r", encoding="utf-8") as fh:
        cfg = json.load(fh)

    client = cfg.get("installed") or cfg.get("web")
    if not client or "client_id" not in client or "client_secret" not in client:
        print("Error: Invalid Google OAuth credentials.json format.", file=sys.stderr, flush=True)
        return 1

    client_id = client["client_id"]
    client_secret = client["client_secret"]
    auth_uri = client.get("auth_uri", "https://accounts.google.com/o/oauth2/auth")
    token_uri = client.get("token_uri", "https://oauth2.googleapis.com/token")

    result = {"code": None, "error": None}

    class OAuthCallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" in qs:
                result["code"] = qs["code"][0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    b"<h2>Authentication successful! You can close this tab and return to your terminal.</h2>"
                )
            elif "error" in qs:
                result["error"] = qs["error"][0]
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"Authentication failed.")
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, fmt, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), OAuthCallbackHandler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}"

    params = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
    })
    auth_url = f"{auth_uri}?{params}"

    print("\nOpen the following URL in your browser to authorize Google Blogger access:\n", flush=True)
    print(f"{auth_url}\n", flush=True)

    if open_browser:
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass

    while result["code"] is None and result["error"] is None:
        server.handle_request()
    server.server_close()

    if result["error"]:
        print(f"Authentication failed: {result['error']}", file=sys.stderr, flush=True)
        return 1

    body = urllib.parse.urlencode({
        "code": result["code"],
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode("utf-8")

    req = urllib.request.Request(token_uri, data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            tok = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        print(
            f"Token exchange error ({err.code}): {err.read().decode('utf-8', errors='ignore')}",
            file=sys.stderr,
            flush=True,
        )
        return 1

    token_data = {
        "access_token": tok["access_token"],
        "refresh_token": tok.get("refresh_token"),
        "token_uri": token_uri,
        "client_id": client_id,
        "client_secret": client_secret,
        "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60,
    }

    token_path.parent.mkdir(parents=True, exist_ok=True)
    with token_path.open("w", encoding="utf-8") as fh:
        json.dump(token_data, fh, indent=2)
    try:
        os.chmod(token_path, 0o600)
    except OSError:
        pass

    print(f"Success! OAuth token saved locally to: {token_path}", flush=True)
    return 0


def main() -> None:
    settings = load_settings()
    parser = argparse.ArgumentParser(
        prog="msa-blogger-mcp-auth",
        description="Authorize Google Blogger API v3 and generate a local OAuth token.json.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--credentials",
        type=Path,
        default=settings["credentials_file"],
        help=f"Path to Google OAuth credentials.json (default: {settings['credentials_file']})",
    )
    parser.add_argument(
        "--token",
        type=Path,
        default=settings["token_file"],
        help=f"Destination path for token.json (default: {settings['token_file']})",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the OAuth URL without automatically launching a browser.",
    )
    args = parser.parse_args()
    sys.exit(run_oauth_flow(args.credentials, args.token, open_browser=not args.no_browser))


if __name__ == "__main__":
    main()
