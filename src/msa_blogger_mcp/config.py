"""Cross-platform, environment-first configuration loader for msa-blogger-mcp."""

import json
import os
import sys
from pathlib import Path
from typing import Dict, Tuple


def get_default_os_config_dir() -> Path:
    """Return ~/.config/msa-blogger-mcp (or $XDG_CONFIG_HOME/msa-blogger-mcp) across Windows, macOS, Linux & Termux."""
    xdg = os.getenv("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return (Path(xdg).expanduser() / "msa-blogger-mcp").resolve()
    return (Path.home() / ".config" / "msa-blogger-mcp").resolve()


def _parse_dotenv(env_path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not env_path.is_file():
        return values
    try:
        with env_path.open("r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].strip()
                key, val = line.split("=", 1)
                values[key.strip()] = val.strip().strip('"').strip("'")
    except OSError:
        return values
    return values


def _parse_blog_aliases(raw: str, aliases_file: Path) -> Dict[str, str]:
    """Parse blog aliases from BLOGGER_BLOG_ALIASES (JSON or k=v,k2=v2) merged with optional aliases.json."""
    aliases: Dict[str, str] = {}
    if aliases_file.is_file():
        try:
            loaded = json.loads(aliases_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for k, v in loaded.items():
                    ks, vs = str(k).strip(), str(v).strip()
                    if ks and vs:
                        aliases[ks] = vs
        except Exception:
            pass

    text = (raw or "").strip()
    if not text:
        return aliases

    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    ks, vs = str(k).strip(), str(v).strip()
                    if ks and vs:
                        aliases[ks] = vs
                return aliases
        except Exception:
            pass

    for pair in text.split(","):
        pair = pair.strip()
        if "=" in pair:
            k, v = pair.split("=", 1)
            ks, vs = k.strip(), v.strip()
            if ks and vs:
                aliases[ks] = vs
        elif ":" in pair:
            k, v = pair.split(":", 1)
            ks, vs = k.strip().strip('"').strip("'"), v.strip().strip('"').strip("'")
            if ks and vs:
                aliases[ks] = vs

    return aliases


def secure_write_file(path: Path, content: str) -> None:
    """Write sensitive file with 0600 permissions where supported by the OS."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    path.write_text(content, encoding="utf-8")
    if sys.platform != "win32":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def resolve_data_dir() -> Path:
    """Resolve storage directory with full backward compatibility."""
    explicit = os.getenv("BLOGGER_DATA_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()

    cwd = Path.cwd()
    if (cwd / ".env").is_file() or (cwd / "token.json").is_file() or (cwd / "credentials.json").is_file():
        return cwd.resolve()

    os_cfg = get_default_os_config_dir()
    if os_cfg.exists():
        return os_cfg

    legacy = (Path.home() / ".msa-blogger-mcp").resolve()
    if legacy.exists():
        return legacy

    return os_cfg


def load_settings() -> Dict[str, object]:
    data_dir = resolve_data_dir()
    os_cfg_dir = get_default_os_config_dir()
    legacy_dir = (Path.home() / ".msa-blogger-mcp").resolve()

    dotenv_values: Dict[str, str] = {}
    explicit_env = os.getenv("BLOGGER_ENV_PATH", "").strip()
    candidate_env_files = []
    if explicit_env:
        candidate_env_files.append(Path(explicit_env).expanduser())
    candidate_env_files.extend([
        Path.cwd() / ".env",
        data_dir / ".env",
        data_dir / "config.env",
        os_cfg_dir / ".env",
        os_cfg_dir / "config.env",
        legacy_dir / ".env",
    ])

    for env_path in candidate_env_files:
        if env_path.is_file():
            dotenv_values = _parse_dotenv(env_path)
            break

    def get_val(name: str, default: str = "") -> str:
        env_v = os.getenv(name)
        if env_v is not None and env_v.strip() != "":
            return env_v.strip()
        return dotenv_values.get(name, default).strip()

    def get_existing_or_default_path(env_name: str, default_filename: str) -> Path:
        raw = get_val(env_name, "")
        if raw:
            return Path(raw).expanduser().resolve()
        for base in (data_dir, os_cfg_dir, legacy_dir):
            cand = base / default_filename
            if cand.is_file():
                return cand.resolve()
        return (data_dir / default_filename).resolve()

    domains_raw = get_val("BLOGGER_BLOG_DOMAINS", "blogspot.com")
    domains: Tuple[str, ...] = tuple(
        d.strip().lower().lstrip(".")
        for d in domains_raw.split(",")
        if d.strip()
    ) or ("blogspot.com",)

    memory_file = get_existing_or_default_path("BLOGGER_MEMORY_PATH", "BLOGGER_MEMORY.md")
    aliases_file = get_existing_or_default_path("BLOGGER_ALIASES_PATH", "aliases.json")
    blog_aliases = _parse_blog_aliases(get_val("BLOGGER_BLOG_ALIASES", ""), aliases_file)

    raw_tmp = get_val("BLOGGER_FB_TMP_DIR", "")
    fb_tmp_dir = Path(raw_tmp).expanduser().resolve() if raw_tmp else (data_dir / "fb_tmp").resolve()

    # Support both IMAGE_GITHUB_* (pluggable bridge) and legacy GITHUB_* seamlessly
    gh_token = get_val("GITHUB_TOKEN", "")
    gh_repo = get_val("GITHUB_REPO", "")
    gh_branch = get_val("GITHUB_BRANCH", "main") or "main"

    image_gh_token = get_val("IMAGE_GITHUB_TOKEN", "") or gh_token
    image_gh_repo = get_val("IMAGE_GITHUB_REPO", "") or gh_repo
    image_gh_branch = get_val("IMAGE_GITHUB_BRANCH", "") or gh_branch
    imgbb_api_key = get_val("IMGBB_API_KEY", "")

    # Support both MCP_HTTP_AUTH_TOKEN and MCP_API_KEY for Streamable HTTP / SSE auth
    http_auth_token = get_val("MCP_HTTP_AUTH_TOKEN", "") or get_val("MCP_API_KEY", "")
    cors_raw = get_val("MCP_CORS_ORIGINS", "")
    cors_origins: Tuple[str, ...] = tuple(
        o.strip().rstrip("/")
        for o in cors_raw.split(",")
        if o.strip() and o.strip() != "*"
    )

    return {
        "data_dir": data_dir,
        "os_config_dir": os_cfg_dir,
        "blog_id": get_val("BLOGGER_BLOG_ID", ""),
        "blog_aliases": blog_aliases,
        "github_token": gh_token,
        "github_repo": gh_repo,
        "github_branch": gh_branch,
        "image_github_token": image_gh_token,
        "image_github_repo": image_gh_repo,
        "image_github_branch": image_gh_branch,
        "imgbb_api_key": imgbb_api_key,
        "blog_domains": domains,
        "credentials_file": get_existing_or_default_path("BLOGGER_CREDENTIALS_PATH", "credentials.json"),
        "token_file": get_existing_or_default_path("BLOGGER_TOKEN_PATH", "token.json"),
        "token_json": get_val("BLOGGER_TOKEN_JSON", ""),
        "client_id": get_val("BLOGGER_CLIENT_ID", ""),
        "client_secret": get_val("BLOGGER_CLIENT_SECRET", ""),
        "refresh_token": get_val("BLOGGER_REFRESH_TOKEN", ""),
        "token_uri": get_val("BLOGGER_TOKEN_URI", "https://oauth2.googleapis.com/token") or "https://oauth2.googleapis.com/token",
        "memory_file": memory_file,
        "memory_backup": Path(f"{memory_file}.bak"),
        "fb_shared_file": get_existing_or_default_path("BLOGGER_FB_SHARED_PATH", "fb_shared.json"),
        "fb_tmp_dir": fb_tmp_dir,
        "mcp_api_key": http_auth_token,
        "mcp_http_auth_token": http_auth_token,
        "mcp_cors_origins": cors_origins,
        "backup_root": get_val("BLOGGER_BACKUP_ROOT", ""),
    }
