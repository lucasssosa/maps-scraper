"""
utils.py — Cross-Cutting Utilities

Logging configuration, filename generation, and the safe_get accessor
used throughout the project.
"""

import logging
import re
import time
import math
from pathlib import Path
from typing import Any

from config import LOGS_DIR

# ── Logging ──────────────────────────────────────────────────────────────────

def configure_logging() -> None:
    """
    Set up dual-sink logging.

    - Console  → INFO level, human-readable format for real-time progress.
    - Log file → DEBUG level, timestamped file inside /logs for post-mortem analysis.

    Safe to call multiple times (idempotent via handler-count check).
    """
    logger = logging.getLogger("maps_scraper")
    if logger.handlers:
        return  # Already initialised

    logger.setLevel(logging.DEBUG)

    # Console sink
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)-8s] %(message)s", "%H:%M:%S")
    )
    logger.addHandler(console)

    # File sink
    log_path = LOGS_DIR / f"scraper_{time.strftime('%Y%m%d_%H%M%S')}.log"
    file_hdlr = logging.FileHandler(log_path, encoding="utf-8")
    file_hdlr.setLevel(logging.DEBUG)
    file_hdlr.setFormatter(
        logging.Formatter(
            "%(asctime)s [%(levelname)-8s] %(name)s — %(message)s"
        )
    )
    logger.addHandler(file_hdlr)


def get_logger() -> logging.Logger:
    """Return the shared project logger. Call configure_logging() once in main.py first."""
    return logging.getLogger("maps_scraper")


# ── Output Path Generation ───────────────────────────────────────────────────

def slugify(text: str) -> str:
    """Convert a free-form search term into a safe filename component."""
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_-]+", "_", text)
    return text[:50]


def generate_output_path(search_term: str, extension: str) -> Path:
    """
    Build a unique output file path.

    Example: search_term="dentists in Berlin", extension="csv"
             → outputs/dentists_in_berlin_20240413_153045.csv
    """
    from config import OUTPUTS_DIR
    slug = slugify(search_term)
    ts = time.strftime("%Y%m%d_%H%M%S")
    return OUTPUTS_DIR / f"{slug}_{ts}.{extension}"


# ── Safe Deep Accessor ───────────────────────────────────────────────────────

def safe_get(data: Any, path: list, default: Any = "N/A") -> Any:
    """
    Traverse a deeply nested list/dict structure without raising exceptions.

    Args:
        data:    Root object (list, dict, or scalar).
        path:    Sequence of keys/indices to follow.
        default: Value returned if any step fails.

    Examples:
        safe_get([[1, 2], [3, 4]], [1, 0])  → 3
        safe_get({"a": {"b": 99}}, ["a", "b"])  → 99
        safe_get([1], [5])  → "N/A"
    """
    current = data
    try:
        for key in path:
            if current is None:
                return default
            if isinstance(current, (list, tuple)):
                if not isinstance(key, int) or key >= len(current):
                    return default
            current = current[key]
        return current if current is not None else default
    except (KeyError, IndexError, TypeError):
        return default
def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculate the great-circle distance between two points on the Earth's surface
    manually using the Haversine formula.

    Returns:
        Distance in meters.
    """
    R = 6371000  # Earth's radius in meters
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)

    a = (math.sin(dphi / 2)**2 + 
         math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2)**2)
    
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c
