"""In-memory product catalog loaded from the cached scrape (data/products.json).

Chat tools receive free-text product names from the LLM (echoing whatever the
user typed, which may be partial, mis-cased, or missing the brand). This
module resolves that free text to a specific cached product record via a
lightweight fuzzy match, and flags ambiguity instead of silently guessing.
"""

from __future__ import annotations

import json
import os
import re
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any

DATA_PATH = Path(
    os.environ.get("CACHE_PATH") or (Path(__file__).resolve().parent.parent / "data" / "products.json")
)

# How much better the best match needs to be than the runner-up before we
# commit to it automatically, rather than asking the caller to disambiguate.
_CONFIDENT_MARGIN = 0.15
_MIN_SCORE = 0.35


@lru_cache(maxsize=1)
def load_products() -> list[dict[str, Any]]:
    if not DATA_PATH.exists():
        raise FileNotFoundError(
            f"{DATA_PATH} not found. Run `uv run python scripts/scrape_products.py` "
            "to populate the product cache first."
        )
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", " ", text.lower()).strip()


def _score(query_norm: str, product: dict[str, Any]) -> float:
    name = _normalize(product["name"])
    brand = _normalize(product.get("brand") or "")
    haystack = f"{brand} {name}".strip()

    if query_norm == name or query_norm == brand:
        return 1.0

    ratio = SequenceMatcher(None, query_norm, name).ratio()

    q_tokens = set(query_norm.split())
    haystack_tokens = set(haystack.split())
    token_overlap = len(q_tokens & haystack_tokens) / max(len(q_tokens), 1)

    substring_bonus = 0.2 if query_norm and query_norm in haystack else 0.0

    return min(1.0, max(ratio, token_overlap) + substring_bonus)


def find_matches(query: str, limit: int = 5) -> list[tuple[float, dict[str, Any]]]:
    """Return (score, product) pairs for a free-text query, best first."""
    query_norm = _normalize(query)
    scored = [(_score(query_norm, p), p) for p in load_products()]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[:limit]


def resolve_product(query: str) -> dict[str, Any]:
    """Resolve a free-text product name to exactly one cached product.

    Returns a dict shaped either as ``{"match": <product>}`` on a confident
    match, or ``{"ambiguous": True, "candidates": [...]}`` /
    ``{"not_found": True, "available": [...]}`` so the calling tool can hand
    the LLM enough context to ask the user to clarify instead of guessing.
    """
    # An exact match on a product's full name is unambiguous by definition,
    # even if a same-brand sibling product's name scores nearly as high on
    # the fuzzy path below (e.g. two products differing only in flavor).
    query_norm = _normalize(query)
    exact_name_matches = [p for p in load_products() if _normalize(p["name"]) == query_norm]
    if len(exact_name_matches) == 1:
        return {"match": exact_name_matches[0]}

    matches = find_matches(query)
    if not matches or matches[0][0] < _MIN_SCORE:
        return {"not_found": True, "available": [p["name"] for p in load_products()]}

    best_score, best_product = matches[0]
    runner_up_score = matches[1][0] if len(matches) > 1 else 0.0

    if best_score - runner_up_score >= _CONFIDENT_MARGIN:
        return {"match": best_product}

    close_candidates = [p["name"] for score, p in matches if best_score - score < _CONFIDENT_MARGIN]
    return {"ambiguous": True, "candidates": close_candidates}


def list_catalog() -> list[dict[str, Any]]:
    return [
        {
            "name": p["name"],
            "brand": p["brand"],
            "category": p.get("category"),
            "rating_value": p.get("rating_value"),
            "rating_count": p.get("rating_count"),
        }
        for p in load_products()
    ]
