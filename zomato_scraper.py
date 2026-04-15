"""
Zomato Scraper
Reverse-engineered from Zomato's internal API (used by their own web app).
These endpoints return JSON without Selenium — discovered via browser DevTools.

⚠️  Academic / research use only. Check Zomato ToS before production use.
    Rate-limit aggressively to avoid IP bans (default: 1 req/sec).

Strategy:
  1. Search endpoint → get restaurant IDs for a city/cuisine
  2. Restaurant detail endpoint → structured metadata
  3. Reviews endpoint → paginated review text with timestamps
"""

import re
import time
import random
import logging
import requests
from datetime import datetime
from typing import Generator, Optional
from .base import BaseCollector, RestaurantListing, Review

logger = logging.getLogger("swayo.zomato")

# ── Zomato internal API ────────────────────────────────────────────────────
BASE_URL      = "https://www.zomato.com"
SEARCH_URL    = f"{BASE_URL}/webroutes/search/autoSuggest"
LISTING_URL   = f"{BASE_URL}/webroutes/getPage"
REVIEWS_URL   = f"{BASE_URL}/webroutes/reviews/loadMore"

# City IDs used by Zomato internally
ZOMATO_CITY_IDS = {
    "Bengaluru":  4,
    "Mumbai":     3,
    "Delhi":      1,
    "Hyderabad":  363,
    "Pune":       5,
    "Chennai":    6,
    "Kolkata":    2,
    "Jaipur":     8,
}

# Rotate user agents to avoid detection
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4_1) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4.1 Safari/605.1.15",
    "Mozilla/5.0 (X11; Linux x86_64; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4.1 Mobile/15E148 Safari/604.1",
]

# Min/max delay between requests in seconds
RATE_LIMIT = (0.8, 2.0)


class ZomatoScraper(BaseCollector):
    """
    Scrapes Zomato for restaurant listings and paginated reviews.
    Uses Zomato's internal JSON endpoints — no Selenium required.
    
    For 1000+ listings across a city, it iterates through:
      - Multiple cuisine categories
      - Multiple locality IDs within the city
      - Multiple sort/filter combinations
    """

    source_name = "zomato"

    def __init__(self, delay_range: tuple[float, float] = RATE_LIMIT):
        self.delay_range = delay_range
        self.session = self._build_session()
        self._csrf_token: Optional[str] = None
        self._init_session()

    # ------------------------------------------------------------------ #
    #  Public interface                                                    #
    # ------------------------------------------------------------------ #

    def collect_listings(self, city: str, cuisine: Optional[str] = None,
                         limit: int = 100) -> Generator[RestaurantListing, None, None]:
        """
        Yields RestaurantListing objects by scraping Zomato search pages.
        Iterates through localities to go beyond the 20-result limit per page.
        """
        city_id = ZOMATO_CITY_IDS.get(city, 4)
        localities = self._get_localities(city_id, city)
        seen_ids: set[str] = set()
        collected = 0

        for locality in localities:
            if collected >= limit:
                break

            logger.info(f"Scraping locality: {locality['name']} ({city})")
            page = 1

            while collected < limit:
                batch = self._search_restaurants(
                    city_id    = city_id,
                    locality   = locality,
                    cuisine    = cuisine,
                    page       = page,
                )
                if not batch:
                    break

                for item in batch:
                    if collected >= limit:
                        break
                    rid = str(item.get("id", ""))
                    if rid in seen_ids:
                        continue
                    seen_ids.add(rid)

                    listing = self._parse_listing(item, city)
                    if listing:
                        collected += 1
                        logger.debug(f"  [{collected}/{limit}] {listing.name}")
                        yield listing

                    self._sleep()

                page += 1
                if len(batch) < 15:   # last page usually has fewer items
                    break

    def collect_reviews(self, listing: RestaurantListing,
                        max_reviews: int = 50) -> list[Review]:
        """
        Fetches paginated reviews for a listing.
        Zomato returns 6-10 reviews per page; paginates via offset.
        Returns reviews sorted by date descending (newest first).
        """
        reviews: list[Review] = []
        offset = 0
        page_size = 10

        while len(reviews) < max_reviews:
            batch = self._fetch_reviews_page(listing.source_id, offset, page_size)
            if not batch:
                break

            for rev_data in batch:
                review = self._parse_review(rev_data, listing.source_id)
                if review:
                    reviews.append(review)

            offset += page_size
            self._sleep()

            if len(batch) < page_size:
                break   # no more pages

        logger.debug(f"  Collected {len(reviews)} reviews for {listing.name}")
        return reviews[:max_reviews]

    # ------------------------------------------------------------------ #
    #  Zomato API calls                                                   #
    # ------------------------------------------------------------------ #

    def _init_session(self):
        """Hit the homepage to get cookies + CSRF token (required for API calls)."""
        try:
            resp = self.session.get(BASE_URL, timeout=15)
            # Extract CSRF token from page source
            match = re.search(r'"csrf_token"\s*:\s*"([^"]+)"', resp.text)
            if match:
                self._csrf_token = match.group(1)
                self.session.headers.update({"x-zomato-csrft": self._csrf_token})
                logger.info("Zomato CSRF token acquired.")
            else:
                logger.warning("CSRF token not found — some endpoints may fail.")
        except Exception as e:
            logger.error(f"Session init failed: {e}")

    def _get_localities(self, city_id: int, city_name: str) -> list[dict]:
        """
        Get locality/sub-city IDs for more granular search.
        Falls back to a single city-level search if this fails.
        """
        try:
            params = {
                "addressId": city_id,
                "addressType": "city",
                "query": "",
                "cityId": city_id,
            }
            resp = self.session.get(
                f"{BASE_URL}/webroutes/location/suggestions",
                params=params, timeout=10
            )
            data = resp.json()
            localities = []
            for loc in data.get("suggestions", []):
                if loc.get("type") == "subzone":
                    localities.append({
                        "id": loc.get("id"),
                        "name": loc.get("text"),
                        "latitude": loc.get("latitude"),
                        "longitude": loc.get("longitude"),
                    })
            return localities if localities else [{"id": city_id, "name": city_name}]
        except Exception:
            return [{"id": city_id, "name": city_name}]

    def _search_restaurants(self, city_id: int, locality: dict,
                            cuisine: Optional[str], page: int) -> list[dict]:
        """
        Hit Zomato's internal listing endpoint.
        Returns raw restaurant dicts from the JSON response.
        """
        params = {
            "addressId": locality["id"],
            "addressType": "subzone",
            "cityId": city_id,
            "isPrimary": 1,
            "keyword": cuisine or "",
            "page": page,
        }
        try:
            resp = self.session.get(LISTING_URL, params=params, timeout=15)
            if resp.status_code == 429:
                logger.warning("Rate limited by Zomato. Sleeping 30s...")
                time.sleep(30)
                return []
            data = resp.json()
            # Navigate the nested response structure
            sections = data.get("sections", {})
            for section in sections.values():
                if isinstance(section, dict) and "entities" in section:
                    entities = section["entities"]
                    restaurants = []
                    for entity in entities:
                        if isinstance(entity, dict) and entity.get("type") == "restaurant":
                            restaurants.append(entity.get("data", {}))
                    if restaurants:
                        return restaurants
            return []
        except Exception as e:
            logger.error(f"Search error: {e}")
            return []

    def _fetch_reviews_page(self, restaurant_id: str,
                            offset: int, count: int) -> list[dict]:
        """Fetch a page of reviews for a restaurant."""
        params = {
            "entityType": "restaurant",
            "entityId": restaurant_id,
            "start": offset,
            "count": count,
            "orderByString": "reviewDate",
            "orderByType": "DESC",
            "filters": "[]",
        }
        try:
            resp = self.session.get(REVIEWS_URL, params=params, timeout=15)
            if resp.status_code != 200:
                return []
            data = resp.json()
            return data.get("reviews", []) or data.get("reviewsList", [])
        except Exception as e:
            logger.error(f"Reviews fetch error (id={restaurant_id}): {e}")
            return []

    # ------------------------------------------------------------------ #
    #  Parsers                                                            #
    # ------------------------------------------------------------------ #

    def _parse_listing(self, data: dict, city: str) -> Optional[RestaurantListing]:
        """Convert raw Zomato JSON into a RestaurantListing."""
        try:
            # Price level: convert Zomato's cost-for-two to 1-4 scale
            cost = data.get("minCostForTwo") or data.get("costForTwo", 0)
            price_level = self._cost_to_price_level(cost)

            cuisines = [c.strip() for c in
                        (data.get("cuisine") or data.get("primaryCuisine", "")).split(",")
                        if c.strip()]

            return RestaurantListing(
                source        = self.source_name,
                source_id     = str(data.get("id", "")),
                name          = data.get("name", ""),
                city          = city,
                address       = data.get("address", ""),
                latitude      = float(data["latitude"])  if data.get("latitude")  else None,
                longitude     = float(data["longitude"]) if data.get("longitude") else None,
                rating        = float(data["rating"]["value"]) if isinstance(
                                    data.get("rating"), dict) else float(data.get("rating", 0) or 0),
                review_count  = int(data.get("reviewCount") or data.get("numReviews", 0) or 0),
                price_level   = price_level,
                cuisine_types = cuisines,
                phone         = data.get("phoneNumbers"),
                collected_at  = datetime.utcnow(),
            )
        except (KeyError, ValueError, TypeError) as e:
            logger.debug(f"Parse error for listing {data.get('id')}: {e}")
            return None

    def _parse_review(self, data: dict, listing_id: str) -> Optional[Review]:
        """Convert raw Zomato review JSON into a Review."""
        try:
            # Zomato nests the review under a "review" key
            rev = data.get("review") or data

            # Parse date — Zomato uses both Unix timestamps and formatted strings
            review_date = None
            if raw_date := rev.get("reviewTimestamp") or rev.get("timestamp"):
                try:
                    review_date = datetime.fromtimestamp(int(raw_date))
                except (ValueError, TypeError):
                    pass
            if not review_date and (date_str := rev.get("reviewDate")):
                for fmt in ("%B %d, %Y", "%d %b %Y", "%Y-%m-%d"):
                    try:
                        review_date = datetime.strptime(date_str, fmt)
                        break
                    except ValueError:
                        continue

            # Rating
            rating = None
            if r := rev.get("rating"):
                try:
                    rating = float(str(r).replace("/5", "").strip())
                except ValueError:
                    pass

            return Review(
                source        = self.source_name,
                listing_id    = listing_id,
                author        = (rev.get("reviewer") or {}).get("name", "") or rev.get("userName", ""),
                rating        = rating,
                text          = rev.get("reviewText", "") or rev.get("body", ""),
                review_date   = review_date,
                helpful_votes = int(rev.get("likes") or rev.get("helpfulVotes", 0) or 0),
            )
        except Exception as e:
            logger.debug(f"Review parse error: {e}")
            return None

    # ------------------------------------------------------------------ #
    #  Utilities                                                          #
    # ------------------------------------------------------------------ #

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        s.headers.update({
            "User-Agent": random.choice(USER_AGENTS),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.zomato.com/",
            "Origin": "https://www.zomato.com",
        })
        return s

    def _sleep(self):
        """Polite delay between requests."""
        time.sleep(random.uniform(*self.delay_range))

    @staticmethod
    def _cost_to_price_level(cost_for_two: int) -> int:
        """Map Zomato's ₹ cost-for-two to a 1–4 price level."""
        if cost_for_two <= 300:   return 1
        if cost_for_two <= 700:   return 2
        if cost_for_two <= 1500:  return 3
        return 4
