"""Tool definitions the LLM can invoke, plus the dispatcher that executes them.

Two tools satisfy the assignment's required agentic capabilities:
  - get_product_details: specs, pricing, brand, basic details for a product.
  - get_product_reviews: customer reviews, ratings, and review-level signal
    (recommended %, verified purchase, helpfulness) for a product, which the
    LLM then reasons over to answer sentiment/pros-cons/comparison questions.

A third, small helper (list_products) lets the model recover gracefully when
it doesn't know - or misremembers - the exact product name, rather than
guessing. All three read from the cached scrape (agent/catalog.py) so tool
calls are fast and don't depend on Petbarn being reachable at chat time.
"""

from __future__ import annotations

from typing import Any

from agent.catalog import list_catalog, resolve_product

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_product_details",
            "description": (
                "Fetch specifications, pricing, brand, and basic details for a "
                "single product in the Petbarn catalog. Use this whenever the "
                "user asks about price, brand, size, ingredients, or what a "
                "product is / is for."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_name": {
                        "type": "string",
                        "description": (
                            "The product's name as the user referred to it, e.g. "
                            "'Black Hawk Lamb and Rice' or 'Kong toy'. Partial "
                            "names and brand names are fine."
                        ),
                    }
                },
                "required": ["product_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_product_reviews",
            "description": (
                "Fetch customer reviews and ratings for a single product in the "
                "Petbarn catalog, including review text, star ratings, whether "
                "the reviewer recommends the product, and verified-purchase "
                "status. Use this whenever the user asks what customers think, "
                "about sentiment, pros/cons, quality, or wants a comparison "
                "between products (call it once per product)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_name": {
                        "type": "string",
                        "description": "The product's name as the user referred to it.",
                    },
                    "max_reviews": {
                        "type": "integer",
                        "description": "Maximum number of individual reviews to return (default 8, max 20).",
                        "minimum": 1,
                        "maximum": 20,
                    },
                },
                "required": ["product_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_products",
            "description": (
                "List every product available in the Petbarn catalog this "
                "assistant has data for, with brand and category. Use this if "
                "you're unsure whether a product the user mentioned is in the "
                "catalog, or to suggest what can be asked about."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def _disambiguation_error(resolution: dict[str, Any]) -> dict[str, Any]:
    if resolution.get("ambiguous"):
        return {
            "error": "ambiguous_product_name",
            "message": (
                "More than one catalog product matches that name. Ask the user "
                "which one they mean, or call the tool again with a more "
                "specific name."
            ),
            "candidates": resolution["candidates"],
        }
    return {
        "error": "product_not_found",
        "message": (
            "No catalog product matches that name. Tell the user it isn't in "
            "the catalog, and optionally suggest close options."
        ),
        "available_products": resolution["available"],
    }


def get_product_details(product_name: str) -> dict[str, Any]:
    resolution = resolve_product(product_name)
    if "match" not in resolution:
        return _disambiguation_error(resolution)

    p = resolution["match"]
    return {
        "name": p["name"],
        "brand": p["brand"],
        "category": p.get("category"),
        "description": p.get("description"),
        "size": p.get("size"),
        "price_regular_aud": p.get("price_regular_aud"),
        "price_member_aud": p.get("price_member_aud"),
        "currency": p.get("currency", "AUD"),
        "overall_rating": p.get("rating_value"),
        "overall_rating_count": p.get("rating_count"),
        "product_url": p.get("url"),
    }


def get_product_reviews(product_name: str, max_reviews: int = 8) -> dict[str, Any]:
    resolution = resolve_product(product_name)
    if "match" not in resolution:
        return _disambiguation_error(resolution)

    p = resolution["match"]
    all_reviews = p.get("reviews", [])
    max_reviews = max(1, min(max_reviews or 8, len(all_reviews) or 1, 20))
    reviews = all_reviews[:max_reviews]

    recommended_count = sum(1 for r in all_reviews if r.get("recommended") is True)
    rated_recommend = [r for r in all_reviews if r.get("recommended") is not None]
    recommend_pct = (
        round(100 * recommended_count / len(rated_recommend)) if rated_recommend else None
    )

    return {
        "name": p["name"],
        "brand": p["brand"],
        "overall_rating": p.get("rating_value"),
        "overall_rating_count": p.get("rating_count"),
        "note": (
            f"overall_rating/overall_rating_count reflect all reviews on Petbarn; "
            f"the {len(reviews)} reviews below are a sample of the most helpful ones."
        ),
        "sample_size": len(all_reviews),
        "pct_reviewers_recommend_in_sample": recommend_pct,
        "reviews": [
            {
                "rating": r.get("rating"),
                "title": r.get("title"),
                "text": r.get("text"),
                "recommended": r.get("recommended"),
                "verified_purchase": r.get("verified_purchase"),
                "date": r.get("date"),
                "helpful_votes": r.get("helpful_votes"),
            }
            for r in reviews
        ],
    }


def list_products() -> dict[str, Any]:
    return {"products": list_catalog()}


_DISPATCH = {
    "get_product_details": lambda args: get_product_details(**args),
    "get_product_reviews": lambda args: get_product_reviews(**args),
    "list_products": lambda args: list_products(),
}


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute a tool by name with the given arguments, returning a JSON-safe dict."""
    handler = _DISPATCH.get(name)
    if handler is None:
        return {"error": "unknown_tool", "message": f"No such tool: {name}"}
    try:
        return handler(arguments)
    except TypeError as exc:
        return {"error": "invalid_arguments", "message": str(exc)}
