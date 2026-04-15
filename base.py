"""
Base collector interface and shared data models.
All collectors must inherit BaseCollector and return these standard types.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Generator, Optional


# ─────────────────────────────────────────────────────────────────────────────
#  Data models
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class Review:
    """A single user review."""
    source:       str
    listing_id:   str
    text:         str
    author:       str         = ""
    rating:       Optional[float] = None
    review_date:  Optional[datetime] = None
    language:     Optional[str] = None
    helpful_votes: int        = 0
    # Populated after NLP processing:
    sentiment:    Optional[str] = None      # positive / negative / neutral
    aspects:      dict        = field(default_factory=dict)  # {food: +, service: -}

    def to_dict(self) -> dict:
        return {
            "source":       self.source,
            "listing_id":   self.listing_id,
            "text":         self.text,
            "author":       self.author,
            "rating":       self.rating,
            "review_date":  self.review_date.isoformat() if self.review_date else None,
            "language":     self.language,
            "helpful_votes": self.helpful_votes,
            "sentiment":    self.sentiment,
            "aspects":      self.aspects,
        }


@dataclass
class RestaurantListing:
    """
    Structured metadata for one restaurant listing.
    Source-agnostic — populated by any collector.
    """
    source:        str
    source_id:     str                     # platform-specific ID
    name:          str
    city:          str
    address:       str         = ""
    latitude:      Optional[float] = None
    longitude:     Optional[float] = None
    rating:        Optional[float] = None
    review_count:  Optional[int]   = None
    price_level:   Optional[int]   = None  # 1-4 ($ to $$$$)
    cuisine_types: list[str]       = field(default_factory=list)
    phone:         Optional[str]   = None
    website:       Optional[str]   = None
    is_open_now:   Optional[bool]  = None
    collected_at:  Optional[datetime] = None
    reviews:       list[Review]    = field(default_factory=list)

    @property
    def unique_key(self) -> str:
        return f"{self.source}::{self.source_id}"

    def to_dict(self) -> dict:
        return {
            "source":        self.source,
            "source_id":     self.source_id,
            "name":          self.name,
            "city":          self.city,
            "address":       self.address,
            "latitude":      self.latitude,
            "longitude":     self.longitude,
            "rating":        self.rating,
            "review_count":  self.review_count,
            "price_level":   self.price_level,
            "cuisine_types": self.cuisine_types,
            "phone":         self.phone,
            "website":       self.website,
            "is_open_now":   self.is_open_now,
            "collected_at":  self.collected_at.isoformat() if self.collected_at else None,
        }


# ─────────────────────────────────────────────────────────────────────────────
#  Abstract base
# ─────────────────────────────────────────────────────────────────────────────

class BaseCollector(ABC):
    """
    All data collectors implement this interface.
    Pipeline code only depends on these two methods.
    """
    source_name: str = "unknown"

    @abstractmethod
    def collect_listings(self, city: str, cuisine: Optional[str],
                         limit: int) -> Generator[RestaurantListing, None, None]:
        """Yield RestaurantListing objects."""
        ...

    @abstractmethod
    def collect_reviews(self, listing: RestaurantListing,
                        max_reviews: int) -> list[Review]:
        """Return reviews for a listing (may be prefilled or fetched separately)."""
        ...
