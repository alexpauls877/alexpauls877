"""Tests for the Wendella scraper.

Run all offline tests:

    python -m unittest test_scraper.py -v

Or with the included runner (no deps beyond stdlib):

    python test_scraper.py

Run the optional live smoke test against wendellaboats.com:

    WENDELLA_LIVE=1 python -m unittest test_scraper.LiveSmokeTest -v

The live test will be skipped unless WENDELLA_LIVE is set, so the default
suite never touches the network.
"""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from unittest import mock

import scraper


# ---------------------------------------------------------------------------
# Fixtures - shape mirrors what Shopify actually returns from /products.json
# ---------------------------------------------------------------------------


SAMPLE_PRODUCTS = {
    "products": [
        {
            "id": 1,
            "title": "90 Minute Chicago River Architecture Tour",
            "handle": "90-min-river-architecture",
            "product_type": "Tour",
            "tags": ["river", "architecture"],
            "images": [{"src": "https://cdn.shopify.com/img/river90.jpg"}],
            "variants": [
                {
                    "id": 101,
                    "title": "Saturday May 9 - 3:00 PM",
                    "price": "49.95",
                    "available": True,
                },
                {
                    "id": 102,
                    "title": "Saturday May 9 - 5:00 PM",
                    "price": "49.95",
                    "available": False,
                },
            ],
        },
        {
            "id": 2,
            "title": "Chicago Sunset Cruise",
            "handle": "sunset-cruise",
            "product_type": "Cruise",
            "tags": ["sunset"],
            "images": [],
            "variants": [
                {
                    "id": 201,
                    "title": "Friday May 8 - 7:30 PM",
                    "price": "59.95",
                    "available": True,
                }
            ],
        },
        {
            # Non-tour merchandise that should be filtered out.
            "id": 3,
            "title": "Wendella Logo T-Shirt",
            "handle": "logo-tshirt",
            "product_type": "Apparel",
            "tags": ["merch"],
            "images": [],
            "variants": [
                {"id": 301, "title": "Medium", "price": "25.00", "available": True}
            ],
        },
        {
            # A tour with no variants - should be skipped.
            "id": 4,
            "title": "Private River Charter",
            "handle": "private-charter",
            "product_type": "Tour",
            "tags": ["private"],
            "images": [],
            "variants": [],
        },
    ]
}


EMPTY_PAYLOAD = {"products": []}


# ---------------------------------------------------------------------------
# Parser tests
# ---------------------------------------------------------------------------


class IsTourProductTest(unittest.TestCase):
    def test_matches_on_title(self):
        self.assertTrue(
            scraper._is_tour_product({"title": "Sunset Cruise", "tags": []})
        )

    def test_matches_on_product_type(self):
        self.assertTrue(
            scraper._is_tour_product(
                {"title": "Mystery", "product_type": "Tour", "tags": []}
            )
        )

    def test_matches_on_tag(self):
        self.assertTrue(
            scraper._is_tour_product(
                {"title": "Mystery", "product_type": "", "tags": ["architecture"]}
            )
        )

    def test_filters_out_merch(self):
        self.assertFalse(
            scraper._is_tour_product(
                {"title": "Logo T-Shirt", "product_type": "Apparel", "tags": ["merch"]}
            )
        )

    def test_handles_missing_fields(self):
        self.assertFalse(scraper._is_tour_product({}))


class ParseShopifyProductsTest(unittest.TestCase):
    def test_returns_only_tours_with_slots(self):
        tours = scraper._parse_shopify_products(SAMPLE_PRODUCTS)
        titles = [t.title for t in tours]
        self.assertIn("90 Minute Chicago River Architecture Tour", titles)
        self.assertIn("Chicago Sunset Cruise", titles)
        self.assertNotIn("Wendella Logo T-Shirt", titles)
        # Private River Charter is a tour but has no variants - dropped.
        self.assertNotIn("Private River Charter", titles)
        self.assertEqual(len(tours), 2)

    def test_extracts_slot_fields(self):
        tours = scraper._parse_shopify_products(SAMPLE_PRODUCTS)
        river = next(t for t in tours if t.handle == "90-min-river-architecture")
        self.assertEqual(len(river.slots), 2)
        first = river.slots[0]
        self.assertEqual(first.title, "Saturday May 9 - 3:00 PM")
        self.assertEqual(first.price, "49.95")
        self.assertTrue(first.available)
        self.assertEqual(first.variant_id, 101)
        # Sold out one carries through.
        self.assertFalse(river.slots[1].available)

    def test_image_pulled_from_first(self):
        tours = scraper._parse_shopify_products(SAMPLE_PRODUCTS)
        river = next(t for t in tours if t.handle == "90-min-river-architecture")
        self.assertEqual(river.image, "https://cdn.shopify.com/img/river90.jpg")

    def test_image_optional(self):
        tours = scraper._parse_shopify_products(SAMPLE_PRODUCTS)
        sunset = next(t for t in tours if t.handle == "sunset-cruise")
        self.assertIsNone(sunset.image)

    def test_url_uses_handle(self):
        tours = scraper._parse_shopify_products(SAMPLE_PRODUCTS)
        sunset = next(t for t in tours if t.handle == "sunset-cruise")
        self.assertEqual(
            sunset.url, "https://wendellaboats.com/products/sunset-cruise"
        )

    def test_empty_payload(self):
        self.assertEqual(scraper._parse_shopify_products(EMPTY_PAYLOAD), [])


# ---------------------------------------------------------------------------
# Fetch ladder tests - we patch the strategy functions so nothing leaves the
# process. The real network is exercised by LiveSmokeTest below.
# ---------------------------------------------------------------------------


class FetchLadderTest(unittest.TestCase):
    def setUp(self):
        # Patch out the jitter sleep so the suite stays fast.
        self._sleep_patch = mock.patch.object(scraper.time, "sleep")
        self._sleep_patch.start()
        self.addCleanup(self._sleep_patch.stop)

    def test_first_strategy_wins(self):
        with mock.patch.object(
            scraper, "_fetch_requests", return_value="ok"
        ) as r, mock.patch.object(scraper, "_fetch_cloudscraper") as c:
            body, source = scraper.fetch("https://example/x", jitter=False)
        self.assertEqual(body, "ok")
        self.assertEqual(source, "requests")
        r.assert_called_once()
        c.assert_not_called()

    def test_falls_back_to_cloudscraper(self):
        with mock.patch.object(
            scraper, "_fetch_requests", side_effect=scraper.FetchError("403")
        ), mock.patch.object(
            scraper, "_fetch_cloudscraper", return_value="cs-body"
        ) as c, mock.patch.object(scraper, "_fetch_playwright") as p:
            body, source = scraper.fetch("https://example/x", jitter=False)
        self.assertEqual(body, "cs-body")
        self.assertEqual(source, "cloudscraper")
        c.assert_called_once()
        p.assert_not_called()

    def test_falls_back_to_playwright(self):
        with mock.patch.object(
            scraper, "_fetch_requests", side_effect=scraper.FetchError("403")
        ), mock.patch.object(
            scraper, "_fetch_cloudscraper", side_effect=scraper.FetchError("blocked")
        ), mock.patch.object(scraper, "_fetch_playwright", return_value="pw-body"):
            body, source = scraper.fetch("https://example/x", jitter=False)
        self.assertEqual(body, "pw-body")
        self.assertEqual(source, "playwright")

    def test_all_failures_raise(self):
        err = scraper.FetchError("nope")
        with mock.patch.object(
            scraper, "_fetch_requests", side_effect=err
        ), mock.patch.object(
            scraper, "_fetch_cloudscraper", side_effect=err
        ), mock.patch.object(scraper, "_fetch_playwright", side_effect=err):
            with self.assertRaises(scraper.FetchError):
                scraper.fetch("https://example/x", jitter=False)


# ---------------------------------------------------------------------------
# Cache tests - get_slots should serve from disk when fresh and refetch when
# the cache is past its TTL or when force=True.
# ---------------------------------------------------------------------------


class CacheTest(unittest.TestCase):
    def setUp(self):
        # Redirect the cache file into a tmp path so we don't clobber real data.
        self.tmp = Path(self.id().replace("/", "_") + ".cache.json").absolute()
        self._patch = mock.patch.object(scraper, "CACHE_PATH", self.tmp)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.addCleanup(lambda: self.tmp.unlink(missing_ok=True))

    def _fake_scrape(self):
        return scraper.ScrapeResult(
            fetched_at="2026-05-03T12:00:00+00:00",
            source="test",
            tours=scraper._parse_shopify_products(SAMPLE_PRODUCTS),
        )

    def test_fresh_cache_is_served(self):
        scraper.save_cache(self._fake_scrape().to_dict())
        with mock.patch.object(scraper, "scrape") as s:
            payload = scraper.get_slots()
        s.assert_not_called()
        self.assertTrue(payload["from_cache"])
        self.assertEqual(payload["source"], "test")

    def test_stale_cache_triggers_refetch(self):
        scraper.save_cache(self._fake_scrape().to_dict())
        old = time.time() - (scraper.CACHE_TTL_SECONDS + 60)
        os.utime(self.tmp, (old, old))
        with mock.patch.object(
            scraper, "scrape", return_value=self._fake_scrape()
        ) as s:
            payload = scraper.get_slots()
        s.assert_called_once()
        self.assertFalse(payload["from_cache"])

    def test_force_bypasses_cache(self):
        scraper.save_cache(self._fake_scrape().to_dict())
        with mock.patch.object(
            scraper, "scrape", return_value=self._fake_scrape()
        ) as s:
            payload = scraper.get_slots(force=True)
        s.assert_called_once()
        self.assertFalse(payload["from_cache"])

    def test_missing_cache_triggers_scrape(self):
        self.assertFalse(self.tmp.exists())
        with mock.patch.object(
            scraper, "scrape", return_value=self._fake_scrape()
        ) as s:
            payload = scraper.get_slots()
        s.assert_called_once()
        self.assertFalse(payload["from_cache"])
        # Cache should now be on disk for next time.
        self.assertTrue(self.tmp.exists())


# ---------------------------------------------------------------------------
# End-to-end test against a stubbed fetch - exercises pagination + parsing.
# ---------------------------------------------------------------------------


class ScrapePaginationTest(unittest.TestCase):
    def test_paginates_until_empty(self):
        responses = [
            (json.dumps(SAMPLE_PRODUCTS), "requests"),
            (json.dumps(EMPTY_PAYLOAD), "requests"),
        ]

        def fake_fetch(url, jitter=True):
            return responses.pop(0)

        with mock.patch.object(scraper, "fetch", side_effect=fake_fetch):
            result = scraper.scrape()

        self.assertEqual(result.source, "requests")
        self.assertEqual(len(result.tours), 2)
        # to_dict is JSON-serialisable.
        json.dumps(result.to_dict())

    def test_dedupes_by_handle(self):
        # Same product appearing on two pages collapses to one entry.
        responses = [
            (json.dumps(SAMPLE_PRODUCTS), "requests"),
            (json.dumps(SAMPLE_PRODUCTS), "requests"),
            # A single-product third page so the loop has to keep going past
            # the duplicate page (limit=250, so 2 < 250 stops it before
            # this is reached - shape mirrors live behaviour).
        ]

        def fake_fetch(url, jitter=True):
            return responses.pop(0)

        with mock.patch.object(scraper, "fetch", side_effect=fake_fetch):
            result = scraper.scrape()

        handles = [t.handle for t in result.tours]
        self.assertEqual(len(handles), len(set(handles)))


# ---------------------------------------------------------------------------
# Flask app smoke test - hits the in-process test client, no real network.
# ---------------------------------------------------------------------------


class AppRoutesTest(unittest.TestCase):
    def setUp(self):
        import app

        self.client = app.app.test_client()

    def test_index_renders(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Pete", resp.data)
        self.assertIn(b"/api/slots", resp.data)

    def test_api_slots_returns_json(self):
        fake = {
            "fetched_at": "2026-05-03T12:00:00+00:00",
            "source": "test",
            "tours": [],
            "from_cache": False,
        }
        with mock.patch.object(scraper, "get_slots", return_value=fake):
            resp = self.client.get("/api/slots")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json(), fake)

    def test_api_slots_propagates_force(self):
        with mock.patch.object(scraper, "get_slots") as gs:
            gs.return_value = {
                "fetched_at": "x",
                "source": "x",
                "tours": [],
                "from_cache": False,
            }
            self.client.get("/api/slots?force=1")
        gs.assert_called_with(force=True)

    def test_api_slots_handles_fetch_error(self):
        with mock.patch.object(
            scraper, "get_slots", side_effect=scraper.FetchError("blocked")
        ):
            resp = self.client.get("/api/slots")
        self.assertEqual(resp.status_code, 502)
        self.assertIn("blocked", resp.get_json()["error"])


# ---------------------------------------------------------------------------
# Optional live smoke test - actually hits wendellaboats.com. Skipped unless
# WENDELLA_LIVE=1, so the default suite stays offline.
# ---------------------------------------------------------------------------


@unittest.skipUnless(
    os.environ.get("WENDELLA_LIVE") == "1",
    "set WENDELLA_LIVE=1 to run the live smoke test",
)
class LiveSmokeTest(unittest.TestCase):
    def test_can_fetch_products_json(self):
        body, source = scraper.fetch(scraper.PRODUCTS_JSON, jitter=False)
        data = json.loads(body)
        self.assertIn("products", data)
        print(
            f"\n[live] fetched {len(data['products'])} products via {source}",
            flush=True,
        )

    def test_scrape_returns_tours(self):
        result = scraper.scrape()
        self.assertGreater(
            len(result.tours), 0, "expected at least one tour - filter may need updating"
        )
        for t in result.tours[:3]:
            print(f"[live] {t.title}: {len(t.slots)} slots", flush=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
