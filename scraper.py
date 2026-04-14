"""
scraper.py — Browser Automation & Grid-Search Orchestration

Manages the full Playwright browser lifecycle and implements the recursive
geographic grid-search algorithm that systematically covers a region to
discover business listings without relying on UI scrolling or pagination.

Anti-Waste network interception is applied to every page to block heavy
assets (images, map tiles, fonts) while allowing essential data requests.
"""

import asyncio
import csv
import json
import random
import re
import time
import urllib.parse
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from playwright.async_api import (
    BrowserContext,
    Page,
    Route,
    async_playwright,
)
from playwright_stealth import Stealth

from config import (
    CHECKPOINT_INTERVAL,
    CONCURRENCY_LIMIT,
    HEADLESS_MODE,
    MAX_DEPTH,
    MAX_RESULTS_PER_QUADRANT,
    PROXY_EXTRA_HEADERS,
    PROXY_PASSWORD,
    PROXY_SERVER,
    PROXY_USERNAME,
    USER_AGENTS,
)
from parser import (
    EMPTY_RECORD,
    _parse_app_state,
    extract_details_dom,
    extract_details_static,
    extract_details_regex,
    extract_search_results_from_state,
)
from utils import generate_output_path, get_logger, haversine

logger = get_logger()


class MapsScraper:
    """
    Asynchronous Google Maps scraper with recursive grid-search and Anti-Waste parsing.

    Workflow:
    1. Launch Chromium with optional residential proxy.
    2. Navigate to a Maps search URL (organic term or lat/lng viewport).
    3. Parse the embedded APP_INITIALIZATION_STATE JSON to discover place URLs.
    4. Concurrently open each place page and extract data via static + DOM methods.
    5. If results are exhausted in a quadrant, subdivide it and recurse.
    6. Persist results to JSON and CSV in /outputs on every checkpoint.
    """

    def __init__(self, search_term: str, desired_quantity: int) -> None:
        self.search_term = search_term
        self.desired_quantity = desired_quantity
        self.collected_data: List[Dict] = []
        self.seen_urls: Set[str] = set()
        self.searched_coords: List[Tuple[float, float]] = []
        self.total_processed_since_refresh = 0

        self._p = None       # Playwright instance
        self.browser = None  # Browser instance
        self.semaphore = asyncio.Semaphore(CONCURRENCY_LIMIT)

        # Output paths are fixed at construction time (include timestamp)
        self._out_json: Path = generate_output_path(search_term, "json")
        self._out_csv: Path = generate_output_path(search_term, "csv")

    # ── Browser Setup ─────────────────────────────────────────────────────────

    async def _setup_browser(self) -> None:
        """Launch Chromium with stealth settings and optional proxy."""
        self._p = await async_playwright().start()

        launch_kwargs: dict = {
            "headless": HEADLESS_MODE,
            "args": [
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-infobars",
                "--ignore-certificate-errors",
            ],
        }

        if PROXY_SERVER:
            launch_kwargs["proxy"] = {
                "server": PROXY_SERVER,
                "username": PROXY_USERNAME,
                "password": PROXY_PASSWORD,
            }
            logger.info("Proxy active: %s", PROXY_SERVER)

        self.browser = await self._p.chromium.launch(**launch_kwargs)
        self._ctx_defaults = {
            "ignore_https_errors": True,
            "viewport": {"width": 1280, "height": 800},
            "locale": "en-US",
        }

    async def _new_context(self) -> BrowserContext:
        """Create a fresh browser context with a random user-agent."""
        if not self.browser:
            await self._setup_browser()

        ctx = await self.browser.new_context(
            **self._ctx_defaults,
            user_agent=random.choice(USER_AGENTS),
        )
        if PROXY_SERVER and PROXY_EXTRA_HEADERS:
            await ctx.set_extra_http_headers(PROXY_EXTRA_HEADERS)
        return ctx

    async def _recycle_full_browser(self) -> None:
        """Completely restart Chromium and Playwright driver to purge memory footprint."""
        logger.info("Full Browser Restart (Purging RAM-Shield)...")
        try:
            if self.context:
                try: await self.context.close()
                except Exception: pass
            if self.browser:
                try: await self.browser.close()
                except Exception: pass
            if self._p:
                try: await self._p.stop()
                except Exception: pass
        except Exception:
            pass
            
        self.context = None
        self.browser = None
        self._p = None
        
        await self._setup_browser()
        self.context = await self._new_context()
        logger.debug("GhostMaps Session Restored ✓")

    # ── Network Interception (Anti-Waste Engine) ────────────────────────────

    @staticmethod
    async def _intercept(route: Route) -> None:
        """
        Selective network blocker — the core of the Anti-Waste bandwidth reduction.

        BLOCKED (never needed for data extraction):
          • Images, videos, fonts, stylesheets
          • Map tile requests  → *.googleapis.com/maps/vt
          • Telemetry/logging  → /gen_204, /maps/preview/telemetry

        ALLOWED (required for the data pipeline):
          • Main document  → contains APP_INITIALIZATION_STATE
          • Scripts + XHR/Fetch → Google's search RPC that hydrates the results list
        """
        rtype = route.request.resource_type
        url = route.request.url

        if rtype in ("image", "media", "font", "stylesheet"):
            await route.abort()
        elif "/maps/vt" in url or "/gen_204" in url or "/maps/preview/telemetry" in url:
            await route.abort()
        else:
            await route.continue_()

    # ── Persistence ───────────────────────────────────────────────────────────

    def save_checkpoint(self) -> None:
        """Write current results to JSON + CSV. Safe to call at any point."""
        if not self.collected_data:
            return
        try:
            with open(self._out_json, "w", encoding="utf-8") as fj:
                json.dump(self.collected_data, fj, ensure_ascii=False, indent=4)

            keys = list(self.collected_data[0].keys())
            with open(self._out_csv, "w", newline="", encoding="utf-8") as fc:
                writer = csv.DictWriter(fc, fieldnames=keys)
                writer.writeheader()
                writer.writerows(self.collected_data)

            logger.info(
                "Checkpoint ✓ %d records → %s",
                len(self.collected_data),
                self._out_json.name,
            )
        except OSError as exc:
            logger.error("Checkpoint write failed: %s", exc)

    # ── Single-Place Extraction ───────────────────────────────────────────────

    async def extract_single_url(self, url: str) -> None:
        """
        GHOSTMAPS SMART EXTRACTION (Phase 3)
        Extract business details using a persistent quality-gated retry loop.
        """
        async with self.semaphore:
            if len(self.collected_data) >= self.desired_quantity:
                return

            # Staggered start to prevent RAM spikes
            await asyncio.sleep(random.uniform(0.5, 1.5))
            
            # Ensure context exists and is alive
            if not self.context or self.context.is_closed():
                self.context = await self._new_context()

            page = await self.context.new_page()
            await page.route("**/*", self._intercept)
            await Stealth().apply_stealth_async(page)
            
            start_time = time.time()
            record = {**EMPTY_RECORD, "map_url": url}
            
            try:
                # 1. Destination Verification: Ensure we land on a place page before start
                nav_url = f"{url}?hl=en" if "?" not in url else f"{url}&hl=en"
                
                # Persistent Quality Loop (up to 3 attempts)
                for attempt in range(1, 4):
                    if page.is_closed():
                        return

                    # a. Navigate/Wait
                    if attempt == 1:
                        await self._goto_with_early_break(page, nav_url, timeout=60000)
                    else:
                        logger.debug("Retry %d for %s (Aggressive hydration)...", attempt, url)
                        if attempt == 2:
                            await page.wait_for_timeout(6000)
                        if attempt == 3:
                            # Ultimate retry: Reload + Re-handle Consent
                            logger.info("Ultimate retry (Reload) for %s", url)
                            try:
                                await page.reload(wait_until="commit", timeout=30000)
                                await self._handle_consent(page)
                                await page.wait_for_timeout(4000)
                            except Exception:
                                pass

                    # b. Extract HTML safely - REFRESH BUFFER AFTER NAVIGATION
                    content_res = await self._get_content_safely(page)
                    if not content_res:
                        continue
                    html = content_res

                    # c. Extraction Pass (Preserve existing field data if found)
                    res = extract_details_static(html, url)
                    for k, v in res.items():
                        if record.get(k) == "N/A" and v != "N/A":
                            record[k] = v
                    
                    record = await extract_details_dom(page, url, record)
                    
                    # d. Regex Final Resort
                    if record.get("phone") == "N/A":
                        rx = extract_details_regex(html, url)
                        if rx.get("phone") != "N/A": record["phone"] = rx["phone"]

                    # e. Quality Validation
                    primaries = ["phone", "address", "website", "rating"]
                    quality_score = sum(1 for k in primaries if record.get(k) != "N/A" and record.get(k))

                    if (quality_score >= 3) or (record["name"] != "N/A" and record["phone"] != "N/A" and record["address"] != "N/A"):
                        break
                    
                    if record["name"] == "N/A" and attempt == 2:
                        break

                if record.get("name", "N/A") != "N/A":
                    self.collected_data.append(record)
                    self.total_processed_since_refresh += 1
                    
                    # Report accurate count for the 5 primaries
                    primaries = ["phone", "address", "website", "rating", "category"]
                    filled_count = sum(1 for k in primaries if record.get(k) != "N/A" and record.get(k))

                    logger.info("[%d/%d] %s  |  %d/5 fields  |  %.1fs", 
                                len(self.collected_data), self.desired_quantity, 
                                record["name"], filled_count, time.time() - start_time)
                    
                    if len(self.collected_data) % CHECKPOINT_INTERVAL == 0:
                        self.save_checkpoint()
                else:
                    logger.warning("Skipped (extraction failed): %s", url)

            except Exception as exc:
                logger.warning("Task failed [%s]: %s", url, exc)
            finally:
                await page.close()

    async def _goto_with_early_break(self, page: Page, url: str, timeout: int = 60000, force_complete: bool = False) -> None:
        """
        Navigate with GhostMaps Early-Break logic + Consent detection.
        If force_complete is True, it waits for a more settled state (used for search discovery).
        """
        try:
            # We use 'commit' to get the page as soon as the first byte of body arrives
            await page.goto(url, wait_until="commit", timeout=timeout)
            
            # Poll for the data payload OR consent dialog
            consent_handled = False
            for i in range(40):  # ~20 seconds max polling (40 * 500ms)
                if page.is_closed():
                    return

                try:
                    content = await self._get_content_safely(page)
                    if not content:
                        await page.wait_for_timeout(500)
                        continue
                except Exception:
                    # If content read fails (navigating), just wait and retry
                    await page.wait_for_timeout(500)
                    continue
                
                # 1. Check for Data (Strict detection)
                for marker in ("window.APP_INITIALIZATION_STATE", "window.APP_STATE"):
                    if marker in content:
                        if force_complete and i < 15:
                            # If we want a complete load, don't break too early
                            continue
                            
                        remainder = content.split(marker, 1)[-1]
                        # Must have the start '[' or '{' AND a terminating '];' or '};'
                        if (("[" in remainder or "{" in remainder) and 
                            ("];" in remainder or "};" in remainder or "window.google" in remainder)):
                            if not force_complete:
                                logger.debug("Early break: Full data detected for %s (iteration %d).", marker, i)
                                await page.wait_for_timeout(1000)
                                return
                
                # 2. Check for Consent wall
                if not consent_handled and any(x in content for x in ("Accept all", "Aceitar tudo", "I agree", "Consenso", "Before you continue")):
                    logger.debug("Consent dialog detected ✓. Handling...")
                    await self._handle_consent(page)
                    consent_handled = True
                    # Significant pause to allow Google to redirect and hydrate
                    await page.wait_for_timeout(3000)
                    continue

                # 3. Check for Error/Refresh Banners
                if any(x in content for x in ("Ocorreu um erro", "Atualize", "Refres", "Error occurred")):
                    # Avoid infinite loops: only 3 dismissals per load
                    if i > 30: # near end of poll
                        continue
                    
                    logger.debug("Error banner detected. Attempting to dismiss...")
                    try:
                        btn = page.locator("button:has-text('Atualizar'), button:has-text('Update'), button:has-text('Refresh')").first
                        if await btn.is_visible():
                            await btn.click()
                            await page.wait_for_timeout(2000)
                    except Exception:
                        pass
                    continue

                await page.wait_for_timeout(500)
            
            # Fallback: wait for domcontentloaded if not found by polling
            if not page.is_closed():
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception as exc:
            # fundamental Playwright errors (like TargetClosedError) should be logged
            # but we don't crash the whole scraper.
            if "Target closed" in str(exc) or "Target page, context or browser has been closed" in str(exc):
                logger.warning("Navigation failed: Target closed.")
            else:
                logger.debug("Early break navigation notice: %s", exc)

    async def _handle_consent(self, page: Page):
        """Actively defeat Google's consent/cookie wall."""
        try:
            # Look for common 'Accept All' buttons
            selectors = [
                "button:has-text('Accept all')", 
                "button:has-text('Aceitar tudo')",
                "form[action*='consent.google'] button",
                "button[aria-label*='Accept']",
                "button:has-text('I agree')"
            ]
            for sel in selectors:
                btn = page.locator(sel).first
                if await btn.is_visible():
                    await btn.click()
                    await page.wait_for_timeout(1000)
                    return
        except Exception as e:
            logger.debug("Consent handle failed (might have auto-closed): %s", e)

    def _normalize_url(self, url: str) -> str:
        """Extract a canonical identifier (slug or CID) from a Google Maps URL."""
        try:
            # 1. Try to extract the place name slug from /place/NAME/
            match = re.search(r"maps/place/([^/?@]+)", url)
            if match:
                return match.group(1).replace("+", " ").strip()
            # 2. Fallback: return the URL without volatile query parameters
            return url.split("?")[0].split("/data=")[0]
        except Exception:
            return url

    async def _get_content_safely(self, page: Page) -> str:
        """Fetch page source with exponential backoff to handle 'Page is navigating'."""
        for attempt in range(5):
            try:
                if page.is_closed(): return ""
                return await page.content()
            except Exception as e:
                if "is navigating" in str(e) or "Target closed" in str(e):
                    await asyncio.sleep(0.5 * (attempt + 1))
                    continue
                break
        return ""

    # ── Discovery ─────────────────────────────────────────────────────────────

    async def _discover_places(self, page: Page) -> Tuple[List[str], tuple]:
        """
        Extract place URLs and viewport centre from the current search result page.

        Primary path: parse APP_INITIALIZATION_STATE (zero extra requests).
        Fallback:     scrape anchor tags with /maps/place/ hrefs from the DOM.
        """
        if page.is_closed():
            return [], (None, None, None)

        html = await self._get_content_safely(page)
        if not html:
            return [], (None, None, None)
            
        data = _parse_app_state(html)
        if data is None:
            return [], (None, None, None)

        urls, center = extract_search_results_from_state(html, data)

        if not urls:
            # More aggressive fallback for Manhattan results list
            dom_links = await page.locator("a[href*='/maps/place/'], [role='article'] a[href*='/place/']").all()
            for link in dom_links:
                href = await link.get_attribute("href")
                if href:
                    urls.append(href.split("?")[0])

        return list(set(urls)), center

    async def process_urls(self, urls: List[str]) -> int:
        """Deduplicate using normalized keys and dispatch parallel extraction tasks."""
        unique_urls = []
        for u in urls:
            norm = self._normalize_url(u)
            if norm not in self.seen_urls:
                self.seen_urls.add(norm)
                unique_urls.append(u)
        
        count = len(unique_urls)
        tasks = []
        for url in unique_urls:
            # Full Browser Recycling: restart every 20 records for RAM safety
            if self.total_processed_since_refresh >= 20:
                await self._recycle_full_browser()
                self.total_processed_since_refresh = 0

            tasks.append(self.extract_single_url(url))

        await asyncio.gather(*tasks)
        return count

    # ── Grid Search (Recursive) ───────────────────────────────────────────────

    async def search_grid(
        self,
        lat: Optional[float] = None,
        lng: Optional[float] = None,
        zoom: Optional[float] = None,
        depth: int = 1,
    ) -> None:
        """
        Recursive geographic grid-search.

        At depth=1 an organic text search is performed. The viewport centre
        coordinates are extracted from the result state.

        When a quadrant is exhausted (≥ MAX_RESULTS_PER_QUADRANT results found)
        and the target quantity is not yet reached, the viewport is split into
        four equal sub-quadrants and each is searched recursively.

        This guarantees systematic geographic coverage without manual scrolling.
        """
        if len(self.collected_data) >= self.desired_quantity:
            return
        if depth > MAX_DEPTH:
            logger.debug("Max depth %d reached, pruning branch.", MAX_DEPTH)
            return

        if lat and lng and zoom:
            # 1. Proximity Check (Smart Coordinates)
            lat = round(lat, 4)
            lng = round(lng, 4)
            
            for s_lat, s_lng in self.searched_coords:
                if haversine(lat, lng, s_lat, s_lng) < 50:
                    logger.info("Proximity skip: Already searched within 50m of %.4f, %.4f", lat, lng)
                    return
            
            self.searched_coords.append((lat, lng))
            
            logger.info("Quadrant [depth=%d] %.4f,%.4f @zoom%.1f", depth, lat, lng, zoom)
            search_url = (
                f"https://www.google.com/maps/search/"
                f"{urllib.parse.quote(self.search_term)}/@{lat},{lng},{zoom}z?hl=en"
            )
        else:
            logger.info("Organic search: '%s'", self.search_term)
            search_url = (
                f"https://www.google.com/maps/search/"
                f"{urllib.parse.quote(self.search_term)}?hl=en"
            )

        # Persistent Search Loop (2 attempts)
        urls, center = [], (None, None, None)
        for s_attempt in range(1, 3):
            # Staggered start to prevent RAM spikes
            await asyncio.sleep(random.uniform(0.5, 1.5))
            
            # Ensure context exists
            if not self.context: self.context = await self._new_context()

            page = await self.context.new_page()
            await page.route("**/*", self._intercept)
            await Stealth().apply_stealth_async(page)
            await page.wait_for_timeout(random.randint(1_000, 3_000))

            try:
                # GhostMaps Early-Break search (force_complete for discovery)
                await self._goto_with_early_break(page, search_url, timeout=60000, force_complete=True)
                
                # Settle and Hydrate: Scroll the result list
                try:
                    await page.mouse.wheel(0, 3000)
                    await page.wait_for_timeout(2000)
                except Exception:
                    pass

                urls, center = await self._discover_places(page)
                
                # FALLBACK: Poll URL for 5 seconds to capture coordinates
                if not center or center[0] is None:
                    logger.debug("Polling URL for coordinates...")
                    for _ in range(10):
                        m = re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+),([\d\.]+)[zZ]", page.url)
                        if m:
                            center = (float(m.group(1)), float(m.group(2)), float(m.group(3)))
                            break
                        await page.wait_for_timeout(500)

                if urls:
                    break
                else:
                    logger.warning("Search attempt %d found no valid results for '%s'.", s_attempt, self.search_term)
            except Exception as e:
                logger.error("Search attempt %d error: %s", s_attempt, e)
            finally:
                if not page.is_closed():
                    await page.close()
            
            if s_attempt == 1:
                # Settle pause for proxy recovery
                await asyncio.sleep(5)

        if not urls:
            logger.warning("No results found for '%s' after 2 attempts. Branch aborted.", self.search_term)
            return
            
        try:
            # Geographic Fallback
            if center is None or center[0] is None:
                logger.debug("Viewport coordinates missing. Falling back to quadrant center: %.4f,%.4f", lat or 0, lng or 0)
                center = (lat, lng, zoom or 13.0)

            # 2. Efficiency Logger & Anti-Redundancy Abort
            new_count = await self.process_urls(urls)
            already_seen = len(urls) - new_count
            
            logger.info(
                "Discovered %d URLs (%d new, %d already seen) at depth %d.", 
                len(urls), new_count, already_seen, depth
            )

            # Subdivision decision
            should_subdivide = (
                len(self.collected_data) < self.desired_quantity
                and (len(urls) >= MAX_RESULTS_PER_QUADRANT or depth == 1)
                and depth < MAX_DEPTH
            )
            
            # Anti-Redundancy Abort Rule (Phase 2): 20% New URLs rule
            if should_subdivide and len(urls) > 0:
                new_ratio = new_count / len(urls)
                # Ignore redundancy at depth 1 for dense areas
                if new_ratio < 0.2 and depth > 1:
                    logger.warning("High Redundancy (%.1f%% seen). Aborting subdivision at depth %d.", (1 - new_ratio) * 100, depth)
                    should_subdivide = False

            if should_subdivide:
                curr_lat, curr_lng, curr_zoom = center

                # Fall back to parsing coordinates from the page URL
                if not curr_lat:
                    m = re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+),([\d\.]+)[zZ]", page.url)
                    if m:
                        curr_lat, curr_lng, curr_zoom = (
                            float(m.group(1)),
                            float(m.group(2)),
                            float(m.group(3)),
                        )

                if curr_lat:
                    logger.info("Subdividing around %.4f,%.4f…", curr_lat, curr_lng)
                    await page.close()
                    step = 360.0 / (2 ** curr_zoom) / 4.0
                    new_zoom = curr_zoom + 1
                    quadrants = [
                        (curr_lat + step, curr_lng - step),
                        (curr_lat + step, curr_lng + step),
                        (curr_lat - step, curr_lng - step),
                        (curr_lat - step, curr_lng + step),
                    ]
                    for q_lat, q_lng in quadrants:
                        if len(self.collected_data) >= self.desired_quantity:
                            break
                        try:
                            # Recursive call to search_grid
                            await self.search_grid(q_lat, q_lng, new_zoom, depth + 1)
                        except Exception as sub_exc:
                            logger.warning(
                                "Skipping quadrant %.4f,%.4f due to error: %s",
                                q_lat, q_lng, sub_exc
                            )
                    return
                else:
                    logger.warning("Cannot subdivide: no viewport coordinates found.")

        except Exception as exc:
            logger.error("search_grid error (depth=%d): %s", depth, exc)
            # We don't re-raise here to allow parent grid-searches to continue 
            # even if one branch fails due to proxy/network issues.
        finally:
            if not page.is_closed():
                await page.close()

    # ── Entry Point ───────────────────────────────────────────────────────────

    async def run(self) -> None:
        """
        Orchestrate the full scraping session.

        Sets up the browser, runs the grid search, finalises checkpoint, and
        tears down all resources cleanly — even on keyboard interrupt.
        """
        try:
            await self._setup_browser()
            logger.info(
                "Starting scrape | term='%s' | target=%d | output=%s",
                self.search_term,
                self.desired_quantity,
                self._out_json.name,
            )
            self.context = await self._new_context()
            try:
                # GhostMaps Seeder: For NYC, we start directly in Midtown to avoid the 'broad search' error banners.
                if "new york" in self.search_term.lower() or "ny" in self.search_term.lower():
                    logger.info("Seeding Manhattan grid @40.7580,-73.9855…")
                    await self.search_grid(lat=40.7580, lng=-73.9855, zoom=13.0)
                else:
                    await self.search_grid()
            finally:
                try:
                    if self.context:
                        await self.context.close()
                except Exception:
                    pass
        finally:
            self.save_checkpoint()
            logger.info(
                "Done. %d records saved → %s",
                len(self.collected_data),
                self._out_json,
            )
            try:
                if self.browser:
                    await self.browser.close()
                if self._p:
                    await self._p.stop()
            except Exception:
                pass
