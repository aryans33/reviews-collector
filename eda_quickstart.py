"""
eda_quickstart.py — Run this after collecting data to validate the pipeline
and get a first look at the data distributions.

Usage: python eda_quickstart.py --city Bengaluru
"""

import argparse
import pandas as pd
from pymongo import MongoClient
from collections import Counter
import os
from dotenv import load_dotenv

load_dotenv()

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--city", default="Bengaluru")
    parser.add_argument("--mongo-uri", default=os.getenv("MONGO_URI", "mongodb://localhost:27017/"))
    parser.add_argument("--db", default=os.getenv("MONGO_DB", "swayo_analytics"))
    args = parser.parse_args()

    client = MongoClient(args.mongo_uri)
    db = client[args.db]

    # ── 1. Listings overview ───────────────────────────────────────────────
    listings = list(db.restaurants.find({"city": args.city}, {"_id": 0}))
    df = pd.DataFrame(listings)

    print(f"\n{'═'*55}")
    print(f"  EDA: {args.city} | {len(df)} restaurants collected")
    print(f"{'═'*55}")

    if df.empty:
        print("  No data found. Run collect.py first.")
        return

    # Ratings distribution
    print(f"\nRating distribution:")
    print(df["rating"].describe().round(2).to_string())

    # Top cuisines
    all_cuisines = [c for cs in df["cuisine_types"].dropna() for c in cs]
    top_cuisines = Counter(all_cuisines).most_common(10)
    print(f"\nTop 10 cuisine types:")
    for cuisine, count in top_cuisines:
        print(f"  {cuisine:<25} {count}")

    # Price level distribution
    price_map = {1: "₹", 2: "₹₹", 3: "₹₹₹", 4: "₹₹₹₹"}
    price_dist = df["price_level"].map(price_map).value_counts()
    print(f"\nPrice level distribution:\n{price_dist.to_string()}")

    # ── 2. Reviews overview ────────────────────────────────────────────────
    review_count = db.reviews.count_documents({})
    print(f"\nTotal reviews collected: {review_count}")

    # Reviews per listing
    pipeline = [
        {"$group": {"_id": "$listing_id", "count": {"$sum": 1}}},
        {"$group": {"_id": None,
                    "avg": {"$avg": "$count"},
                    "max": {"$max": "$count"},
                    "min": {"$min": "$count"}}}
    ]
    agg = list(db.reviews.aggregate(pipeline))
    if agg:
        print(f"Reviews per listing | avg={agg[0]['avg']:.1f} "
              f"max={agg[0]['max']} min={agg[0]['min']}")

    # Reviews over time (monthly buckets)
    pipeline2 = [
        {"$match": {"review_date": {"$ne": None}}},
        {"$project": {
            "year_month": {"$dateToString": {"format": "%Y-%m", "date": "$review_date"}}
        }},
        {"$group": {"_id": "$year_month", "count": {"$sum": 1}}},
        {"$sort": {"_id": 1}},
        {"$limit": 24}
    ]
    monthly = list(db.reviews.aggregate(pipeline2))
    if monthly:
        print(f"\nMonthly review volume (last 24 months):")
        for m in monthly[-12:]:
            bar = "█" * min(int(m["count"] / 5), 40)
            print(f"  {m['_id']}  {bar} {m['count']}")

    print(f"\n{'═'*55}\n")
    client.close()


if __name__ == "__main__":
    main()
