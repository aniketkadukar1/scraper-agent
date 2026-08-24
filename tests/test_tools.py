"""Unit tests for the fuzzy matcher and agent tool functions (LLD 4.8).

Runs against a small, hardcoded mock catalog (not the real data/products.json)
so tests are hermetic and fast - see `patch_catalog`.
"""

from __future__ import annotations

import pytest

from agent import catalog, tools

CATALOG = [
    {
        "id": "1001",
        "name": "Black Hawk Lamb And Rice Adult Dog Food",
        "brand": "Black Hawk",
        "category": "Dog Food",
        "description": "A lamb and rice formula for adult dogs.",
        "specs": {"Breed": "All Breeds", "Nutrition Grade": "Premium"},
        "size": "20kg",
        "url": "https://example.com/black-hawk-lamb-rice",
        "price_regular_aud": 200.99,
        "price_member_aud": 142.0,
        "currency": "AUD",
        "rating_value": 4.8,
        "rating_count": 100,
        "review_stats": {
            "avg_rating": 4.8,
            "review_count": 100,
            "pct_recommend": 95,
            "rating_histogram": {"5": 80, "4": 15, "3": 3, "2": 1, "1": 1},
            "secondary_ratings": {"Quality": 4.7, "Value": 4.5},
        },
        "reviews": [
            {
                "id": "r1",
                "rating": 5,
                "title": "Great",
                "text": "My dog loves it",
                "recommended": True,
                "verified_purchase": True,
                "date": "2024-01-01",
                "helpful_votes": 10,
            },
            {
                "id": "r2",
                "rating": 2,
                "title": "Not great",
                "text": "Upset stomach",
                "recommended": False,
                "verified_purchase": True,
                "date": "2024-02-01",
                "helpful_votes": 3,
            },
        ],
    },
    {
        "id": "1002",
        "name": "Black Hawk Chicken And Rice Adult Dog Food",
        "brand": "Black Hawk",
        "category": "Dog Food",
        "description": "A chicken and rice formula for adult dogs.",
        "specs": {},
        "size": "20kg",
        "url": "https://example.com/black-hawk-chicken-rice",
        "price_regular_aud": 200.99,
        "price_member_aud": 142.0,
        "currency": "AUD",
        "rating_value": 4.7,
        "rating_count": 50,
        # No review_stats - simulates an older cache entry predating that field,
        # exercising get_product_reviews' sample-based fallback path.
        "review_stats": None,
        "reviews": [],
    },
    {
        "id": "2001",
        "name": "Kong Classic Dog Toy",
        "brand": "KONG",
        "category": "Dog Toys",
        "description": "A durable rubber chew toy.",
        "specs": {"Material": "Natural rubber"},
        "size": "Medium",
        "url": "https://example.com/kong-classic",
        "price_regular_aud": 24.99,
        "price_member_aud": 19.99,
        "currency": "AUD",
        "rating_value": 4.6,
        "rating_count": 173,
        "review_stats": {
            "avg_rating": 4.6,
            "review_count": 173,
            "pct_recommend": 90,
            "rating_histogram": {"5": 130, "4": 30, "3": 8, "2": 3, "1": 2},
            "secondary_ratings": {"Durability": 4.5},
        },
        "reviews": [
            {
                "id": "r3",
                "rating": 5,
                "title": "Indestructible",
                "text": "Survived a year of chewing",
                "recommended": True,
                "verified_purchase": True,
                "date": "2024-03-01",
                "helpful_votes": 20,
            },
            {
                "id": "r4",
                "rating": 4,
                "title": "Good but pricey",
                "text": "Works great, a bit expensive",
                "recommended": True,
                "verified_purchase": False,
                "date": "2024-04-01",
                "helpful_votes": 5,
            },
        ],
    },
]


@pytest.fixture
def patch_catalog(monkeypatch):
    """Point agent.catalog at the fixed CATALOG above instead of data/products.json."""
    monkeypatch.setattr(catalog, "load_products", lambda: CATALOG)


# --- matcher ---------------------------------------------------------------


def test_resolve_product_exact_match(patch_catalog):
    result = catalog.resolve_product("Kong Classic Dog Toy")
    assert result["match"]["id"] == "2001"


def test_resolve_product_fuzzy_match(patch_catalog):
    result = catalog.resolve_product("kong toy")
    assert result["match"]["id"] == "2001"


def test_resolve_product_ambiguous(patch_catalog):
    result = catalog.resolve_product("Black Hawk")
    assert result.get("ambiguous") is True
    assert set(result["candidates"]) == {
        "Black Hawk Lamb And Rice Adult Dog Food",
        "Black Hawk Chicken And Rice Adult Dog Food",
    }


def test_resolve_product_not_found(patch_catalog):
    result = catalog.resolve_product("a completely unrelated product xyz")
    assert result.get("not_found") is True
    assert len(result["available"]) == len(CATALOG)


# --- get_product_details -----------------------------------------------


def test_get_product_details_found(patch_catalog):
    result = tools.get_product_details("Kong Classic Dog Toy")
    assert "error" not in result
    assert result["brand"] == "KONG"
    assert result["specs"] == {"Material": "Natural rubber"}
    assert result["price_member_aud"] == 19.99


def test_get_product_details_ambiguous(patch_catalog):
    result = tools.get_product_details("Black Hawk")
    assert result["error"] == "ambiguous_product_name"
    assert len(result["candidates"]) == 2


def test_get_product_details_not_found(patch_catalog):
    result = tools.get_product_details("totally unknown thing")
    assert result["error"] == "product_not_found"
    assert len(result["available_products"]) == len(CATALOG)


# --- get_product_reviews -------------------------------------------------


def test_get_product_reviews_uses_cached_stats(patch_catalog):
    result = tools.get_product_reviews("Kong Classic Dog Toy")
    assert result["stats"]["pct_recommend"] == 90
    assert result["stats"]["rating_histogram"] == {"5": 130, "4": 30, "3": 8, "2": 3, "1": 2}
    assert len(result["reviews"]) == 2


def test_get_product_reviews_falls_back_when_stats_missing(patch_catalog):
    result = tools.get_product_reviews("Black Hawk Chicken And Rice Adult Dog Food")
    # No review_stats and no sample reviews in the fixture -> fallback stats
    # with the overall rating carried over but no computable recommend rate.
    assert result["stats"]["avg_rating"] == 4.7
    assert result["stats"]["pct_recommend"] is None
    assert result["reviews"] == []


def test_get_product_reviews_respects_max_reviews(patch_catalog):
    result = tools.get_product_reviews("Kong Classic Dog Toy", max_reviews=1)
    assert len(result["reviews"]) == 1


# --- list_products ---------------------------------------------------------


def test_list_products(patch_catalog):
    result = tools.list_products()
    assert {p["name"] for p in result["products"]} == {p["name"] for p in CATALOG}


# --- call_tool dispatch + validation ---------------------------------------


def test_call_tool_unknown_tool(patch_catalog):
    result = tools.call_tool("delete_everything", {})
    assert result["error"] == "unknown_tool"


def test_call_tool_missing_required_argument(patch_catalog):
    result = tools.call_tool("get_product_details", {})
    assert result["error"] == "invalid_arguments"
    assert "product_name" in result["message"]


def test_call_tool_wrong_argument_type(patch_catalog):
    result = tools.call_tool("get_product_details", {"product_name": 123})
    assert result["error"] == "invalid_arguments"


def test_call_tool_valid_dispatch(patch_catalog):
    result = tools.call_tool("get_product_details", {"product_name": "Kong Classic Dog Toy"})
    assert "error" not in result
    assert result["brand"] == "KONG"


def test_call_tool_list_products_ignores_extra_args(patch_catalog):
    result = tools.call_tool("list_products", {})
    assert "products" in result
