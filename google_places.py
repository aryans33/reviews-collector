"""
Google Places API Collector
Gets structured listing data + up to 5 reviews per place.

Requires: GOOGLE_PLACES_API_KEY in environment.
Free tier: 200 USD/month credit. ~$17 per 1000 Nearby Search calls.
Docs: https://developers.google.com/maps/documentation/places/web-service
"""

import os
import time
import logging
import requests
from datetime import datetime
from typing import Generator, Optional
from .base import BaseCollector, RestaurantListing, Review

logger = logging.getLogger("swayo.google_places")

# Google Places API endpoints
NEARBY_URL   = "https://maps.googleapis.com/maps/api/place/nearbysearch/json"
DETAILS_URL  = "https://maps.googleapis.com/maps/api/place/details/json"
GEOCODE_URL  = "https://maps.googleapis.com/maps/api/geocode/json"

# City center coordinates (used as search origin)
CITY_COORDS = {
    "Bengaluru":  (12.9716, 77.5946),
    "Mumbai":     (19.0760, 72.8777),
    "Delhi":      (28.6139, 77.2090),
    "Hyderabad":  (17.3850, 78.4867),
    "Pune":       (18.5204, 73.8567),
    "Chennai":    (13.0827, 80.2707),
}

# Each call returns max 20 results; we page up to 3 pages = 60 per radius
# We use multiple radius origins to cover a city

SEARCH_RADII_KM = [3, 5, 8, 12]   # km from city center
DETAILS_FIELDS  = [
    "place_id", "name", "formatted_address", "geometry",
    "rating", "user_ratings_total", "price_level",
    "opening_hours", "website", "formatted_phone_number",
    "types", "reviews", "editorial_summary",
]


class GooglePlacesCollector(BaseCollector):
    """
    Collects restaurant listings and reviews via Google Places API.
    
    NOTE: Reviews are limited to the 5 most recent by Google's API.
    For historical time-series analysis, combine with Zomato scraper.
    """

    source_name = "google_places"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key or os.environ.get("GOOGLE_PLACES_API_KEY")
        if not self.api_key:
            raise EnvironmentError(
                "Set GOOGLE_PLACES_API_KEY env variable.\n"
                "Get one at: https://console.cloud.google.com/apis/library/places-backend.googleapis.com"
            )
        self.session = requests.Session()
        self.session.params = {"key": self.api_key}  # type: ignore
        self._call_count = 0

    # ------------------------------------------------------------------ #
    #  Public interface                                                    #
    # ------------------------------------------------------------------ #

    def collect_listings(self, city: str, cuisine: Optional[str] = None,
                         limit: int = 100) -> Generator[RestaurantListing, None, None]:
        """
        Yields RestaurantListing objects for restaurants in the given city.
        Uses Nearby Search → paginates → then fetches Details per place.
        """
        lat, lng = CITY_COORDS.get(city, (12.9716, 77.5946))
        keyword = cuisine or "restaurant"
        seen_ids: set[str] = set()
        collected = 0

        for radius_km in SEARCH_RADII_KM:
            if collected >= limit:
                break

            logger.info(f"Nearby search | city={city} radius={radius_km}km keyword={keyword}")
            place_ids = list(self._nearby_search(lat, lng, radius_km * 1000, keyword))

            for place_id in place_ids:
                if collected >= limit:
                    break
                if place_id in seen_ids:
                    continue
                seen_ids.add(place_id)

                listing = self._fetch_details(place_id, city)
                if listing:
                    collected += 1
                    logger.debug(f"  [{collected}/{limit}] {listing.name}")
                    yield listing

                time.sleep(0.05)   # ~20 req/s, well within quota

    def collect_reviews(self, listing: RestaurantListing,
                        max_reviews: int = 50) -> list[Review]:
        """
        Google Places API only returns the 5 most relevant reviews per listing.
        For more reviews, use ZomatoScraper.
        """
        return listing.reviews   # already populated in _fetch_details

    # ------------------------------------------------------------------ #
    #  Internal API helpers                                               #
    # ------------------------------------------------------------------ #

    def _nearby_search(self, lat: float, lng: float,
                       radius_m: int, keyword: str) -> Generator[str, None, None]:
        """Pages through Nearby Search results, yielding place_ids."""
        params = {
            "location": f"{lat},{lng}",
            "radius": radius_m,
            "type": "restaurant",
            "keyword": keyword,
        }
        page = 0
        next_page_token = None

        while page < 3:   # max 3 pages × 20 results = 60 per search
            if next_page_token:
                time.sleep(2)   # Google requires a delay before using page token
                params = {"pagetoken": next_page_token}

            resp = self._get(NEARBY_URL, params)
            if resp is None:
                break

            for place in resp.get("results", []):
                yield place["place_id"]

            next_page_token = resp.get("next_page_token")
            if not next_page_token:
                break
            page += 1

    def _fetch_details(self, place_id: str, city: str) -> Optional[RestaurantListing]:
        """Fetches full Place Details and returns a RestaurantListing."""
        params = {
            "place_id": place_id,
            "fields": ",".join(DETAILS_FIELDS),
            "reviews_sort": "newest",
        }
        resp = self._get(DETAILS_URL, params)
        if resp is None:
            return None

        r = resp.get("result", {})
        if not r:
            return None

        # ── Structured fields ──────────────────────────────────────────
        geo = r.get("geometry", {}).get("location", {})
        listing = RestaurantListing(
            source        = self.source_name,
            source_id     = place_id,
            name          = r.get("name", ""),
            address       = r.get("formatted_address", ""),
            city          = city,
            latitude      = geo.get("lat"),
            longitude     = geo.get("lng"),
            rating        = r.get("rating"),
            review_count  = r.get("user_ratings_total"),
            price_level   = r.get("price_level"),   # 0-4
            cuisine_types = r.get("types", []),
            phone         = r.get("formatted_phone_number"),
            website       = r.get("website"),
            is_open_now   = (r.get("opening_hours") or {}).get("open_now"),
            collected_at  = datetime.utcnow(),
        )

        # ── Reviews (max 5 from Google) ────────────────────────────────
        for rev in r.get("reviews", []):
            listing.reviews.append(Review(
                source        = self.source_name,
                listing_id    = place_id,
                author        = rev.get("author_name", ""),
                rating        = rev.get("rating"),
                text          = rev.get("text", ""),
                # Google returns relative time + epoch
                review_date   = datetime.fromtimestamp(rev["time"]) if rev.get("time") else None,
                language      = rev.get("language"),
            ))

        return listing

    def _get(self, url: str, params: dict) -> Optional[dict]:
        """Wrapper around requests.get with error handling."""
        self._call_count += 1
        try:
            resp = self.session.get(url, params=params, timeout=10)
            resp.raise_for_status()
            data = resp.json()

            status = data.get("status")
            if status == "OK" or status == "ZERO_RESULTS":
                return data
            elif status == "OVER_QUERY_LIMIT":
                logger.warning("Google Places API: quota exceeded. Sleeping 60s...")
                time.sleep(60)
                return self._get(url, params)
            elif status == "REQUEST_DENIED":
                logger.error(f"API key denied: {data.get('error_message')}")
                raise PermissionError("Check your Google Places API key and billing.")
            else:
                logger.warning(f"Places API status={status} | {url}")
                return None

        except requests.RequestException as e:
            logger.error(f"HTTP error: {e}")
            return None
