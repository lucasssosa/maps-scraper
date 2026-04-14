"""
parser.py — Data Extraction Engine (Anti-Waste Architecture)

This module implements two complementary extraction strategies:

1. STATIC PARSING  (Primary — Zero-Rendering, near-zero bandwidth)
   ─────────────────────────────────────────────────────────────────
   Google Maps embeds the full business dataset inside a JavaScript variable
   called `window.APP_INITIALIZATION_STATE` in every HTML response.

   By reading that variable BEFORE any JavaScript executes (straight from the
   raw HTML), we can extract names, addresses, phones, ratings, and more
   without ever rendering the DOM or making additional network requests.

   This alone reduces proxy bandwidth consumption by ~90 % compared to
   traditional Playwright scraping that waits for the full SPA to hydrate.

2. DOM FALLBACK    (Secondary — Accurate, browser-rendered)
   ─────────────────────────────────────────────────────────────────
   For pages that load certain details via deferred XHR calls (common on
   very popular venues), the static state may be incomplete.

   We fall back to querying the rendered DOM using stable accessibility
   attributes (`data-item-id`, `aria-label`) that Google preserves across
   UI revisions and across geographic regions.
"""

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from playwright.async_api import Page

from utils import get_logger, safe_get

logger = get_logger()

# ── Type Aliases ─────────────────────────────────────────────────────────────
BusinessRecord = Dict[str, Any]
Center = Tuple[Optional[float], Optional[float], Optional[float]]

# ── Blank record template ─────────────────────────────────────────────────────
EMPTY_RECORD: BusinessRecord = {
    "name": "N/A",
    "phone": "N/A",
    "rating": "N/A",
    "reviews_count": "N/A",
    "address": "N/A",
    "website": "N/A",
    "price_range": "N/A",
    "category": "N/A",
    "description": "N/A",
    "map_url": "N/A",
}


# ── Internal helpers ──────────────────────────────────────────────────────────

def _clean_json_payload(raw: str) -> str:
    """
    Sanitise raw APP_INITIALIZATION_STATE content.

    Google prefixes XHR JSON responses with ")]}'\n" as an XSSI/CSRF guard.
    When this state is inlined into HTML, that prefix sometimes survives.
    Additionally, Google occasionally wraps the value in single quotes.
    We strip all that so json.loads() can parse it cleanly.
    """
    raw = raw.strip()
    if raw.startswith(")]}'"):
        raw = raw[4:].strip()
    if raw.startswith("'") and raw.endswith("'"):
        raw = raw[1:-1]
    return raw


def _parse_app_state(html: str) -> Optional[Any]:
    """
    Locate and parse `window.APP_INITIALIZATION_STATE` (or APP_STATE) from HTML.

    Returns the parsed Python object, or None on failure.
    """
    match = re.search(r"window\.APP_INITIALIZATION_STATE\s*=\s*(.*?);", html, re.S)
    if not match:
        match = re.search(r"window\.APP_STATE\s*=\s*(.*?);", html, re.S)
    if not match:
        return None

    raw = _clean_json_payload(match.group(1))

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Attempt escaped-quote repair (Google sometimes double-escapes)
        try:
            return json.loads(raw.replace('\\"', '"').replace("\\\\", "\\"))
        except json.JSONDecodeError as exc:
            logger.debug("APP_STATE parse failed: %s", exc)
            return None


# ── Business Object Detection ─────────────────────────────────────────────────

def find_business_objects(data: Any) -> List[list]:
    """
    Recursively scan the APP_INITIALIZATION_STATE tree for business data objects.

    Google Maps uses two distinct formats depending on the page type:

    Variant A — Search result list item
        • data[i][0]  starts with "0x"  (hexadecimal CID / place identifier)
        • data[i][1]  is a string       (business name)

    Variant B — Single place detail page
        • data[11]  is a string         (business name)
        • data[2]   is a list of strings (address components)

    Both variants are collected and returned for the caller to pick from.
    """
    results: List[list] = []

    def scan(obj: Any) -> None:
        if isinstance(obj, list):
            # Variant A detection
            if (
                len(obj) > 10
                and isinstance(obj[0], str)
                and obj[0].startswith("0x")
                and isinstance(obj[1], str)
            ):
                results.append(obj)
                return

            # Variant B detection
            if (
                len(obj) > 15
                and isinstance(safe_get(obj, [11]), str)
                and isinstance(safe_get(obj, [2]), list)
                and all(isinstance(x, str) for x in (safe_get(obj, [2]) or []))
            ):
                results.append(obj)
                return

            for item in obj:
                scan(item)

        elif isinstance(obj, dict):
            for v in obj.values():
                scan(v)

    scan(data)
    return results


# ── Primary (Static) Extractor ────────────────────────────────────────────────

def extract_details_static(html: str, url: str) -> BusinessRecord:
    """
    PRIMARY EXTRACTION — Parse business details from window.APP_INITIALIZATION_STATE.

    Zero additional network requests. Reads the pre-rendered JSON state from the
    raw HTML and maps each field to the correct index.

    Index mapping differs by page variant:
    • Variant B (place page): [11]=name, [2]=address[], [178/64]=phone,
                              [7,0]=website, [4,7]=rating, [4,8]=reviews,
                              [13]=category, [9,2/3]=lat/lng
    • Variant A (search item): only [1]=name is reliably mapped.
    """
    record: BusinessRecord = {**EMPTY_RECORD, "map_url": url}

    data = _parse_app_state(html)
    if data is None:
        logger.debug("No APP_STATE found for %s", url)
        return record

    candidates = find_business_objects(data)
    if not candidates:
        logger.debug("No business objects found in state for %s", url)
        return record

    biz = candidates[0]

    # Determine variant
    is_place_page: bool = (
        len(biz) > 15
        and isinstance(safe_get(biz, [11]), str)
        and isinstance(safe_get(biz, [2]), list)
        and all(isinstance(x, str) for x in (safe_get(biz, [2]) or []))
    )

    if is_place_page:
        record["name"] = safe_get(biz, [11])

        addr_parts = safe_get(biz, [2], [])
        record["address"] = (
            ", ".join(addr_parts)
            if isinstance(addr_parts, list) and addr_parts
            else "N/A"
        )

        # Phone index can vary by region/build — try both known locations
        phone = safe_get(biz, [178, 0, 0])
        if phone == "N/A":
            phone = safe_get(biz, [64, 0, 0])
        record["phone"] = phone

        record["website"] = safe_get(biz, [7, 0])
        record["rating"] = safe_get(biz, [4, 7])
        record["reviews_count"] = safe_get(biz, [4, 8])
        record["category"] = str(safe_get(biz, [13]))
        record["description"] = safe_get(biz, [32, 1, 1])

        lat = safe_get(biz, [9, 2])
        lng = safe_get(biz, [9, 3])
        if lat != "N/A":
            record["lat"] = lat
        if lng != "N/A":
            record["lng"] = lng

    else:
        # Variant A: only the name is safe to pull from the search list item
        record["name"] = safe_get(biz, [1])

    return record


# ── Fallback (DOM) Extractor ──────────────────────────────────────────────────

async def extract_details_dom(page: Page, url: str, record: BusinessRecord) -> BusinessRecord:
    """
    FALLBACK EXTRACTION — Fill missing fields using live DOM selectors.

    Uses stable Google Maps accessibility attributes that survive UI redesigns:
    • data-item-id='address'       → street address (aria-label)
    • data-item-id^='phone:'       → phone number encoded in the attribute value
    • data-item-id='authority'     → link to the venue's own website
    • div[role='img'][aria-label*='star'] → star rating
    • button[aria-label*='review'] → total review count
    • button.DkEaL                 → business category (filter out price-range entries)
    """
    try:
        # Micro-polling: Manhattan is heavy. Wait up to 5s.
        core_selector = "[data-item-id='address'], [data-item-id^='phone:'], [aria-label*='stars'], button.CsEnBe"
        try:
            await page.wait_for_selector(core_selector, timeout=5000)
        except Exception:
            pass

        # Name ─────────────────────────────────────────────────────────────────
        if record["name"] == "N/A":
            h1 = page.locator("h1").first
            if await h1.count() > 0:
                record["name"] = (await h1.text_content() or "").strip()

        # Phone ────────────────────────────────────────────────────────────────
        # Google encodes the E.164 number directly in the data-item-id value
        # e.g.  data-item-id="phone:tel:+12127254300"
        phone_el = page.locator("[data-item-id^='phone:']").first
        if await phone_el.count() > 0:
            item_id = await phone_el.get_attribute("data-item-id") or ""
            record["phone"] = item_id.replace("phone:tel:", "").strip()

        # Website ──────────────────────────────────────────────────────────────
        if record["website"] == "N/A":
            for sel in (
                "[data-item-id='authority'] a",
                "a[aria-label*='website' i]",
                "a[aria-label*='sítio' i]",
                "a[data-item-id='authority']",
                "button.CsEnBe a"
            ):
                el = page.locator(sel).first
                if await el.count() > 0:
                    href = (await el.get_attribute("href") or "").strip()
                    if href and "google.com" not in href:
                        record["website"] = href
                        break

        # Address ──────────────────────────────────────────────────────────────
        for addr_sel in (
            "[data-item-id='address']", 
            "button[data-tooltip*='address' i]", 
            "div[aria-label*='Address']",
            "div[aria-label*='Endereço']",
            "button.CsEnBe:has-text('St')", # Manhattan St/Av pattern
            "button.CsEnBe:has-text('Ave')"
        ):
            addr_el = page.locator(addr_sel).first
            if await addr_el.count() > 0:
                aria = await addr_el.get_attribute("aria-label") or await addr_el.text_content() or ""
                # Clean up prefixes
                record["address"] = aria.replace("Address: ", "").replace("Endereço: ", "").strip()
                if record["address"]: break

        # Rating ───────────────────────────────────────────────────────────────
        rating_el = page.locator("div[role='img'][aria-label*='star']").first
        if await rating_el.count() > 0:
            aria = await rating_el.get_attribute("aria-label") or ""
            m = re.search(r"([\d\.]+)\s*star", aria, re.I)
            if m:
                record["rating"] = m.group(1)

        # Reviews count ────────────────────────────────────────────────────────
        for rev_sel in (
            "button[aria-label*='review']",
            "span[aria-label*='review']",
        ):
            rev_el = page.locator(rev_sel).first
            if await rev_el.count() > 0:
                aria = await rev_el.get_attribute("aria-label") or ""
                m = re.search(r"([\d,]+)\s*review", aria, re.I)
                if m:
                    record["reviews_count"] = m.group(1).replace(",", "")
                    break

        # Category ─────────────────────────────────────────────────────────────
        # Google renders both category ("Bar") and price range ("·$30–40") as
        # button.DkEaL elements. We skip price-range entries (start with "·$").
        cat_buttons = await page.locator("button.DkEaL").all()
        for btn in cat_buttons:
            text = (await btn.text_content() or "").strip()
            if text and not text.startswith("·$") and not text.startswith("$"):
                record["category"] = text
                break

    except Exception as exc:
        logger.debug("DOM extraction error [%s]: %s", url, exc)

    return record


# ── Search-Results Discovery ──────────────────────────────────────────────────

def extract_search_results_from_state(
    html: str, data: Any
) -> Tuple[List[str], Optional[Tuple[float, float, float]]]:
    """
    Parse a search-result page's APP_STATE to extract place URLs and map centre.

    Returns:
        urls   — list of Google Maps place URLs (CID-based or name-based fallback)
        center — (lat, lng, zoom) viewport centre tuple; members may be None
    """
    urls: List[str] = []
    center: Center = (None, None, None)

    for biz in find_business_objects(data):
        cid = safe_get(biz, [0])
        name = safe_get(biz, [1])

        if isinstance(cid, str) and cid.startswith("0x"):
            urls.append(f"https://www.google.com/maps/place/?q=place_id:{cid}")
        elif name != "N/A":
            urls.append(
                f"https://www.google.com/maps/search/{name.replace(' ', '+')}"
            )

    # 3. Global Regex Fallback: Scan for CIDs directly (for stubborn lists)
    if len(urls) < 10:
        cids = re.findall(r"\"(0x[0-9a-f]{10,}:0x[0-9a-f]{10,})\"", html)
        for cid in cids:
            u = f"https://www.google.com/maps/place/?q=place_id:{cid}"
            if u not in urls: urls.append(u)

    # Scan for the viewport centre coordinates ─────────────────────────────────
    c_lat: Optional[float] = None
    c_lng: Optional[float] = None

    def find_center(obj: Any) -> None:
        nonlocal c_lat, c_lng
        if c_lat is not None:
            return
        if (
            isinstance(obj, list)
            and len(obj) == 2
            and isinstance(obj[0], (int, float))
            and isinstance(obj[1], (int, float))
            and -90 <= obj[0] <= 90
            and -180 <= obj[1] <= 180
            and obj[0] != 0
        ):
            c_lat, c_lng = float(obj[0]), float(obj[1])
            return
        if isinstance(obj, (list, dict)):
            for item in (obj if isinstance(obj, list) else obj.values()):
                find_center(item)
                if c_lat is not None:
                    return

    find_center(data)
    
    # Fallback: Extract center from HTML strings (e.g. viewport or @lat,lng) if JSON failed
    if c_lat is None:
        # Look for [lat, lng, zoom] patterns in raw HTML scripts
        coord_match = re.search(r"\[(-?\d+\.\d+),(-?\d+\.\d+),\d+\]", html)
        if coord_match:
            c_lat, c_lng = float(coord_match.group(1)), float(coord_match.group(2))
        else:
            # Look for @lat,lng pattern
            at_match = re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", html)
            if at_match:
                c_lat, c_lng = float(at_match.group(1)), float(at_match.group(2))

    if c_lat is not None:
        center = (c_lat, c_lng, 13.0)

    return urls, center
def extract_details_regex(html: str, url: str) -> BusinessRecord:
    """
    Final resort: extract core info using raw Regex on the HTML string.
    Useful when JSON state is missing and DOM is not yet hydrated.
    """
    record = EMPTY_RECORD.copy()
    record["map_url"] = url

    # Try to find name from title or meta tags
    name_match = re.search(r"<title>(.*?) - Google Maps</title>", html)
    if not name_match:
        name_match = re.search(r"meta property=\"og:title\" content=\"(.*?)\"", html)
    if name_match:
        record["name"] = name_match.group(1).split(" · ")[0].strip()

    # Try to find phone number patterns
    phone_match = re.search(r"\"(\+?\d{1,3}[\s-]\d{3}[\s-]\d{3}[\s-]\d{4})\"", html)
    if not phone_match:
        phone_match = re.search(r"(\(?\d{3}\)?[\s-]\d{3}[\s-]\d{4})", html)
    if phone_match:
        record["phone"] = phone_match.group(1).strip()

    # Try to find website
    web_match = re.search(r"\"(https?://[a-zA-Z0-9\-\.\/]+)\",null,\[null,null,null,\"http", html)
    if web_match:
        record["website"] = web_match.group(1).strip()

    return record
