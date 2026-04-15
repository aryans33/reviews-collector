"""
DataPipeline — Orchestrates collection across any BaseCollector.

Flow:
    collector.collect_listings(...)
        → for each listing → collector.collect_reviews(...)
        → storage.upsert_listing(listing)
        → storage.bulk_upsert_reviews(reviews)

Also handles:
    - Progress logging
    - Error isolation (one bad listing doesn't stop the pipeline)
    - Checkpoint saving (resume from where you left off)
    - Summary statistics
"""

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Optional
from .base import BaseCollector, RestaurantListing
from .storage import MongoStorage

logger = logging.getLogger("swayo.pipeline")


class DataPipeline:

    def __init__(self, storage: Optional[MongoStorage] = None,
                 checkpoint_dir: str = "checkpoints"):
        self.storage        = storage
        self.checkpoint_dir = Path(checkpoint_dir)
        self.checkpoint_dir.mkdir(exist_ok=True)
        self._stats = {
            "listings_collected": 0,
            "listings_saved":     0,
            "reviews_collected":  0,
            "reviews_saved":      0,
            "errors":             0,
            "started_at":         datetime.utcnow().isoformat(),
        }

    def run(self, collector: BaseCollector, city: str,
            cuisine: Optional[str] = None,
            limit: int = 100,
            reviews_per_listing: int = 50):
        """
        Main pipeline execution.
        Collects listings + reviews and persists to MongoDB.
        """
        logger.info(
            f"Pipeline starting | collector={collector.source_name} "
            f"city={city} cuisine={cuisine} limit={limit} "
            f"reviews_per_listing={reviews_per_listing}"
        )
        checkpoint_key = f"{collector.source_name}_{city}_{cuisine or 'all'}"
        processed_ids  = self._load_checkpoint(checkpoint_key)

        start_time = time.time()

        for listing in collector.collect_listings(city, cuisine, limit):
            try:
                self._stats["listings_collected"] += 1

                # Skip if already processed (checkpoint-based resume)
                if listing.unique_key in processed_ids:
                    logger.debug(f"  Skipping (checkpoint) {listing.name}")
                    continue

                # Fetch reviews
                reviews = collector.collect_reviews(listing, reviews_per_listing)
                listing.reviews = reviews
                self._stats["reviews_collected"] += len(reviews)

                # Persist
                if self.storage:
                    self.storage.upsert_listing(listing)
                    result = self.storage.bulk_upsert_reviews(reviews)
                    self._stats["listings_saved"]  += 1
                    self._stats["reviews_saved"]   += result["upserted"] + result["modified"]

                # Checkpoint
                processed_ids.add(listing.unique_key)
                self._save_checkpoint(checkpoint_key, processed_ids)

                # Progress log every 10 listings
                if self._stats["listings_collected"] % 10 == 0:
                    elapsed = time.time() - start_time
                    rate = self._stats["listings_collected"] / elapsed * 60
                    logger.info(
                        f"Progress: {self._stats['listings_collected']}/{limit} listings "
                        f"| {self._stats['reviews_collected']} reviews "
                        f"| {rate:.1f} listings/min"
                    )

            except KeyboardInterrupt:
                logger.warning("Interrupted by user. Checkpoint saved.")
                break
            except Exception as e:
                self._stats["errors"] += 1
                logger.error(f"Error processing {listing.name}: {e}", exc_info=True)
                continue   # isolate failure — don't kill the whole run

        elapsed = time.time() - start_time
        logger.info(
            f"Pipeline done | {self._stats['listings_collected']} listings "
            f"| {self._stats['reviews_collected']} reviews "
            f"| {elapsed:.1f}s elapsed"
        )

    def print_summary(self):
        print("\n" + "═" * 55)
        print("  SWAYO DATA COLLECTION SUMMARY")
        print("═" * 55)
        for k, v in self._stats.items():
            print(f"  {k:<25} {v}")
        print("═" * 55 + "\n")

    # ------------------------------------------------------------------ #
    #  Checkpointing (resume capability)                                 #
    # ------------------------------------------------------------------ #

    def _checkpoint_path(self, key: str) -> Path:
        safe_key = key.replace(" ", "_").replace("/", "_")
        return self.checkpoint_dir / f"{safe_key}.json"

    def _load_checkpoint(self, key: str) -> set[str]:
        path = self._checkpoint_path(key)
        if path.exists():
            logger.info(f"Resuming from checkpoint: {path}")
            with open(path) as f:
                return set(json.load(f))
        return set()

    def _save_checkpoint(self, key: str, processed_ids: set[str]):
        path = self._checkpoint_path(key)
        with open(path, "w") as f:
            json.dump(list(processed_ids), f)
