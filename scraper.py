"""Scrape available boat tour time slots from wendellaboats.com.

The site is a Shopify storefront. Tour offerings live as products under
/collections/all and individual time slots are exposed as product variants
(e.g. "Saturday 3:00 PM"). Shopify exposes a public JSON endpoint for every
storefront at:

    /products.json
    /collections/<handle>/products.json
    /products/<handle>.json

That endpoint is what we hit first because it's stable, structured, and
typically not gated. If something blocks plain requests (Cloudflare, WAF,
generic bot heuristics) we escalate:

    1. requests with a realistic browser header set
    2. cloudscraper (solves Cloudflare's basic JS challenge)
    3. Playwright (real headless Chromium) - optional, only if installed

The output is a normalized list of slots, written to slots.json:

    {
        "fetched_at": "...",
        "source": "shopify-json|cloudscraper|playwright",
        "tours": [
            {
                "title": "...",
                "handle": "...",
                "url": "...",
                "image": "...",
                "slots": [
                    {
                        "title": "Saturday May 9 - 3:00 PM",
                        "price": "49.95",
                        "available": true,
                        "variant_id": 12345
                    }
                ]
            }
        ]
    }
"""

from __future__ import annotations

import json
import logging
import random
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import requests

LOG = logging.getLogger("wendella_scraper")

BASE = "https://wendellaboats.com"
PRODUCTS_JSON = f"{BASE}/products.json"
COLLECTION_JSON = f"{BASE}/collections/all/products.json"

# A realistic, current Chrome-on-macOS header set. Shopify and most WAFs
# check more than just User-Agent, so we send the full sec-fetch-* family
# and a believable Accept-Language.
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"macOS"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "Referer": f"{BASE}/",
}


@dataclass
class Slot:
    title: str
    price: str
    available: bool
    variant_id: int | None = None


@dataclass
class Tour:
    title: str
    handle: str
    url: str
    image: str | None
    slots: list[Slot] = field(default_factory=list)


@dataclass
class ScrapeResult:
    fetched_at: str
    source: str
    tours: list[Tour]

    def to_dict(self) -> dict[str, Any]:
        return {
            "fetched_at": self.fetched_at,
            "source": self.source,
            "tours": [
                {
                    **{k: v for k, v in asdict(t).items() if k != "slots"},
                    "slots": [asdict(s) for s in t.slots],
                }
                for t in self.tours
            ],
        }


# ---------------------------------------------------------------------------
# Fetch strategies, escalating in order
# ---------------------------------------------------------------------------


class FetchError(Exception):
    pass


def _fetch_requests(url: str) -> str:
    """Plain requests with browser-like headers."""
    LOG.info("fetching %s via requests", url)
    resp = requests.get(url, headers=BROWSER_HEADERS, timeout=20)
    if resp.status_code != 200:
        raise FetchError(f"requests got {resp.status_code} for {url}")
    return resp.text


def _fetch_cloudscraper(url: str) -> str:
    """cloudscraper handles Cloudflare's basic JS challenge."""
    try:
        import cloudscraper  # type: ignore
    except ImportError as exc:
        raise FetchError("cloudscraper not installed") from exc
    LOG.info("fetching %s via cloudscraper", url)
    scraper = cloudscraper.create_scraper(
        browser={"browser": "chrome", "platform": "darwin", "mobile": False}
    )
    resp = scraper.get(url, headers=BROWSER_HEADERS, timeout=30)
    if resp.status_code != 200:
        raise FetchError(f"cloudscraper got {resp.status_code} for {url}")
    return resp.text


def _fetch_playwright(url: str) -> str:
    """Real headless Chromium - last resort if everything else is blocked."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError as exc:
        raise FetchError("playwright not installed") from exc
    LOG.info("fetching %s via playwright", url)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=BROWSER_HEADERS["User-Agent"],
            locale="en-US",
            viewport={"width": 1440, "height": 900},
        )
        page = context.new_page()
        page.goto(url, wait_until="networkidle", timeout=30_000)
        body = page.content()
        # If we're after JSON, Shopify wraps it in a <pre> when viewed in
        # browsers; pull text from <body> and let the caller parse.
        text = page.evaluate("document.body.innerText") or body
        browser.close()
        return text


def fetch(url: str, jitter: bool = True) -> tuple[str, str]:
    """Try strategies in order and return (body, strategy_name)."""
    if jitter:
        time.sleep(random.uniform(0.4, 1.2))
    errors = []
    for name, strategy in (
        ("requests", _fetch_requests),
        ("cloudscraper", _fetch_cloudscraper),
        ("playwright", _fetch_playwright),
    ):
        try:
            return strategy(url), name
        except FetchError as exc:
            LOG.warning("%s failed: %s", name, exc)
            errors.append(f"{name}: {exc}")
        except Exception as exc:  # pragma: no cover - defensive
            LOG.warning("%s raised %s: %s", name, type(exc).__name__, exc)
            errors.append(f"{name}: {exc}")
    raise FetchError(f"all strategies failed for {url}: {errors}")


# ---------------------------------------------------------------------------
# Shopify product parsing
# ---------------------------------------------------------------------------


# Words that suggest a product is a tour with bookable time slots, vs. a
# t-shirt or gift card sold in the same Shopify store.
TOUR_KEYWORDS = (
    "tour",
    "cruise",
    "architecture",
    "sunset",
    "river",
    "lake",
    "fireworks",
    "skyline",
)


def _is_tour_product(product: dict[str, Any]) -> bool:
    blob = " ".join(
        [
            (product.get("title") or ""),
            (product.get("product_type") or ""),
            " ".join(product.get("tags") or []),
        ]
    ).lower()
    return any(k in blob for k in TOUR_KEYWORDS)


def _parse_shopify_products(payload: dict[str, Any]) -> list[Tour]:
    tours: list[Tour] = []
    for product in payload.get("products", []):
        if not _is_tour_product(product):
            continue
        handle = product.get("handle") or ""
        image = None
        images = product.get("images") or []
        if images:
            image = images[0].get("src")
        tour = Tour(
            title=product.get("title") or "(untitled)",
            handle=handle,
            url=f"{BASE}/products/{handle}" if handle else BASE,
            image=image,
        )
        for v in product.get("variants", []):
            tour.slots.append(
                Slot(
                    title=v.get("title") or "",
                    price=str(v.get("price") or ""),
                    available=bool(v.get("available")),
                    variant_id=v.get("id"),
                )
            )
        if tour.slots:
            tours.append(tour)
    return tours


def _load_json(body: str) -> dict[str, Any]:
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        # Playwright returns innerText, which is still JSON for /products.json
        # but trimmed - try again after stripping.
        stripped = body.strip()
        if stripped.startswith("{"):
            return json.loads(stripped)
        raise FetchError(f"response was not JSON: {exc}") from exc


def scrape() -> ScrapeResult:
    """Fetch all tour products + variants from the storefront."""
    # /products.json paginates 30 at a time. We follow ?page=N until empty.
    all_tours: list[Tour] = []
    source_used = ""
    page = 1
    while True:
        url = f"{PRODUCTS_JSON}?limit=250&page={page}"
        body, source = fetch(url)
        source_used = source_used or source
        data = _load_json(body)
        products = data.get("products") or []
        if not products:
            break
        all_tours.extend(_parse_shopify_products(data))
        if len(products) < 250:
            break
        page += 1
        if page > 10:
            LOG.warning("stopping pagination at page 10 to be safe")
            break

    # Deduplicate by handle in case pagination overlapped.
    seen: set[str] = set()
    deduped: list[Tour] = []
    for t in all_tours:
        if t.handle in seen:
            continue
        seen.add(t.handle)
        deduped.append(t)

    return ScrapeResult(
        fetched_at=datetime.now(timezone.utc).isoformat(),
        source=source_used or "unknown",
        tours=deduped,
    )


# ---------------------------------------------------------------------------
# Caching - the frontend hits us; we don't want to hammer Wendella
# ---------------------------------------------------------------------------


CACHE_PATH = Path(__file__).parent / "slots.json"
CACHE_TTL_SECONDS = 5 * 60  # 5 minutes


def load_cached() -> dict[str, Any] | None:
    if not CACHE_PATH.exists():
        return None
    age = time.time() - CACHE_PATH.stat().st_mtime
    if age > CACHE_TTL_SECONDS:
        return None
    try:
        return json.loads(CACHE_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def save_cache(payload: dict[str, Any]) -> None:
    CACHE_PATH.write_text(json.dumps(payload, indent=2))


def get_slots(force: bool = False) -> dict[str, Any]:
    if not force:
        cached = load_cached()
        if cached is not None:
            cached["from_cache"] = True
            return cached
    result = scrape().to_dict()
    result["from_cache"] = False
    save_cache(result)
    return result


def main(argv: Iterable[str] = sys.argv[1:]) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    args = list(argv)
    force = "--force" in args or "-f" in args
    payload = get_slots(force=force)
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
