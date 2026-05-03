# Pete's Ticket Scraping

Scrapes available boat tour time slots from [wendellaboats.com](https://wendellaboats.com)
and shows them in a simple web page you can run locally.

## What it does

Wendella's storefront is on Shopify, and every tour is sold as a Shopify
product whose variants are individual time slots ("Saturday 3:00 PM",
"Sunday 5:30 PM Sunset", etc.). The scraper hits Shopify's public
`/products.json` endpoint, filters for tour-like products, and pulls each
variant's title, price, and `available` flag.

The Flask app caches the result for 5 minutes and exposes:

- `GET /` - the HTML view
- `GET /api/slots` - JSON, served from cache when fresh
- `GET /api/slots?force=1` - bust the cache and re-scrape

## Bot evasion

The scraper escalates through three strategies until one works:

1. **`requests` with browser headers** - full Chrome `User-Agent`, `Accept-*`
   and `Sec-Fetch-*` headers, plus a small random delay before each request.
2. **`cloudscraper`** - same surface as `requests` but solves Cloudflare's
   default JS challenge.
3. **Playwright (headless Chromium)** - a real browser, used only if the
   first two are blocked. Optional dependency.

If you want the Playwright fallback, uncomment it in `requirements.txt`
then run:

```bash
pip install playwright
python -m playwright install chromium
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Run the web UI

```bash
python app.py
```

Open <http://127.0.0.1:5000>. Filter by tour name, toggle "show only
available", click Refresh to bust the cache.

## Run the scraper standalone

```bash
python scraper.py            # uses cache if fresh, prints JSON
python scraper.py --force    # always re-scrapes
```

Output is also written to `slots.json` (gitignored).

## Tests

The default suite is offline (HTTP is mocked):

```bash
python -m unittest test_scraper -v
```

To also run the live smoke test that hits wendellaboats.com:

```bash
WENDELLA_LIVE=1 python -m unittest test_scraper -v
```

## Notes

- Wendella adds tours throughout the season - the keyword filter in
  `scraper.py` (`TOUR_KEYWORDS`) catches the current ones; add to it if
  they introduce a new category.
- If the Shopify endpoint ever stops working, the next thing to try is
  parsing each product page's HTML or hitting any FareHarbor / experience
  app embed they may add. The fetch ladder is already in place; only the
  parser would need to change.
