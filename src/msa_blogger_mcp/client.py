"""Resilient HTTP & Google Blogger API v3 client with backoff retries and actionable error translation."""

import json
import random
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional, Tuple

from .security import open_no_redirect

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
SAFE_RETRY_METHODS = {"GET", "HEAD", "OPTIONS"}


def log_stderr(message: str) -> None:
    """Write internal diagnostic messages strictly to stderr so MCP stdio framing stays pure."""
    sys.stderr.write(f"[msa-blogger-mcp] {message}\n")
    sys.stderr.flush()


def format_google_api_error(status: int, raw_text: str, context: str = "") -> str:
    """Convert raw Google API / OAuth HTTP errors into actionable, human-readable guidance."""
    reason = ""
    message = ""
    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict):
            if isinstance(parsed.get("error"), dict):
                err_obj = parsed["error"]
                message = str(err_obj.get("message", ""))
                errors = err_obj.get("errors") or []
                if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                    reason = str(errors[0].get("reason", ""))
                if not reason:
                    reason = str(err_obj.get("status", ""))
            elif isinstance(parsed.get("error"), str):
                reason = parsed["error"]
                message = str(parsed.get("error_description", ""))
    except Exception:
        message = (raw_text or "").strip()[:300]

    low_msg = f"{reason} {message} {raw_text}".lower()
    prefix = f"{context}: " if context else ""

    if "invalid_grant" in low_msg:
        return (
            f"{prefix}Google OAuth refresh token has expired or been revoked (invalid_grant). "
            "Fix: Run `msa-blogger-mcp auth` (or `msa-blogger-mcp --setup`) to re-authorize."
        )

    if status == 401 or "invalid credentials" in low_msg or "autherror" in low_msg:
        return (
            f"{prefix}Google OAuth authentication failed (HTTP 401). "
            "Fix: Run `msa-blogger-mcp auth` to refresh your Blogger OAuth token, or verify BLOGGER_REFRESH_TOKEN."
        )

    if status == 403 and (
        "accessnotconfigured" in low_msg
        or "has not been used in project" in low_msg
        or "blogger api has not been used" in low_msg
        or "service_disabled" in low_msg
    ):
        return (
            f"{prefix}Blogger API v3 is not enabled in your Google Cloud project (HTTP 403). "
            "Fix: Open https://console.cloud.google.com/apis/library/blogger.googleapis.com, click Enable, "
            "wait 60 seconds, and retry."
        )

    if status == 403 and ("quotaexceeded" in low_msg or "dailylimitexceeded" in low_msg or "ratelimitexceeded" in low_msg):
        return (
            f"{prefix}Google Blogger API quota or rate limit exceeded (HTTP 403). "
            "Fix: Wait a minute before retrying or review your quota in Google Cloud Console."
        )

    if status == 403:
        detail = f" ({message})" if message else ""
        return (
            f"{prefix}Permission denied by Google Blogger API (HTTP 403){detail}. "
            "Fix: Ensure the authorized Google account has Author/Admin permissions on this blog, or call `list_blogs`."
        )

    if status == 404:
        if "blog" in context.lower() or "blogs/" in low_msg and "/posts" not in context.lower() and "/pages" not in context.lower():
            return (
                f"{prefix}Blog not found (HTTP 404). "
                "Fix: Invalid BLOGGER_BLOG_ID — call `list_blogs` first to discover your valid numeric Blog ID."
            )
        if "page" in context.lower():
            return (
                f"{prefix}Page not found on Blogger (HTTP 404). "
                "Fix: Call `list_pages` to verify the numeric page_id and ensure BLOGGER_BLOG_ID is correct."
            )
        return (
            f"{prefix}Requested Blogger resource was not found (HTTP 404). "
            "Fix: Call `list_posts` (or `list_blogs`) to verify the ID exists on this blog."
        )

    if status == 429:
        return (
            f"{prefix}Google Blogger API rate limit reached (HTTP 429) after automatic retries. "
            "Fix: Pause 30-60 seconds before sending more write/read requests."
        )

    if status >= 500:
        return (
            f"{prefix}Google Blogger API temporary server error (HTTP {status}) after automatic retries. "
            "Fix: Retry the tool call in a few seconds."
        )

    clean_detail = message or (raw_text or "").strip()[:300] or f"HTTP {status}"
    return f"{prefix}Google API error (HTTP {status}): {clean_detail}"


def http_request_with_retry(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    data: Optional[bytes] = None,
    timeout: int = 30,
    max_retries: int = 3,
    base_delay: float = 0.6,
    sleep_fn: Callable[[float], None] = time.sleep,
    idempotent: Optional[bool] = None,
    allow_redirects: bool = False,
) -> Tuple[int, str, Dict[str, str]]:
    """
    Execute an HTTP request with exponential backoff for transient errors ONLY on safe/idempotent methods.
    Non-idempotent write operations (e.g. POST creation) are never automatically retried to prevent duplicate writes.
    Redirects are disabled by default on credential/API requests.
    """
    can_retry = (method.upper() in SAFE_RETRY_METHODS) or (idempotent is True)
    effective_retries = max(0, max_retries) if can_retry else 0
    attempt = 0
    last_exc: Optional[Exception] = None

    while attempt <= effective_retries:
        req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        try:
            ctx_mgr = urllib.request.urlopen(req, timeout=timeout) if allow_redirects else open_no_redirect(req, timeout=timeout)
            with ctx_mgr as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                body_text = resp.read().decode("utf-8", errors="ignore")
                return resp.status, body_text, resp_headers
        except urllib.error.HTTPError as err:
            status = err.code
            resp_headers = {k.lower(): v for k, v in (err.headers.items() if err.headers else [])}
            body_text = err.read().decode("utf-8", errors="ignore")
            if status in RETRYABLE_STATUS_CODES and attempt < effective_retries:
                retry_after = resp_headers.get("retry-after", "")
                if retry_after.isdigit():
                    delay = min(float(retry_after), 15.0)
                else:
                    delay = base_delay * (2 ** attempt) + random.uniform(0.0, 0.15)
                log_stderr(f"Transient HTTP {status} on {method} {url.split('?', 1)[0]}; retrying in {delay:.2f}s (attempt {attempt + 1}/{effective_retries})")
                sleep_fn(delay)
                attempt += 1
                continue
            return status, body_text, resp_headers
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < effective_retries:
                delay = base_delay * (2 ** attempt) + random.uniform(0.0, 0.15)
                log_stderr(f"Transient network error ({exc}) on {method}; retrying in {delay:.2f}s (attempt {attempt + 1}/{effective_retries})")
                sleep_fn(delay)
                attempt += 1
                continue
            raise RuntimeError(
                f"Network connection to API failed after {attempt + 1} attempt(s): {exc}. "
                "Check your internet connection and retry."
            ) from last_exc

    raise RuntimeError(f"Request failed after {effective_retries + 1} attempt(s): {last_exc}")


def blogger_api_json(
    method: str,
    url: str,
    get_token_fn: Callable[[bool], str],
    payload: Optional[Dict[str, Any]] = None,
    context: str = "Blogger API",
    timeout: int = 30,
    max_retries: int = 3,
    base_delay: float = 0.6,
    sleep_fn: Callable[[float], None] = time.sleep,
    idempotent: Optional[bool] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Call Blogger API v3 with automatic 401 token refresh recovery, safe-method 429/5xx backoff,
    disabled redirects, and actionable error formatting.
    """
    token = get_token_fn(False)
    raw_data = None
    if payload is not None:
        raw_data = json.dumps(payload).encode("utf-8")
    elif method in ("POST", "PUT", "PATCH"):
        raw_data = b""

    for refreshed_once in (False, True):
        headers = {"Authorization": f"Bearer {token}"}
        if payload is not None:
            headers["Content-Type"] = "application/json"

        status, text, _ = http_request_with_retry(
            method=method,
            url=url,
            headers=headers,
            data=raw_data,
            timeout=timeout,
            max_retries=max_retries,
            base_delay=base_delay,
            sleep_fn=sleep_fn,
            idempotent=idempotent,
            allow_redirects=False,
        )

        if status == 401 and not refreshed_once:
            log_stderr("Received HTTP 401 from Blogger API; forcing OAuth access token refresh and retrying once.")
            token = get_token_fn(True)
            continue

        if status in (200, 201, 204):
            if not text.strip():
                return {}, None
            try:
                return json.loads(text), None
            except json.JSONDecodeError:
                return {"raw": text}, None

        return None, format_google_api_error(status, text, context=context)

    return None, format_google_api_error(401, "Unauthorized", context=context)
