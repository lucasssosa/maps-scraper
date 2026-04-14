# Google Maps Scraper — GhostMaps

> A high-performance, bandwidth-efficient Google Maps data extractor built with Python and Playwright.  
> Extracts business names, phones, websites, addresses, ratings, and categories at **~90% lower proxy cost** than traditional scraping approaches.

---

## Table of Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Architecture](#architecture)
- [Installation](#installation)
- [Configuration](#configuration)
- [Usage](#usage)
- [Output Format](#output-format)
- [How the Anti-Waste Engine Works](#how-the-anti-waste-engine-works)
- [Performance Tuning](#performance-tuning)
- [Security & Best Practices](#security--best-practices)

---

## Overview

This scraper automates the collection of structured business data from Google Maps search results.  
It uses a **static-first extraction strategy**: instead of waiting for the full SPA to render, it reads the pre-embedded `window.APP_INITIALIZATION_STATE` JSON directly from the raw HTML response, extracting all data before a single DOM element is painted.

Only when the static state is insufficient does the scraper fall back to live DOM queries using stable accessibility attributes (`data-item-id`, `aria-label`) that Google rarely changes between UI updates.

---

## Key Features

| Feature | Description |
|---|---|
| **GhostMaps Engine** | High-efficiency navigation that breaks as soon as data is detected. |
| **Proximity Filter** | Skips redundant searches within a 50m radius using Haversine formulas. |
| **Redundancy Abort** | Stops branch recursion if >80% of results are already known (Depth > 2). |
| **Static JSON Parsing** | Reads `window.APP_INITIALIZATION_STATE` pre-render for zero-latency extraction. |
| **DOM Fallback** | Fills missing fields via stable `data-item-id` / `aria-label` DOM selectors. |
| **Recursive Grid Search** | Systematically subdivides the map into quadrants to cover large geographic areas. |
| **Async Task Pool** | Concurrent page processing with `asyncio.Semaphore` for throughput control. |
| **Provider-Agnostic Proxy** | Works with Zyte, BrightData, Oxylabs, Smartproxy — configured via `.env`. |
| **Auto-Named Outputs** | Each run generates a unique file: `outputs/dentists_in_berlin_20240413_153045.json`. |
| **Dual Logging** | INFO to console with discovery metrics; DEBUG to `/logs` for post-mortem. |

---

## Architecture

```
maps-scraper/
│
├── main.py         # CLI entry point — reads input, starts asyncio loop
├── scraper.py      # Browser automation & recursive grid-search orchestration
├── parser.py       # Data extraction (static JSON + DOM fallback)
├── config.py       # All settings loaded from .env — no hardcoded values
├── utils.py        # Logging setup, safe_get accessor, output path generation
│
├── outputs/        # Auto-created. One JSON + CSV pair per scraping run
├── logs/           # Auto-created. Rotating debug log files
│
├── .env            # Your credentials (gitignored — copy from .env.example)
├── .env.example    # Configuration template
├── .gitignore
├── requirements.txt
└── README.md
```

### Data Flow

```
main.py
  └── MapsScraper.run()
        └── search_grid()           ← navigates to Maps search URL
              ├── _discover_places() ← parses APP_INITIALIZATION_STATE for URLs
              └── process_urls()     ← dispatches parallel tasks
                    └── extract_single_url()
                          ├── extract_details_static()  ← primary: zero-request JSON parse
                          └── extract_details_dom()     ← fallback: stable CSS/aria selectors
```

---

## Installation

**Prerequisites:** Python 3.11+

```bash
# 1. Clone the repository
git clone https://github.com/your-username/maps-scraper.git
cd maps-scraper

# 2. Create and activate a virtual environment
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS / Linux

# 3. Install Python dependencies
pip install -r requirements.txt

# 4. Install Playwright browsers
python -m playwright install chromium
```

---

## Configuration

All configuration is managed through a `.env` file in the project root.

```bash
# Copy the template
copy .env.example .env   # Windows
# cp .env.example .env   # macOS / Linux
```

Then edit `.env` with your values:

```env
# ── Proxy (required for reliable results) ─────────────────────────────────────
PROXY_SERVER=http://api.example.com:8011
PROXY_USERNAME=your_api_key
PROXY_PASSWORD=x

# ── Zyte-specific headers (optional, remove if using another provider) ─────────
PROXY_HEADER_Zyte-IPType=residential
PROXY_HEADER_Zyte-Geolocation=US

# ── Scraper settings ───────────────────────────────────────────────────────────
HEADLESS_MODE=true        # Set to false to watch the browser
CONCURRENCY_LIMIT=5       # Parallel place pages (lower = less proxy quota used)
MAX_DEPTH=5               # Maximum grid-subdivision depth
CHECKPOINT_INTERVAL=5     # Save results every N records
```

### Supported Proxy Providers

| Provider | PROXY_SERVER format | Notes |
|---|---|---|
| **Zyte** | `http://api.zyte.com:8011` | Add `PROXY_HEADER_Zyte-IPType=residential` |
| **BrightData** | `http://brd.superproxy.io:22225` | Use Zone credentials |
| **Oxylabs** | `http://pr.oxylabs.io:7777` | Standard HTTP proxy |
| **Smartproxy** | `http://gate.smartproxy.com:7000` | Standard HTTP proxy |
| **None** | leave blank | Runs on your local IP (may be blocked by Google) |

---

## Usage

```bash
python main.py
```

You will be prompted for:

```
Search term (e.g. 'dentists in Berlin'): bars in new york
Desired quantity (e.g. 100): 50
```

The scraper will:
1. Navigate to Google Maps and search for your term
2. Discover all business listings in the results
3. Extract structured data for each business
4. Save results progressively to `/outputs/`

**Interrupt safely** with `Ctrl+C` — partial results are saved automatically.

---

## Output Format

Results are saved as **both JSON and CSV** in the `/outputs/` directory.  
Filenames include a slug of the search term and a timestamp to prevent overwrites.

**Example:** `outputs/bars_in_new_york_20240413_153045.json`

```json
[
  {
    "name": "The Dead Rabbit",
    "phone": "+12124455003",
    "rating": "4.5",
    "reviews_count": "8432",
    "address": "30 Water St, New York, NY 10004, United States",
    "website": "http://www.deadrabbitnyc.com/",
    "price_range": "N/A",
    "category": "Cocktail bar",
    "description": "N/A",
    "map_url": "https://www.google.com/maps/place/..."
  }
]
```

| Field | Description |
|---|---|
| `name` | Business name |
| `phone` | Phone number (E.164 format when available) |
| `rating` | Star rating (1.0–5.0) |
| `reviews_count` | Total number of reviews |
| `address` | Full street address |
| `website` | Business website URL |
| `category` | Business type (Bar, Cocktail bar, Pub, etc.) |
| `map_url` | Direct Google Maps link |

---

## How the Anti-Waste Engine Works

Google Maps is a complex Single Page Application (SPA). A naïve approach would:
1. Load the full page with all scripts, images, map tiles, and fonts
2. Wait for the SPA to hydrate
3. Click the first result to open the detail panel
4. Scrape the DOM

This costs **hundreds of kilobytes per request** and is extremely slow through residential proxies.

### Our approach instead:

**Step 1 — Block everything heavy**

```python
# scraper.py — _intercept()
if rtype in ("image", "media", "font", "stylesheet"):
    await route.abort()
elif "/maps/vt" in url:   # Map tiles
    await route.abort()
```

**Step 2 — Read the pre-embedded data**

Google injects the complete page state into the HTML before the SPA boots:

```javascript
window.APP_INITIALIZATION_STATE = [/* enormous JSON blob */];
```

We extract this with a single regex:

```python
# parser.py — _parse_app_state()
match = re.search(r"window\.APP_INITIALIZATION_STATE\s*=\s*(.*?);", html, re.S)
```

**Step 3 — Recursively scan for business objects**

The JSON structure changes with every Google UI update, so we don't hardcode indices.  
Instead, we use heuristic detection to find business objects regardless of their depth:

```python
# parser.py — find_business_objects()
# Variant A (search list): obj[0] starts with "0x" (hex CID), obj[1] is name
# Variant B (place page):  obj[11] is name, obj[2] is address components list
```

**Result:** Each place page costs ~15–40 KB instead of 500–2000 KB. That's a **10–50× bandwidth reduction**.

---

## GhostMaps Intelligence

The "GhostMaps" overhaul adds a layer of spatial heuristic to prevent the scraper from hitting the same locations repeatedly.

### 1. Proximity Filter (Smart Coordinates)
The scraper rounds coordinates to 4 decimal places and tracks every search location. If a requested search is within **50 meters** of an existing search, it is skipped.
- **Logic**: Uses the Haversine formula for high-precision Earth-surface distance calculation.

### 2. Redundancy-Based Abort
To prevent wasted proxy quota in dense areas, the scraper monitors "Discovery Efficiency":
- **The Rule**: If a quadrant search returns more than **80% already seen URLs**, the scraper assumes the current branch is saturated and aborts further subdivision.
- **Grace Period**: This rule only triggers after **Depth 2**, ensuring enough geographic "seeding" occurs in the initial phase.

### 3. Early-Break Navigation
We don't wait for Google's complex UI to render. The GhostMaps engine hooks into the navigation stream and terminates the request chain as soon as the `APP_INITIALIZATION_STATE` JSON is detected in the HTML buffer.

> [!NOTE]
> **Performance Benchmarks**:
> Traditional headless scraping typically takes **12–18s** per business due to full page hydration and heavy asset loading.
> Our Anti-Waste approach reduces this to **2–4s** per business by terminating request chains and extracting data directly from the static state.

---

## Performance Tuning

The scraper's throughput is primarily controlled by the `CONCURRENCY_LIMIT` setting in your `.env` file.

- **Local Testing / No Proxy**: Set `CONCURRENCY_LIMIT=1`. Google is extremely sensitive to multiple requests from the same IP.
- **Residential Proxies**: If using a high-quality provider (Zyte, BrightData), you can safely scale to **15–20 concurrent tasks** for maximum throughput.
- **Memory Usage**: Each concurrent task opens a new browser page. If you encounter memory issues, lower the limit.

---

## Security & Best Practices

> [!IMPORTANT]
> **Safety Warning**: ⚠️ **NEVER commit your `.env` file to version control.**
> This file contains sensitive proxy credentials. The included `.gitignore` is pre-configured to prevent this, but always double-check before pushing to a public repository.

1. **Use Residential IPs**: Google Maps belongs to the "Hard" category of anti-bot targets. Datacenter IPs will likely result in immediate blocks or captchas.
2. **Handle Interruption**: The scraper includes a graceful shutdown handler. Use `Ctrl+C` to stop; it will ensure all current results are flushed to disk before exiting.

---

## License

MIT