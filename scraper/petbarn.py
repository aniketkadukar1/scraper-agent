"""Live scraping helpers for petbarn.com.au product pages and reviews.

Product details are read from the schema.org ``ProductGroup``/``Product``
JSON-LD block Petbarn embeds in each product page's server-rendered HTML,
plus a small "additional attributes" table (advice/care, feeding guide,
breed, nutrition grade, ...) embedded in the page's Next.js flight payload.
Reviews and their aggregate statistics (rating histogram, secondary
ratings, recommend rate) are read from the public Bazaarvoice "BFD" feed
(``apps.bazaarvoice.com``) that Petbarn's own frontend calls to render its
reviews tab - it requires a handful of browser-like headers but no
authentication beyond the static, publicly-visible client/displaycode pair.

Both endpoints are plain HTTP + JSON, so no headless browser is needed.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import time
from datetime import datetime, timezone
from typing import Any
from urllib.robotparser import RobotFileParser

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
# accordion panel instead. Petbarn's other accordion panels (Ingredients,
# Returns Policy) are not always server-rendered with body text, so they
# aren't scraped separately - the Description panel already covers most of
# that content in practice.
_DESCRIPTION_PANEL_RE = re.compile(
    r'data-identifier-id="description-text"[^>]*>(.*?)</div>', re.S
)
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)

# "Additional attributes" spec table (advice_care, feeding_guide, breed,
# nutrition_grade, ...), embedded as an escaped JSON fragment inside the
# page's Next.js RSC flight payload rather than the JSON-LD block.
_SPEC_ATTR_RE = re.compile(
    r'\{\\"__typename\\":\\"AdditionalAttributes\\",\\"code\\":\\"(.*?)\\",'
    r'\\"label\\":\\"(.*?)\\",\\"value\\":\\"(.*?)\\"\}'
)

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
_MAX_ATTEMPTS = 3
_RETRY_STATUS_CODES = {403, 429, 500, 502, 503, 504}
_INITIAL_BACKOFF_SECONDS = 1.0


class ScrapeError(RuntimeError):
    """Raised when a Petbarn page or the reviews feed can't be parsed."""


def _request_with_retry(url: str, *, headers: dict[str, str], params: dict[str, Any] | None = None) -> requests.Response:
    """GET ``url`` with exponential backoff on timeouts and 403/429/5xx.

    Up to ``_MAX_ATTEMPTS`` attempts total, doubling the delay each retry.
    Other client errors (e.g. 404) fail immediately without retrying.
    """
    delay = _INITIAL_BACKOFF_SECONDS
    last_error: Exception | None = None

    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=REQUEST_TIMEOUT)
        except (requests.Timeout, requests.ConnectionError) as exc:
            last_error = exc
        else:
            if resp.status_code not in _RETRY_STATUS_CODES:
                resp.raise_for_status()
                return resp
            last_error = requests.HTTPError(f"HTTP {resp.status_code} for {url}")

        if attempt < _MAX_ATTEMPTS:
            time.sleep(delay)
            delay *= 2

    raise ScrapeError(f"Failed to fetch {url} after {_MAX_ATTEMPTS} attempts: {last_error}")


_robot_parser: RobotFileParser | None = None
_robot_parser_unavailable = False


def _get_robot_parser() -> RobotFileParser | None:
    """Fetch and cache robots.txt; returns None if it couldn't be retrieved.

    Failing to fetch robots.txt fails open (doesn't block ingestion on a
    transient network issue) - it's checked defensively, not because
    Petbarn's disallowed paths are expected to overlap with product pages.
    """
    global _robot_parser, _robot_parser_unavailable
    if _robot_parser is not None or _robot_parser_unavailable:
        return _robot_parser
    parser = RobotFileParser()
    parser.set_url(f"{BASE_URL}/robots.txt")
    try:
        parser.read()
    except Exception:
        _robot_parser_unavailable = True
        return None
    _robot_parser = parser
    return parser


def _ensure_allowed(url: str) -> None:
    parser = _get_robot_parser()
    if parser is not None and not parser.can_fetch(_HTML_HEADERS["User-Agent"], url):
        raise ScrapeError(f"{url} is disallowed by {BASE_URL}/robots.txt - refusing to fetch")


def _sanitize_html_fragment(fragment: str) -> str:
    """Strip script/style tags from a scraped HTML fragment before it's used."""
    return _SCRIPT_STYLE_RE.sub("", fragment)


def _clean_attr_text(raw: str) -> str:
    """Best-effort unescape of text captured from the page's escaped JSON payload."""
    text = raw.replace('\\"', '"').replace("\\/", "/").replace("\\n", " ").replace("\\t", " ")
    text = text.replace("\\\\", "\\").replace("\\", "")
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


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
    fragment = _sanitize_html_fragment(match.group(1))
    text = _TAG_RE.sub("", fragment)
    text = html_lib.unescape(text).strip()
    return text or fallback


def _extract_specs(html: str) -> dict[str, str]:
    """Extract the product's key/value spec table (advice, feeding guide, breed, ...).

    Skips the "sku" attribute since the SKU is already tracked as its own field.
    """
    specs: dict[str, str] = {}
    for code, label, value in _SPEC_ATTR_RE.findall(html):
        if code.strip().lower() == "sku":
            continue
        clean_label = _clean_attr_text(label)
        clean_value = _clean_attr_text(value)
        if clean_label and clean_value:
            specs[clean_label] = clean_value
    return specs


def _member_price(offer: dict[str, Any]) -> float | None:
    for spec in offer.get("priceSpecification", []) or []:
        if spec.get("validForMemberTier"):
            try:
                return float(spec["price"])
            except (TypeError, ValueError):
                return None
    return None


def fetch_product_details(url: str) -> dict[str, Any]:
    """Scrape name/brand/price/description/specs/rating summary from a Petbarn PDP."""
    _ensure_allowed(url)
    product_id = url.rstrip("/").rsplit("/", 1)[-1]
    resp = _request_with_retry(url, headers=_HTML_HEADERS)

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
        "specs": _extract_specs(resp.text),
        "size": variant.get("size"),
        "url": url,
        "image": variant.get("image") or group.get("image"),
        "price_regular_aud": regular_price,
        "price_member_aud": _member_price(offer),
        "currency": offer.get("priceCurrency", "AUD"),
        "rating_value": rating.get("ratingValue"),
        "rating_count": rating.get("reviewCount"),
    }


def _extract_review_stats(payload: dict[str, Any], product_id: str) -> dict[str, Any]:
    """Build a sentiment/rating-snapshot summary from Bazaarvoice's product stats block."""
    product_info = (payload.get("Includes", {}).get("Products", {}) or {}).get(product_id, {})
    raw_stats = product_info.get("FilteredReviewStatistics") or product_info.get("ReviewStatistics") or {}

    recommended = raw_stats.get("RecommendedCount")
    not_recommended = raw_stats.get("NotRecommendedCount")
    pct_recommend = None
    if recommended is not None and not_recommended is not None:
        total = recommended + not_recommended
        if total > 0:
            pct_recommend = round(100 * recommended / total)

    rating_histogram = {
        str(entry["RatingValue"]): entry["Count"]
        for entry in raw_stats.get("RatingDistribution", []) or []
        if "RatingValue" in entry
    }

    secondary_ratings = {
        label: round(info["AverageRating"], 2)
        for label, info in (raw_stats.get("SecondaryRatingsAverages") or {}).items()
        if "AverageRating" in info
    }

    avg_rating = raw_stats.get("AverageOverallRating")

    return {
        "avg_rating": round(avg_rating, 2) if avg_rating is not None else None,
        "review_count": raw_stats.get("TotalReviewCount"),
        "pct_recommend": pct_recommend,
        "rating_histogram": rating_histogram,
        "secondary_ratings": secondary_ratings,
    }


def fetch_reviews(product_id: str, limit: int = 20) -> dict[str, Any]:
    """Fetch customer reviews plus aggregate stats for a product via the Bazaarvoice feed.

    Reviews are sorted by helpfulness so the most substantive, highest-signal
    reviews (both positive and critical) come back first within ``limit``.
    Returns ``{"reviews": [...], "stats": {...}}`` - stats covers the full
    review population (avg rating, histogram, recommend %), independent of
    how many individual reviews were fetched into the sample.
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
    resp = _request_with_retry(f"{_BV_BASE}/reviews.json", headers=_BV_HEADERS, params=params)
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

    return {"reviews": reviews, "stats": _extract_review_stats(payload, product_id)}


def scrape_product(url: str, review_limit: int = 20) -> dict[str, Any]:
    """Scrape full product details + reviews for a single Petbarn product page."""
    details = fetch_product_details(url)
    review_data = fetch_reviews(details["id"], limit=review_limit)
    details["reviews"] = review_data["reviews"]
    details["review_stats"] = review_data["stats"]
    details["scraped_at"] = datetime.now(timezone.utc).isoformat()
    return details
