"""Cross-platform, environment-first configuration loader for msa-blogger-mcp."""

import os
from pathlib import Path
from typing import Dict, Tuple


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
                key, val = line.split("=", 1)
                values[key.strip()] = val.strip().strip('"').strip("'")
    except OSError:
        return values
    return values


def resolve_data_dir() -> Path:
    explicit = os.getenv("BLOGGER_DATA_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()

    cwd = Path.cwd()
    if (cwd / ".env").is_file() or (cwd / "token.json").is_file() or (cwd / "credentials.json").is_file():
        return cwd

    return (Path.home() / ".msa-blogger-mcp").resolve()


def load_settings() -> Dict[str, object]:
    data_dir = resolve_data_dir()

    dotenv_values: Dict[str, str] = {}
    explicit_env = os.getenv("BLOGGER_ENV_PATH", "").strip()
    candidate_env_files = []
    if explicit_env:
        candidate_env_files.append(Path(explicit_env).expanduser())
    candidate_env_files.extend([
        Path.cwd() / ".env",
        data_dir / ".env",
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

    def get_path(env_name: str, default_filename: str) -> Path:
        raw = get_val(env_name, "")
        if raw:
            return Path(raw).expanduser().resolve()
        return data_dir / default_filename

    domains_raw = get_val("BLOGGER_BLOG_DOMAINS", "blogspot.com")
    domains: Tuple[str, ...] = tuple(
        d.strip().lower().lstrip(".")
        for d in domains_raw.split(",")
        if d.strip()
    ) or ("blogspot.com",)

    memory_file = get_path("BLOGGER_MEMORY_PATH", "BLOGGER_MEMORY.md")

    return {
        "data_dir": data_dir,
        "blog_id": get_val("BLOGGER_BLOG_ID", ""),
        "github_token": get_val("GITHUB_TOKEN", ""),
        "github_repo": get_val("GITHUB_REPO", ""),
        "github_branch": get_val("GITHUB_BRANCH", "main") or "main",
        "blog_domains": domains,
        "credentials_file": get_path("BLOGGER_CREDENTIALS_PATH", "credentials.json"),
        "token_file": get_path("BLOGGER_TOKEN_PATH", "token.json"),
        "token_json": get_val("BLOGGER_TOKEN_JSON", ""),
        "client_id": get_val("BLOGGER_CLIENT_ID", ""),
        "client_secret": get_val("BLOGGER_CLIENT_SECRET", ""),
        "refresh_token": get_val("BLOGGER_REFRESH_TOKEN", ""),
        "token_uri": get_val("BLOGGER_TOKEN_URI", "https://oauth2.googleapis.com/token") or "https://oauth2.googleapis.com/token",
        "memory_file": memory_file,
        "memory_backup": Path(f"{memory_file}.bak"),
        "fb_shared_file": get_path("BLOGGER_FB_SHARED_PATH", "fb_shared.json"),
        "fb_tmp_dir": get_path("BLOGGER_FB_TMP_DIR", "fb_tmp"),
        "mcp_api_key": get_val("MCP_API_KEY", ""),
    }
