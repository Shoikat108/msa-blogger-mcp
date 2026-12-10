"""Cross-platform, environment-first configuration loader for msa-blogger-mcp."""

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

    raw_tmp = get_val("BLOGGER_FB_TMP_DIR", "")
    fb_tmp_dir = Path(raw_tmp).expanduser().resolve() if raw_tmp else (data_dir / "fb_tmp").resolve()

    return {
        "data_dir": data_dir,
        "os_config_dir": os_cfg_dir,
        "blog_id": get_val("BLOGGER_BLOG_ID", ""),
        "github_token": get_val("GITHUB_TOKEN", ""),
        "github_repo": get_val("GITHUB_REPO", ""),
        "github_branch": get_val("GITHUB_BRANCH", "main") or "main",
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
        "mcp_api_key": get_val("MCP_API_KEY", ""),
    }
