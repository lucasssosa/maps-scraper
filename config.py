"""
config.py — Centralised Configuration & Environment Management

All settings are loaded from environment variables (via a .env file).
No credentials are hardcoded here. See .env.example for setup instructions.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# ── Load .env file from the project root ────────────────────────────────────
BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")

# ── Proxy (Provider-Agnostic) ────────────────────────────────────────────────
#  Works with Zyte, BrightData, Oxylabs, Smartproxy, etc.
#  Extra headers (e.g. Zyte-IPType) are loaded dynamically from any env var
#  prefixed with PROXY_HEADER_.
PROXY_SERVER: str | None = os.getenv("PROXY_SERVER")
PROXY_USERNAME: str = os.getenv("PROXY_USERNAME", "")
PROXY_PASSWORD: str = os.getenv("PROXY_PASSWORD", "")
PROXY_EXTRA_HEADERS: dict[str, str] = {
    key[len("PROXY_HEADER_"):]: val
    for key, val in os.environ.items()
    if key.startswith("PROXY_HEADER_")
}

# ── Scraper Behaviour ────────────────────────────────────────────────────────
HEADLESS_MODE: bool = os.getenv("HEADLESS_MODE", "true").lower() == "true"
CONCURRENCY_LIMIT: int = int(os.getenv("CONCURRENCY_LIMIT", "2"))
MAX_DEPTH: int = 5
CHECKPOINT_INTERVAL: int = int(os.getenv("CHECKPOINT_INTERVAL", "2"))

# Maximum results a single quadrant can return before we subdivide
MAX_RESULTS_PER_QUADRANT: int = 10

# ── Output Directories ───────────────────────────────────────────────────────
OUTPUTS_DIR: Path = BASE_DIR / "outputs"
LOGS_DIR: Path = BASE_DIR / "logs"
OUTPUTS_DIR.mkdir(exist_ok=True)
LOGS_DIR.mkdir(exist_ok=True)

# ── Browser User-Agent Pool ──────────────────────────────────────────────────
USER_AGENTS: list[str] = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0",
]


def validate_config() -> None:
    """
    Validate required configuration and emit helpful messages on failure.

    Exits the process with exit code 1 if a truly fatal configuration is missing.
    Prints a warning (but continues) if optional settings like proxy are absent.
    """
    if not PROXY_SERVER:
        print(
            "\n⚠️  WARNING: PROXY_SERVER is not configured.\n"
            "   Google Maps aggressively blocks datacenter IPs.\n"
            "   For reliable results, add your proxy to the .env file.\n"
            "   See .env.example for supported providers and format.\n"
        )
