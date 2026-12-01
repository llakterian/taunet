"""Shared constants and runtime configuration for Taunet."""

import os
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env_file() -> None:
    """Read ROOT/.env for local secrets. The file is gitignored.

    Real environment variables always win, so a shell export can override a
    stale value in the file. No third-party dependency is needed.
    """
    p = ROOT / ".env"
    if not p.is_file():
        return
    try:
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


_load_env_file()

USER_AGENT = "Taunet/1.0 (+contact: lakterian9@gmail.com)"
CONTACT = "lakterian9@gmail.com"
VERSION = "1.0"

# Default locations (overridable via env).
DB_PATH_ENV = "TAUNET_DB"
CONFIG_PATH_ENV = "TAUNET_CONFIG"
DEFAULT_DB = str(ROOT / "taunet.db")
# The checked-in config lives inside the package directory. The old root path
# was wrong, which silently disabled every watchlist.
DEFAULT_CONFIG = str(ROOT / "taunet" / "taunet.toml")
RESEARCHER_CONFIG = str(ROOT / "researcher.toml")

# Global rate-limit windows.
DEFAULT_REQUESTS_PER_MIN = 10
MIN_BACKOFF_S = 1.0
MAX_BACKOFF_S = 60.0
MAX_RETRIES = 5

# Network timeouts (seconds): be polite and passive.
DEFAULT_TIMEOUT = 10.0
MAX_REDIRECTS = 1  # security.txt allows a single redirect.

# Owner profile tags used for relevance fit in ranking.
DEFAULT_PROFILE_TAGS = [
    "smart-contract-arithmetic",
    "oracle-price-manipulation",
    "access-control",
    "web2-appsec",
    "ai-agents-mcp",
    "flutter-mobile",
]

_DEFAULT_CONFIG = {
    "profile": {"tags": DEFAULT_PROFILE_TAGS},
    "github": {"token_env": "GITHUB_TOKEN", "requests_per_min": 10},
    "telegram": {
        "bot_token_env": "TELEGRAM_BOT_TOKEN",
        "chat_id_env": "TELEGRAM_CHAT_ID",
    },
    "security_txt": {
        "roots": [],
        "tranco_top": 0,
    },
    "governance": {
        "forums": [],
        "rss": [],
    },
    "deploys": {"deployer_addresses": [], "blockscout_networks": []},
    "scopes_repos": [],
    # Digest settings
    "digest": {
        "min_score": 0.15,
        "delta": False,
    },
    # Quarantine: number of consecutive SOURCE_DEGRADED alerts before a module
    # is quarantined for 24 hours.
    "quarantine_runs": 3,
}


class Config:
    """Loaded from taunet.toml (never holds secrets) plus env vars."""

    def __init__(self, data: dict, config_path: str | None = None):
        self._data = data
        self.config_path = config_path
        root = self._data.get("bounty_taunet", self._data)
        profile = root.get("profile", {})
        # Accept both the documented `tags` key and the `tag` spelling that
        # ships in taunet.toml, so a custom profile never silently disappears.
        tags = profile.get("tags") or profile.get("tag") or DEFAULT_PROFILE_TAGS
        self.profile_tags = list(tags)
        self.digest_since_days = int(root.get("digest_since_days", 7))

    #: env-backed secrets:
    @staticmethod
    def _env(name: str) -> str | None:
        val = os.getenv(name)
        return val if val else None

    @property
    def github_token(self) -> str | None:
        env = self._data.get("github", {}).get("token_env", "GITHUB_TOKEN")
        return self._env(env)

    @property
    def github_requests_per_min(self) -> int:
        return int(self._data.get("github", {}).get("requests_per_min", 10))

    @property
    def telegram_bot_token(self) -> str | None:
        tg = self._data.get("telegram", {})
        env = tg.get("bot_token_env") or tg.get("token_env") or "TELEGRAM_BOT_TOKEN"
        return self._env(env)

    @property
    def telegram_chat_id(self) -> str | None:
        env = self._data.get("telegram", {}).get("chat_id_env", "TELEGRAM_CHAT_ID")
        return self._env(env)

    @property
    def security_txt_roots(self) -> list[str]:
        return list(self._data.get("security_txt", {}).get("roots", []))

    @property
    def tranco_top(self) -> int:
        return int(self._data.get("security_txt", {}).get("tranco_top", 0))

    @property
    def governance_forums(self) -> list[str]:
        return list(self._data.get("governance", {}).get("forums", []))

    @property
    def governance_rss(self) -> list[str]:
        return list(self._data.get("governance", {}).get("rss", []))

    @property
    def deployer_addresses(self) -> list[str]:
        return [a.lower() for a in self._data.get("deploys", {}).get("deployer_addresses", [])]

    @property
    def blockscout_networks(self) -> list[str]:
        return list(self._data.get("deploys", {}).get("blockscout_networks", []))

    @property
    def scopes_repos(self) -> list[str]:
        return list(self._data.get("scopes_repos", []))

    @property
    def digest_min_score(self) -> float:
        """Programs with score below this are suppressed from the digest."""
        return float(self._data.get("digest", {}).get("min_score", 0.15))

    @property
    def digest_delta(self) -> bool:
        """If True, only show programs not yet sent in a previous digest."""
        return bool(self._data.get("digest", {}).get("delta", False))

    @property
    def quarantine_runs(self) -> int:
        """Consecutive SOURCE_DEGRADED alerts before a module is quarantined."""
        return int(self._data.get("quarantine_runs", 3))


def load_researcher(path: str | None = None) -> "Researcher":
    """Load the researcher profile. Falls back to the shipped defaults."""
    cfg_path = path or os.getenv("TAUNET_RESEARCHER_CONFIG") or RESEARCHER_CONFIG
    data: dict = {}
    p = Path(cfg_path)
    if p.is_file():
        try:
            with open(p, "rb") as fh:
                data = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError):
            data = {}
    return Researcher(data, str(p))


class Researcher:
    """Who is hunting, where they live, and how they can be paid."""

    def __init__(self, data: dict, config_path: str | None = None):
        self._data = data
        self.path = config_path
        prof = data.get("profile", {})
        self.scope_name = str(prof.get("scope", "default"))
        self.jurisdiction = str(prof.get("jurisdiction", "") or "")
        self.timezone = str(prof.get("timezone", "") or "")
        self.languages = list(prof.get("languages", []) or [])
        self.payment_rails = list(prof.get("payment_rails", []) or [])
        self.fit_tags = list(prof.get("fit_tags", []) or [])
        self.reachable_platforms = list(prof.get("reachable_platforms", []) or [])
        pen = data.get("penalties", {})
        self.reachability_penalty = float(pen.get("reachability_penalty", 0.6))
        self.unverified_ceiling = float(pen.get("unverified_ceiling", 0.8))


def load_config(path: str | None = None) -> Config:
    cfg_path = path or os.getenv(CONFIG_PATH_ENV) or DEFAULT_CONFIG
    data: dict = _DEFAULT_CONFIG
    p = Path(cfg_path)
    if p.exists():
        with open(p, "rb") as fh:
            data = tomllib.load(fh)
    return Config(data, str(p))


def db_path() -> str:
    return os.getenv(DB_PATH_ENV) or DEFAULT_DB