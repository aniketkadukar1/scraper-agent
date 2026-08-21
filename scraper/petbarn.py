"""Live scraping helpers for petbarn.com.au product pages and reviews.

Product details are read from the schema.org ``ProductGroup``/``Product``
JSON-LD block Petbarn embeds in each product page's server-rendered HTML.
Reviews are read from the public Bazaarvoice "BFD" feed
(``apps.bazaarvoice.com``) that Petbarn's own frontend calls to render its
reviews tab - it requires a handful of browser-like headers but no
authentication beyond the static, publicly-visible client/displaycode pair.

Both endpoints are plain HTTP + JSON, so no headless browser is needed.
"""

from __future__ import annotations

import html as html_lib
import json
import re
from datetime import datetime, timezone
from typing import Any

import requests

BASE_URL = "https://www.petbarn.com.au"

_HTML_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "en-AU,en;q=0.9",
}

_LD_JSON_RE = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)

# The JSON-LD "description" is generic SEO boilerplate ("Buy X for your pet.
# Shop online with Petbarn today."). The actual marketing copy (ingredients,
# feeding guidance, etc.) lives in the page's plain-text "Description"
# accordion panel instead.
_DESCRIPTION_PANEL_RE = re.compile(
    r'data-identifier-id="description-text"[^>]*>(.*?)</div>', re.S
)
_TAG_RE = re.compile(r"<[^>]+>")

# Bazaarvoice "Big Front Door" feed. The client id and displaycode are
# static, publicly-visible identifiers (they appear in every page load's
# network requests) rather than secrets.
_BV_BASE = "https://apps.bazaarvoice.com/bfd/v1/clients/petbarn-au/api-products/cv2/resources/data"
_BV_DISPLAYCODE = "26118-en_au"
_BV_HEADERS = {
    **_HTML_HEADERS,
    "Referer": f"{BASE_URL}/",
    "Origin": BASE_URL,
    "Bv-Bfd-Token": "26118,main_site,en_AU",
    "Accept": "application/json, text/plain, */*",
    "Sec-Fetch-Site": "cross-site",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
}

REQUEST_TIMEOUT = 20


class ScrapeError(RuntimeError):
    """Raised when a Petbarn page or the reviews feed can't be parsed."""


def _extract_ld_json_blocks(html: str) -> list[dict[str, Any]]:
    blocks = []
    for raw in _LD_JSON_RE.findall(html):
        try:
            blocks.append(json.loads(raw))
        except json.JSONDecodeError:
            continue
    return blocks


def _find_product_group(
    blocks: list[dict[str, Any]], product_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (product_group, matching_variant) for the given product id/SKU."""
    for block in blocks:
        if block.get("@type") != "ProductGroup":
            continue
        variants = block.get("hasVariant", []) or []
        for variant in variants:
            if str(variant.get("sku")) == str(product_id):
                return block, variant
        if variants:
            return block, variants[0]
    raise ScrapeError(f"No ProductGroup JSON-LD found for product id {product_id!r}")


def _extract_description(html: str, fallback: str | None) -> str | None:
    match = _DESCRIPTION_PANEL_RE.search(html)
    if not match:
        return fallback
    text = _TAG_RE.sub("", match.group(1))
    text = html_lib.unescape(text).strip()
    return text or fallback


def _member_price(offer: dict[str, Any]) -> float | None:
    for spec in offer.get("priceSpecification", []) or []:
        if spec.get("validForMemberTier"):
            try:
                return float(spec["price"])
            except (TypeError, ValueError):
                return None
    return None


def fetch_product_details(url: str) -> dict[str, Any]:
    """Scrape name/brand/price/description/rating summary from a Petbarn PDP."""
    product_id = url.rstrip("/").rsplit("/", 1)[-1]
    resp = requests.get(url, headers=_HTML_HEADERS, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()

    blocks = _extract_ld_json_blocks(resp.text)
    group, variant = _find_product_group(blocks, product_id)
    offer = variant.get("offers", {}) or {}
    rating = variant.get("aggregateRating") or group.get("aggregateRating") or {}

    try:
        regular_price = float(offer["price"]) if offer.get("price") else None
    except (TypeError, ValueError):
        regular_price = None

    fallback_description = group.get("description") or variant.get("description")

    return {
        "id": product_id,
        "name": group.get("name") or variant.get("name"),
        "brand": (group.get("brand") or variant.get("brand") or {}).get("name"),
        "category": group.get("category"),
        "description": _extract_description(resp.text, fallback_description),
        "size": variant.get("size"),
        "url": url,
        "image": variant.get("image") or group.get("image"),
        "price_regular_aud": regular_price,
        "price_member_aud": _member_price(offer),
        "currency": offer.get("priceCurrency", "AUD"),
        "rating_value": rating.get("ratingValue"),
        "rating_count": rating.get("reviewCount"),
    }


def fetch_reviews(product_id: str, limit: int = 20) -> list[dict[str, Any]]:
    """Fetch customer reviews for a product id via Petbarn's Bazaarvoice feed.

    Reviews are sorted by helpfulness so the most substantive, highest-signal
    reviews (both positive and critical) come back first within ``limit``.
    """
    params = {
        "resource": "reviews",
        "filter": [
            f"productid:eq:{product_id}",
            "contentlocale:eq:en*,en_AU,en_AU",
            "isratingsonly:eq:false",
        ],
        "filter_reviews": "contentlocale:eq:en*,en_AU,en_AU",
        "include": "authors,products,comments",
        "filteredstats": "reviews",
        "Stats": "Reviews",
        "limit": limit,
        "offset": 0,
        "sort": "totalpositivefeedbackcount:desc",
        "apiversion": "5.5",
        "displaycode": _BV_DISPLAYCODE,
    }
    resp = requests.get(
        f"{_BV_BASE}/reviews.json",
        params=params,
        headers=_BV_HEADERS,
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    payload = resp.json().get("response") or {}

    reviews = []
    for r in payload.get("Results", []):
        reviews.append(
            {
                "id": r.get("Id"),
                "rating": r.get("Rating"),
                "title": r.get("Title"),
                "text": r.get("ReviewText"),
                "author": r.get("UserNickname"),
                "location": r.get("UserLocation"),
                "date": r.get("SubmissionTime"),
                "recommended": r.get("IsRecommended"),
                "verified_purchase": "verifiedPurchaser" in (r.get("Badges") or {}),
                "helpful_votes": r.get("TotalPositiveFeedbackCount"),
            }
        )
    return reviews


def scrape_product(url: str, review_limit: int = 20) -> dict[str, Any]:
    """Scrape full product details + reviews for a single Petbarn product page."""
    details = fetch_product_details(url)
    details["reviews"] = fetch_reviews(details["id"], limit=review_limit)
    details["scraped_at"] = datetime.now(timezone.utc).isoformat()
    return details
