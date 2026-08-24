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
        "specs": p.get("specs") or {},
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

    # review_stats comes from Bazaarvoice's aggregate stats for the full
    # review population; fall back to a stat computed from the cached
    # sample if an older cache entry predates that field.
    stats = p.get("review_stats")
    if not stats:
        recommended_count = sum(1 for r in all_reviews if r.get("recommended") is True)
        rated_recommend = [r for r in all_reviews if r.get("recommended") is not None]
        stats = {
            "avg_rating": p.get("rating_value"),
            "review_count": p.get("rating_count"),
            "pct_recommend": (
                round(100 * recommended_count / len(rated_recommend)) if rated_recommend else None
            ),
            "rating_histogram": {},
            "secondary_ratings": {},
        }

    return {
        "name": p["name"],
        "brand": p["brand"],
        "stats": stats,
        "note": (
            f"stats reflects all reviews on Petbarn; the {len(reviews)} reviews "
            "below are a sample of the most helpful ones."
        ),
        "sample_size": len(all_reviews),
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

_SCHEMA_BY_NAME = {t["function"]["name"]: t["function"]["parameters"] for t in TOOL_SCHEMAS}
_JSON_TYPE_TO_PYTHON: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "object": dict,
    "array": list,
}


def _validate_arguments(name: str, arguments: dict[str, Any]) -> str | None:
    """Validate ``arguments`` against the tool's declared JSON schema.

    Returns a human-readable validation error, or None if the arguments are
    well-formed. Called before dispatch so a malformed tool call from the
    model comes back as a clear error it can react to, rather than an
    uncaught exception.
    """
    schema = _SCHEMA_BY_NAME.get(name)
    if schema is None:
        return None
    if not isinstance(arguments, dict):
        return "arguments must be a JSON object"

    for required_name in schema.get("required", []):
        if required_name not in arguments:
            return f"missing required argument: {required_name!r}"

    properties = schema.get("properties", {})
    for arg_name, arg_value in arguments.items():
        prop_schema = properties.get(arg_name)
        if prop_schema is None or arg_value is None:
            continue
        expected_type = _JSON_TYPE_TO_PYTHON.get(prop_schema.get("type"))
        if expected_type is not None and not isinstance(arg_value, expected_type):
            return (
                f"argument {arg_name!r} should be of type "
                f"{prop_schema['type']!r}, got {type(arg_value).__name__}"
            )
    return None


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute a tool by name with the given arguments, returning a JSON-safe dict."""
    handler = _DISPATCH.get(name)
    if handler is None:
        return {"error": "unknown_tool", "message": f"No such tool: {name}"}

    validation_error = _validate_arguments(name, arguments)
    if validation_error:
        return {
            "error": "invalid_arguments",
            "message": f"Arguments failed schema validation: {validation_error}",
        }

    try:
        return handler(arguments)
    except TypeError as exc:
        return {"error": "invalid_arguments", "message": str(exc)}
