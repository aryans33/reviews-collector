"""
MongoDB Storage Layer

Collections:
  restaurants  — one document per unique listing
  reviews      — one document per review, indexed by listing_id + review_date

Deduplication:
  - Restaurants: upsert on (source, source_id)
  - Reviews:     upsert on (source, listing_id, author, review_date)
"""

import logging
from datetime import datetime
from typing import Optional
from pymongo import MongoClient, ASCENDING, DESCENDING, UpdateOne
from pymongo.errors import BulkWriteError, ConnectionFailure
from .base import RestaurantListing, Review

logger = logging.getLogger("swayo.storage")


class MongoStorage:
    """
    Handles all persistence for the Swayo analytics pipeline.
    
    Schema:
    
    restaurants collection:
        {
            source, source_id, name, city, address,
            latitude, longitude, rating, review_count,
            price_level, cuisine_types, phone, website,
            is_open_now, collected_at, updated_at
        }

    reviews collection:
        {
            source, listing_id, author, rating, text,
            review_date, language, helpful_votes,
            sentiment, aspects,          <- filled by NLP later
            collected_at
        }
    """

    def __init__(self, uri: str, db_name: str):
        try:
            self.client = MongoClient(uri, serverSelectionTimeoutMS=5000)
            self.client.server_info()   # test connection
            self.db = self.client[db_name]
            self._ensure_indexes()
            logger.info(f"MongoDB connected | db={db_name}")
        except ConnectionFailure as e:
            logger.error(f"MongoDB connection failed: {e}")
            raise

    # ------------------------------------------------------------------ #
    #  Write operations                                                   #
    # ------------------------------------------------------------------ #

    def upsert_listing(self, listing: RestaurantListing) -> str:
        """
        Insert or update a restaurant listing.
        Returns the MongoDB _id as a string.
        """
        doc = listing.to_dict()
        doc["updated_at"] = datetime.utcnow()

        result = self.db.restaurants.update_one(
            filter={"source": listing.source, "source_id": listing.source_id},
            update={"$set": doc, "$setOnInsert": {"created_at": datetime.utcnow()}},
            upsert=True,
        )
        return str(result.upserted_id or self._get_listing_mongo_id(listing))

    def bulk_upsert_reviews(self, reviews: list[Review]) -> dict:
        """
        Upsert a batch of reviews. Returns stats dict.
        Uses bulk_write for efficiency on 1000+ reviews.
        """
        if not reviews:
            return {"upserted": 0, "modified": 0, "errors": 0}

        ops = []
        for rev in reviews:
            doc = rev.to_dict()
            doc["collected_at"] = datetime.utcnow()
            ops.append(UpdateOne(
                filter={
                    "source":      rev.source,
                    "listing_id":  rev.listing_id,
                    "author":      rev.author,
                    # Use review_date OR text hash as dedup key
                    "review_date": doc["review_date"],
                },
                update={"$set": doc},
                upsert=True,
            ))

        try:
            result = self.db.reviews.bulk_write(ops, ordered=False)
            return {
                "upserted": result.upserted_count,
                "modified": result.modified_count,
                "errors":   0,
            }
        except BulkWriteError as bwe:
            errors = len(bwe.details.get("writeErrors", []))
            logger.warning(f"Bulk write had {errors} errors (duplicates OK)")
            return {"upserted": 0, "modified": 0, "errors": errors}

    # ------------------------------------------------------------------ #
    #  Read operations (for pipeline & EDA)                              #
    # ------------------------------------------------------------------ #

    def get_listing_count(self, city: Optional[str] = None) -> int:
        query = {"city": city} if city else {}
        return self.db.restaurants.count_documents(query)

    def get_review_count(self, listing_id: Optional[str] = None) -> int:
        query = {"listing_id": listing_id} if listing_id else {}
        return self.db.reviews.count_documents(query)

    def get_listings_without_reviews(self, limit: int = 100) -> list[dict]:
        """Find listings that have been collected but have no reviews yet."""
        # Get listing IDs that have at least one review
        reviewed_ids = self.db.reviews.distinct("listing_id")
        return list(self.db.restaurants.find(
            {"source_id": {"$nin": reviewed_ids}},
            limit=limit
        ))

    def get_reviews_for_temporal_analysis(self, listing_id: str) -> list[dict]:
        """
        Returns reviews sorted by date for time-series feature extraction.
        Used by the temporal analysis model.
        """
        return list(self.db.reviews.find(
            {"listing_id": listing_id, "review_date": {"$ne": None}},
            sort=[("review_date", ASCENDING)],
            projection={"_id": 0}
        ))

    def get_city_summary(self, city: str) -> dict:
        """Aggregate stats for a city — useful for EDA."""
        pipeline = [
            {"$match": {"city": city}},
            {"$group": {
                "_id": None,
                "total_listings":   {"$sum": 1},
                "avg_rating":       {"$avg": "$rating"},
                "avg_review_count": {"$avg": "$review_count"},
                "cuisines":         {"$addToSet": "$cuisine_types"},
                "price_dist":       {"$push": "$price_level"},
            }}
        ]
        result = list(self.db.restaurants.aggregate(pipeline))
        return result[0] if result else {}

    # ------------------------------------------------------------------ #
    #  Schema management                                                  #
    # ------------------------------------------------------------------ #

    def _ensure_indexes(self):
        """Create indexes for performance. Idempotent — safe to call multiple times."""
        # restaurants
        self.db.restaurants.create_index(
            [("source", ASCENDING), ("source_id", ASCENDING)], unique=True)
        self.db.restaurants.create_index([("city", ASCENDING)])
        self.db.restaurants.create_index([("rating", DESCENDING)])
        self.db.restaurants.create_index([("cuisine_types", ASCENDING)])

        # reviews
        self.db.reviews.create_index([
            ("source", ASCENDING),
            ("listing_id", ASCENDING),
            ("review_date", DESCENDING),
        ])
        self.db.reviews.create_index([("listing_id", ASCENDING)])
        self.db.reviews.create_index([("review_date", ASCENDING)])
        # For NLP results queries
        self.db.reviews.create_index([("sentiment", ASCENDING)])

        logger.debug("MongoDB indexes verified.")

    def _get_listing_mongo_id(self, listing: RestaurantListing) -> Optional[str]:
        doc = self.db.restaurants.find_one(
            {"source": listing.source, "source_id": listing.source_id},
            {"_id": 1}
        )
        return str(doc["_id"]) if doc else None

    def close(self):
        self.client.close()
        logger.info("MongoDB connection closed.")
