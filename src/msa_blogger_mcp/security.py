"""Core security primitives: SSRF-safe IP-pinned HTTP, OAuth PKCE/allowlist, symlink-safe I/O & image validation."""

import base64
import hashlib
import hmac
import http.client
import ipaddress
import os
import re
import secrets
import socket
import ssl
import stat
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Tuple

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_AUDIT_HTML_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_REDIRECT_HOPS = 5

ALLOWED_GOOGLE_AUTH_URIS = (
    "https://accounts.google.com/o/oauth2/v2/auth",
    "https://accounts.google.com/o/oauth2/auth",
)
ALLOWED_GOOGLE_TOKEN_URIS = (
    "https://oauth2.googleapis.com/token",
)

_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_BENCHMARK_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_IETF_PROTO_NETWORK = ipaddress.ip_network("192.0.0.0/24")

# OS-level root symlinks (e.g. macOS /var -> /private/var, /tmp -> /private/tmp, Android /sdcard -> /storage/emulated/0)
_KNOWN_OS_ROOT_SYMLINKS = {"/var", "/tmp", "/etc", "/bin", "/sbin", "/lib", "/lib64", "/sdcard"}

_REAL_URLOPEN = urllib.request.urlopen


class SSRFError(ValueError):
    """Raised when an outbound URL violates SSRF scheme, DNS, IP, redirect, or size restrictions."""


class FileSecurityError(ValueError):
    """Raised when a file operation violates symlink, containment, size, or content-type checks."""


class OAuthSecurityError(ValueError):
    """Raised when an OAuth endpoint, state, or redirect check fails security validation."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP {code} redirect blocked on credential/API request",
            headers,
            fp,
        )


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def open_no_redirect(req: urllib.request.Request, timeout: int = 30):
    """Open an HTTP request with automatic 3xx redirects disabled (while staying unittest-mock compatible)."""
    if urllib.request.urlopen is not _REAL_URLOPEN:
        resp = urllib.request.urlopen(req, timeout=timeout)
        status = getattr(resp, "status", 200)
        if isinstance(status, int) and 300 <= status < 400:
            raise OAuthSecurityError(f"HTTP {status} redirect blocked on credential/API request.")
        return resp
    return _NO_REDIRECT_OPENER.open(req, timeout=timeout)


def constant_time_equals(a: str, b: str) -> bool:
    """Compare two secret strings in constant time to prevent timing side channels."""
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# ---------------------------------------------------------------------------
# OAuth Endpoint Allowlist, State & PKCE (S256)
# ---------------------------------------------------------------------------


def validate_google_auth_uri(uri: str) -> str:
    """Enforce strict HTTPS allowlist of official Google OAuth authorization endpoints."""
    clean = (uri or "").strip()
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme != "https" or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise OAuthSecurityError(f"Rejected untrusted OAuth auth_uri: {clean!r}. Only official HTTPS Google endpoints are allowed.")
    normalized = f"https://{(parsed.hostname or '').lower()}{parsed.path}"
    if parsed.port not in (None, 443) or normalized not in ALLOWED_GOOGLE_AUTH_URIS:
        raise OAuthSecurityError(
            f"Rejected non-Google OAuth auth_uri: {clean!r}. Allowed: {', '.join(ALLOWED_GOOGLE_AUTH_URIS)}"
        )
    return normalized


def validate_google_token_uri(uri: str) -> str:
    """Enforce strict HTTPS allowlist of official Google OAuth token endpoints."""
    clean = (uri or "").strip()
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme != "https" or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise OAuthSecurityError(f"Rejected untrusted OAuth token_uri: {clean!r}. Only official HTTPS Google token endpoint is allowed.")
    normalized = f"https://{(parsed.hostname or '').lower()}{parsed.path}"
    if parsed.port not in (None, 443) or normalized not in ALLOWED_GOOGLE_TOKEN_URIS:
        raise OAuthSecurityError(
            f"Rejected non-Google OAuth token_uri: {clean!r}. Allowed: {', '.join(ALLOWED_GOOGLE_TOKEN_URIS)}"
        )
    return normalized


def generate_oauth_state() -> str:
    """Generate a cryptographically secure OAuth2 CSRF state token."""
    return secrets.token_urlsafe(32)


def generate_pkce_pair() -> Tuple[str, str]:
    """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge) pair."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


# ---------------------------------------------------------------------------
# Symlink Protection, Atomic Writes & Magic-Byte Image Validation
# ---------------------------------------------------------------------------


def assert_no_symlink_in_path(path: Path, check_target: bool = True) -> None:
    """
    Reject symlinks on the target file and any user-controlled parent path component.
    Allows well-known OS root symlinks (e.g. macOS /var -> /private/var, /tmp -> /private/tmp).
    """
    expanded = path.expanduser()
    abs_path = Path(os.path.abspath(str(expanded)))

    # Check every ancestor from root downward
    chain: List[Path] = list(reversed(abs_path.parents))
    if check_target:
        chain.append(abs_path)

    for idx, node in enumerate(chain):
        is_target = check_target and (idx == len(chain) - 1)
        if not os.path.lexists(node):
            continue
        if os.path.islink(node):
            posix = node.as_posix().lower()
            if not is_target and posix in _KNOWN_OS_ROOT_SYMLINKS:
                continue
            raise FileSecurityError(f"Symlinks are not permitted in path: {node}")


def detect_image_format(data: bytes) -> Optional[str]:
    """
    Inspect actual file content/magic bytes (never trust file extensions alone).
    Returns 'png', 'jpeg', 'webp', 'gif', 'svg', or None.
    """
    if not data or len(data) < 6:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"

    # Strict XML check for SVG (reject DTD/ENTITY declarations to prevent XXE/Billion Laughs)
    head = data[:512].lstrip()
    if head.startswith((b"<svg", b"<?xml", b"<!--")):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return None
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.IGNORECASE):
            return None
        try:
            root = ET.fromstring(text.strip())
        except ET.ParseError:
            return None
        local_tag = root.tag.split("}", 1)[-1].lower()
        if local_tag == "svg":
            return "svg"
    return None


def read_validated_local_image(raw_path: str, max_bytes: int = MAX_IMAGE_BYTES) -> Tuple[Path, bytes, str]:
    """
    Safely read a local image file:
    - Rejects symlinks on file and parent components (plus O_NOFOLLOW open).
    - Enforces regular file check and strict max_bytes cap (default 10 MB).
    - Validates actual magic bytes (PNG/JPEG/WebP/GIF) or strict XML SVG.
    """
    if not raw_path or not raw_path.strip():
        raise FileSecurityError("Image file path cannot be empty.")
    if "\x00" in raw_path:
        raise FileSecurityError("Invalid null byte in image path.")

    p = Path(raw_path.strip()).expanduser()
    assert_no_symlink_in_path(p, check_target=True)

    abs_p = Path(os.path.abspath(str(p)))
    if not os.path.lexists(abs_p):
        raise FileNotFoundError(f"Image file not found: {raw_path}")

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(abs_p), flags)
    except OSError as err:
        raise FileSecurityError(f"Cannot safely open image file {raw_path!r}: {err}") from err

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FileSecurityError(f"Refusing non-regular file: {raw_path}")
        if st.st_size > max_bytes:
            raise FileSecurityError(
                f"Image file exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB ({st.st_size} bytes)."
            )
        chunks: List[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 65536)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise FileSecurityError(f"Image file exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB.")
            chunks.append(buf)
        raw_bytes = b"".join(chunks)
    finally:
        os.close(fd)

    fmt = detect_image_format(raw_bytes)
    if fmt is None:
        raise FileSecurityError(
            "Unsupported or invalid image content. File magic bytes must match PNG, JPEG, WebP, GIF, or valid SVG XML."
        )
    return abs_p, raw_bytes, fmt


def safe_delete_fb_tmp_image(cleanup_path: str, fb_tmp_dir: Path) -> Tuple[bool, str]:
    """
    Restrict mark_fb_shared file cleanup strictly to regular image files inside fb_tmp_dir.
    Blocks symlinks, '..' traversal, paths outside fb_tmp_dir, and non-image files.
    """
    if not cleanup_path or not cleanup_path.strip():
        return False, ""
    if "\x00" in cleanup_path:
        raise FileSecurityError("Invalid null byte in cleanup_image_path.")

    norm_parts = re.split(r"[\\/]+", cleanup_path.strip())
    if ".." in norm_parts:
        raise FileSecurityError("Path traversal ('..') is not allowed in cleanup_image_path.")

    base_abs = Path(os.path.abspath(str(fb_tmp_dir.expanduser())))
    assert_no_symlink_in_path(base_abs, check_target=True)
    base_resolved = base_abs.resolve()

    raw_p = Path(cleanup_path.strip()).expanduser()
    candidate_abs = Path(os.path.abspath(str(raw_p))) if raw_p.is_absolute() else Path(os.path.abspath(str(base_resolved / raw_p)))
    assert_no_symlink_in_path(candidate_abs, check_target=True)
    candidate_resolved = candidate_abs.resolve()

    try:
        rel = candidate_resolved.relative_to(base_resolved)
    except ValueError as exc:
        raise FileSecurityError(
            f"cleanup_image_path must reside strictly inside fb_tmp ({base_resolved}); refusing to delete outside path."
        ) from exc

    if not rel.parts:
        raise FileSecurityError("Refusing to delete the fb_tmp directory itself.")

    if not os.path.lexists(candidate_resolved):
        return False, ""

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(candidate_resolved), flags)
    except OSError as err:
        raise FileSecurityError(f"Refusing to delete unsafe or symlinked file: {err}") from err

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FileSecurityError("Refusing to delete non-regular file in fb_tmp.")
        head = os.read(fd, 512)
    finally:
        os.close(fd)

    fmt = detect_image_format(head)
    if fmt not in ("png", "jpeg", "webp", "gif"):
        raise FileSecurityError("Refusing to delete non-image file in fb_tmp (magic bytes must be PNG/JPEG/WebP/GIF).")

    candidate_resolved.unlink()
    return True, " Temporary local image deleted."


def atomic_write_no_symlink(dest: Path, content: str, mode: int = 0o644) -> None:
    """
    Atomically write text to dest while rejecting symlinks on parent directories and dest itself.
    Uses O_CREAT | O_EXCL | O_NOFOLLOW temp file in the verified directory + os.replace().
    """
    assert_no_symlink_in_path(dest, check_target=True)
    parent = Path(os.path.abspath(str(dest.parent)))
    if os.path.lexists(dest):
        lst = os.lstat(dest)
        if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
            raise FileSecurityError(f"Refusing to overwrite symlink or non-regular destination: {dest}")

    tmp_name = f".{dest.name}.{secrets.token_hex(8)}.tmp"
    tmp_path = parent / tmp_name
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(str(tmp_path), open_flags, mode)
    try:
        data = content.encode("utf-8")
        view = memoryview(data)
        written = 0
        while written < len(data):
            written += os.write(fd, view[written:])
        try:
            os.fsync(fd)
        except OSError:
            pass
    except Exception:
        os.close(fd)
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    else:
        os.close(fd)

    try:
        # Final pre-replace symlink verification
        if os.path.lexists(dest) and os.path.islink(dest):
            raise FileSecurityError(f"Refusing to overwrite symlink destination: {dest}")
        os.replace(str(tmp_path), str(dest))
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# SSRF-Safe IP-Pinned HTTP Fetcher (with manual redirect re-validation)
# ---------------------------------------------------------------------------


def is_public_ip(ip_str: str) -> bool:
    """Return True ONLY for globally routable public IPs; block private, loopback, link-local, CGNAT, etc."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False

    if isinstance(ip, ipaddress.IPv4Address):
        if ip in _CGNAT_NETWORK or ip in _BENCHMARK_NETWORK or ip in _IETF_PROTO_NETWORK:
            return False

    return bool(ip.is_global)


def validate_public_url_and_resolve(url: str) -> Tuple[urllib.parse.ParseResult, str, int]:
    """
    Validate URL scheme (http/https only), resolve DNS once, verify EVERY resolved IP is public,
    and return (parsed_url, pinned_ip, port).
    """
    raw = (url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise SSRFError(f"Disallowed URL scheme {scheme!r}; only http and https are permitted.")
    if parsed.username or parsed.password:
        raise SSRFError("URLs containing embedded credentials are not permitted.")

    host = (parsed.hostname or "").strip()
    if not host:
        raise SSRFError("URL is missing a valid hostname.")

    port = parsed.port or (443 if scheme == "https" else 80)
    if not (1 <= port <= 65535):
        raise SSRFError(f"Invalid port number: {port}")

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as err:
        raise SSRFError(f"DNS resolution failed for {host!r}: {err}") from err

    if not infos:
        raise SSRFError(f"DNS resolution returned no addresses for {host!r}.")

    validated_ips: List[str] = []
    for info in infos:
        addr = info[4][0]
        if not is_public_ip(addr):
            raise SSRFError(f"Blocked SSRF target: {host!r} resolved to non-public IP address {addr}.")
        if addr not in validated_ips:
            validated_ips.append(addr)

    return parsed, validated_ips[0], port


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that dials a pre-validated pinned IP while verifying TLS SNI against the real hostname."""

    def __init__(self, pinned_ip: str, sni_host: str, port: int, timeout: int = 20) -> None:
        ctx = ssl.create_default_context()
        super().__init__(host=sni_host, port=port, timeout=timeout, context=ctx)
        self._pinned_ip = pinned_ip
        self._sni_host = sni_host

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(raw_sock, server_hostname=self._sni_host)


def _pinned_single_request(
    parsed: urllib.parse.ParseResult,
    pinned_ip: str,
    port: int,
    headers: Dict[str, str],
    timeout: int,
    max_bytes: int,
) -> Tuple[int, bytes, Dict[str, str]]:
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    target_path = parsed.path or "/"
    if parsed.query:
        target_path += "?" + parsed.query

    default_port = 443 if scheme == "https" else 80
    host_header = host if port == default_port else f"{host}:{port}"
    req_headers = {"Host": host_header}
    for k, v in headers.items():
        if k.lower() != "host":
            req_headers[k] = v

    if scheme == "https":
        conn: http.client.HTTPConnection = _PinnedHTTPSConnection(pinned_ip, host, port, timeout=timeout)
    else:
        conn = http.client.HTTPConnection(pinned_ip, port, timeout=timeout)

    try:
        conn.request("GET", target_path, headers=req_headers)
        resp = conn.getresponse()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        cl = resp_headers.get("content-length", "")
        if cl.isdigit() and int(cl) > max_bytes:
            raise SSRFError(f"Remote response exceeds maximum allowed size of {max_bytes} bytes.")

        chunks: List[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise SSRFError(f"Remote response stream exceeded maximum allowed size of {max_bytes} bytes.")
            chunks.append(chunk)
        return resp.status, b"".join(chunks), resp_headers
    finally:
        conn.close()


def safe_http_fetch(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 20,
    max_bytes: int = MAX_IMAGE_BYTES,
    max_redirects: int = MAX_REDIRECT_HOPS,
) -> Tuple[int, bytes, Dict[str, str], str]:
    """
    SSRF-hardened GET fetcher:
    - Validates http/https scheme, resolves DNS once, and blocks all non-public IPs.
    - Pins connection to validated IP (mitigating DNS rebinding) with proper Host & TLS SNI.
    - Handles redirects manually up to max_redirects, re-validating scheme + DNS + IP on EVERY hop.
    - Enforces strict timeout and streaming byte-size cap.
    """
    current_url = url.strip()
    req_headers = dict(headers or {})

    for hop in range(max_redirects + 1):
        parsed, pinned_ip, port = validate_public_url_and_resolve(current_url)
        status, body, resp_headers = _pinned_single_request(
            parsed=parsed,
            pinned_ip=pinned_ip,
            port=port,
            headers=req_headers,
            timeout=timeout,
            max_bytes=max_bytes,
        )

        if status in (301, 302, 303, 307, 308):
            location = resp_headers.get("location", "").strip()
            if not location:
                return status, body, resp_headers, current_url
            if hop >= max_redirects:
                raise SSRFError(f"Exceeded maximum redirect limit ({max_redirects} hops).")
            current_url = urllib.parse.urljoin(current_url, location)
            continue

        return status, body, resp_headers, current_url

    raise SSRFError(f"Exceeded maximum redirect limit ({max_redirects} hops).")
