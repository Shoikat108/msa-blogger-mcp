#!/usr/bin/env python3
"""Interactive 2-minute OAuth 2.0 setup CLI with PKCE (S256), CSRF state & strict Google endpoint allowlist."""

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
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .client import format_google_api_error
from .config import get_default_os_config_dir, load_settings, secure_write_file
from .security import (
    OAuthSecurityError,
    constant_time_equals,
    generate_oauth_state,
    generate_pkce_pair,
    open_no_redirect,
    validate_google_auth_uri,
    validate_google_token_uri,
)

SCOPE = "https://www.googleapis.com/auth/blogger"
DEFAULT_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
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


def validate_oauth_callback_params(qs: Dict[str, List[str]], expected_state: str) -> str:
    """Validate OAuth2 callback query parameters, enforcing cryptographic state verification."""
    if "error" in qs and qs["error"]:
        raise OAuthSecurityError(f"OAuth provider returned error: {qs['error'][0]}")
    returned_state = (qs.get("state") or [""])[0].strip()
    if not returned_state:
        raise OAuthSecurityError("Missing OAuth 'state' parameter in callback (possible CSRF attempt).")
    if not constant_time_equals(returned_state, expected_state):
        raise OAuthSecurityError("OAuth 'state' parameter mismatch (possible CSRF attempt).")
    code = (qs.get("code") or [""])[0].strip()
    if not code:
        raise OAuthSecurityError("Missing authorization 'code' in callback.")
    return code


def extract_verified_code_from_redirect(raw_input: str, expected_state: str) -> str:
    """Parse a pasted redirect URL and strictly verify the returned OAuth state token."""
    text = raw_input.strip()
    if not text:
        raise OAuthSecurityError("Empty redirect URL input.")
    parsed = urllib.parse.urlparse(text)
    query_str = parsed.query if parsed.query else (text.split("?", 1)[1] if "?" in text else "")
    if not query_str:
        raise OAuthSecurityError(
            "Paste the full redirect URL containing both 'code' and 'state' query parameters to complete state verification."
        )
    qs = urllib.parse.parse_qs(query_str)
    return validate_oauth_callback_params(qs, expected_state)


def build_authorization_url(
    client_id: str,
    redirect_uri: str,
    auth_uri: str,
    state: str,
    code_challenge: str,
) -> str:
    """Construct an allowlist-verified Google OAuth2 authorization URL with state and S256 PKCE."""
    safe_auth_uri = validate_google_auth_uri(auth_uri)
    params = urllib.parse.urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    })
    return f"{safe_auth_uri}?{params}"


def exchange_code_for_tokens(
    token_uri: str,
    code: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code_verifier: str,
) -> Dict[str, Any]:
    """Exchange an authorization code + PKCE code_verifier at the allowlisted Google token endpoint (no redirects)."""
    safe_token_uri = validate_google_token_uri(token_uri)
    body = urllib.parse.urlencode({
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }).encode("utf-8")

    req = urllib.request.Request(
        safe_token_uri,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with open_no_redirect(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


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
        auth_uri = validate_google_auth_uri(str(client.get("auth_uri", DEFAULT_AUTH_URI)))
        token_uri = validate_google_token_uri(str(client.get("token_uri", DEFAULT_TOKEN_URI)))
        return (
            str(client["client_id"]).strip(),
            str(client["client_secret"]).strip(),
            auth_uri,
            token_uri,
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
        auth_uri = validate_google_auth_uri(str(client.get("auth_uri", DEFAULT_AUTH_URI)))
        token_uri = validate_google_token_uri(str(client.get("token_uri", DEFAULT_TOKEN_URI)))
        return (
            str(client["client_id"]).strip(),
            str(client["client_secret"]).strip(),
            auth_uri,
            token_uri,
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
        with open_no_redirect(req, timeout=15) as resp:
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

    expected_state = generate_oauth_state()
    code_verifier, code_challenge = generate_pkce_pair()
    result: Dict[str, Optional[str]] = {"code": None, "error": None}
    server: Optional[HTTPServer] = None

    if manual_only:
        redirect_uri = "http://127.0.0.1:8085"
    else:
        class OAuthCallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                if not qs:
                    self.send_response(404)
                    self.end_headers()
                    return
                try:
                    verified_code = validate_oauth_callback_params(qs, expected_state)
                except OAuthSecurityError as sec_err:
                    result["error"] = str(sec_err)
                    self.send_response(400)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(b"Authorization rejected: invalid or missing state parameter.")
                    return

                result["code"] = verified_code
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(
                    b"<h2>msa-blogger-mcp: Authorization successful!</h2>"
                    b"<p>You can close this browser tab and return to your terminal.</p>"
                )

            def log_message(self, fmt, *args):
                return

        server = HTTPServer(("127.0.0.1", 0), OAuthCallbackHandler)
        server.timeout = 0.5
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}"

    auth_url = build_authorization_url(
        client_id=cid,
        redirect_uri=redirect_uri,
        auth_uri=auth_uri,
        state=expected_state,
        code_challenge=code_challenge,
    )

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
            "(including both code and state query params) and paste it below:\n"
        )
        sys.stderr.flush()
        pasted = input("Paste full redirect URL: ")
        try:
            result["code"] = extract_verified_code_from_redirect(pasted, expected_state)
        except OAuthSecurityError as sec_err:
            result["error"] = str(sec_err)
    else:
        sys.stderr.write(
            "Waiting for browser callback on 127.0.0.1...\n"
            "(Headless / Termux tip: If you opened the link on another device, paste the full redirected "
            "http://127.0.0.1:... URL here and press Enter.)\n"
        )
        sys.stderr.flush()

        if sys.stdin.isatty():
            def _stdin_listener():
                try:
                    line = sys.stdin.readline()
                    if not line.strip():
                        return
                    try:
                        verified = extract_verified_code_from_redirect(line, expected_state)
                        if result["code"] is None:
                            result["code"] = verified
                    except OAuthSecurityError as sec_err:
                        if result["error"] is None:
                            result["error"] = str(sec_err)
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

    try:
        tok = exchange_code_for_tokens(
            token_uri=token_uri,
            code=result["code"],
            client_id=cid,
            client_secret=csec,
            redirect_uri=redirect_uri,
            code_verifier=code_verifier,
        )
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="ignore")
        sys.stderr.write(format_google_api_error(err.code, err_body, context="Token exchange") + "\n")
        return 1
    except OAuthSecurityError as sec_err:
        sys.stderr.write(f"Token exchange blocked: {sec_err}\n")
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
