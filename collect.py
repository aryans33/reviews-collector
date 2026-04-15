"""
Swayo Restaurant Analytics — Data Collection Pipeline
SPJIMR Industry Project

Usage:
    python collect.py --source google --city "Bengaluru" --cuisine "biryani" --limit 100
    python collect.py --source zomato --city "Bengaluru" --limit 200
    python collect.py --source both --city "Bengaluru" --limit 500
"""

import argparse
import logging
import sys
from datetime import datetime
from collectors.google_places import GooglePlacesCollector
from collectors.zomato_scraper import ZomatoScraper
from collectors.storage import MongoStorage
from collectors.pipeline import DataPipeline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(f"logs/collect_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log")
    ]
)
logger = logging.getLogger("swayo.collect")


def main():
    parser = argparse.ArgumentParser(description="Swayo Restaurant Data Collector")
    parser.add_argument("--source", choices=["google", "zomato", "both"], default="both")
    parser.add_argument("--city", default="Bengaluru")
    parser.add_argument("--cuisine", default=None, help="Filter by cuisine type")
    parser.add_argument("--limit", type=int, default=100, help="Max listings to collect")
    parser.add_argument("--reviews-per-listing", type=int, default=50)
    parser.add_argument("--mongo-uri", default="mongodb://localhost:27017/")
    parser.add_argument("--db", default="swayo_analytics")
    parser.add_argument("--dry-run", action="store_true", help="Parse only, don't save to DB")
    args = parser.parse_args()

    logger.info(f"Starting Swayo collection | source={args.source} city={args.city} limit={args.limit}")

    storage = MongoStorage(args.mongo_uri, args.db) if not args.dry_run else None
    pipeline = DataPipeline(storage)

    if args.source in ("google", "both"):
        collector = GooglePlacesCollector()
        pipeline.run(collector, city=args.city, cuisine=args.cuisine,
                     limit=args.limit, reviews_per_listing=args.reviews_per_listing)

    if args.source in ("zomato", "both"):
        collector = ZomatoScraper()
        pipeline.run(collector, city=args.city, cuisine=args.cuisine,
                     limit=args.limit, reviews_per_listing=args.reviews_per_listing)

    pipeline.print_summary()


if __name__ == "__main__":
    import os
    os.makedirs("logs", exist_ok=True)
    main()
