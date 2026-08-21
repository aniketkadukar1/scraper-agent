"""Offline ingestion script: scrapes a curated set of Petbarn products and
their customer reviews, then writes the result to data/products.json.

The deployed Streamlit app reads from that cached JSON file rather than
scraping live on every chat turn - it's faster, avoids hammering Petbarn's
servers on each user question, and keeps the demo working even if Petbarn
changes its markup or rate-limits us between now and when someone reviews it.

Re-run this script any time to refresh the cache:

    uv run python scripts/scrape_products.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scraper.petbarn import scrape_product  # noqa: E402

# A spread across food / treats / toys / litter and dog / cat, including a
# same-brand pair (Black Hawk Lamb & Rice vs Chicken & Rice) so the chatbot's
# "compare product X and Y" example query has an obvious pair to try.
PRODUCT_URLS = [
    "https://www.petbarn.com.au/p/black-hawk-lamb-rice-adult-dog-food/127959",
    "https://www.petbarn.com.au/p/black-hawk-chicken-rice-adult-dog-food/127958",
    "https://www.petbarn.com.au/p/royal-canin-medium-adult-dog-food/29371",
    "https://www.petbarn.com.au/p/taste-of-the-wild-pacific-stream-adult-dog-food/139580",
    "https://www.petbarn.com.au/p/royal-canin-feline-indoor-cat-food/30295",
    "https://www.petbarn.com.au/p/hill-s-science-diet-sensitive-stomach-skin-adult-cat-food/140227",
    "https://www.petbarn.com.au/p/kong-dog-classic-toy/11734",
    "https://www.petbarn.com.au/p/breeders-choice-cat-litter/117874",
    "https://www.petbarn.com.au/p/greenies-roast-chicken-cat-treat/142952",
    "https://www.petbarn.com.au/p/leaps-bounds-salmon-with-pumpkin-dog-jerky/142511",
]

OUTPUT_PATH = Path(__file__).resolve().parent.parent / "data" / "products.json"
REVIEW_LIMIT = 20
DELAY_BETWEEN_REQUESTS_SECONDS = 1.5


def main() -> None:
    products = []
    for i, url in enumerate(PRODUCT_URLS, start=1):
        print(f"[{i}/{len(PRODUCT_URLS)}] Scraping {url}")
        try:
            product = scrape_product(url, review_limit=REVIEW_LIMIT)
        except Exception as exc:  # noqa: BLE001 - keep ingesting on per-product failure
            print(f"  FAILED: {exc}")
            continue

        print(
            f"  OK: {product['name']} | {product['brand']} | "
            f"rating {product['rating_value']} ({product['rating_count']} total) | "
            f"{len(product['reviews'])} reviews fetched"
        )
        products.append(product)

        if i < len(PRODUCT_URLS):
            time.sleep(DELAY_BETWEEN_REQUESTS_SECONDS)

    if not products:
        print("No products scraped successfully - leaving existing cache untouched.")
        sys.exit(1)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(
        json.dumps(products, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print(f"\nWrote {len(products)} products to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
