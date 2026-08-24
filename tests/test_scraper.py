"""Unit tests for scraper/petbarn.py's resilience helpers (HLD 3.7/3.8, LLD 4.5).

Uses unittest.mock throughout so these tests don't depend on network access
or Petbarn's live site being reachable/stable during a test run.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from scraper import petbarn


def _mock_response(status_code: int = 200, text: str = "", json_data: dict | None = None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.json.return_value = json_data or {}
    if status_code >= 400:
        resp.raise_for_status.side_effect = requests.HTTPError(f"{status_code} error")
    else:
        resp.raise_for_status.return_value = None
    return resp


class TestRequestWithRetry:
    def test_succeeds_first_try(self, monkeypatch):
        good = _mock_response(200, text="ok")
        monkeypatch.setattr(petbarn.requests, "get", MagicMock(return_value=good))
        resp = petbarn._request_with_retry("http://example.com", headers={})
        assert resp.text == "ok"

    def test_retries_on_429_then_succeeds(self, monkeypatch):
        bad = _mock_response(429)
        good = _mock_response(200, text="ok")
        mock_get = MagicMock(side_effect=[bad, good])
        monkeypatch.setattr(petbarn.requests, "get", mock_get)
        monkeypatch.setattr(petbarn.time, "sleep", lambda s: None)

        resp = petbarn._request_with_retry("http://example.com", headers={})

        assert resp.text == "ok"
        assert mock_get.call_count == 2

    def test_gives_up_after_max_attempts(self, monkeypatch):
        bad = _mock_response(503)
        mock_get = MagicMock(return_value=bad)
        monkeypatch.setattr(petbarn.requests, "get", mock_get)
        monkeypatch.setattr(petbarn.time, "sleep", lambda s: None)

        with pytest.raises(petbarn.ScrapeError):
            petbarn._request_with_retry("http://example.com", headers={})

        assert mock_get.call_count == petbarn._MAX_ATTEMPTS

    def test_does_not_retry_on_404(self, monkeypatch):
        bad = _mock_response(404)
        mock_get = MagicMock(return_value=bad)
        monkeypatch.setattr(petbarn.requests, "get", mock_get)

        with pytest.raises(requests.HTTPError):
            petbarn._request_with_retry("http://example.com", headers={})

        assert mock_get.call_count == 1

    def test_retries_on_timeout_then_succeeds(self, monkeypatch):
        good = _mock_response(200, text="ok")
        mock_get = MagicMock(side_effect=[requests.Timeout(), good])
        monkeypatch.setattr(petbarn.requests, "get", mock_get)
        monkeypatch.setattr(petbarn.time, "sleep", lambda s: None)

        resp = petbarn._request_with_retry("http://example.com", headers={})

        assert resp.text == "ok"
        assert mock_get.call_count == 2


class TestRobotsCompliance:
    def setup_method(self):
        petbarn._robot_parser = None
        petbarn._robot_parser_unavailable = False

    def teardown_method(self):
        petbarn._robot_parser = None
        petbarn._robot_parser_unavailable = False

    def test_disallowed_path_raises(self, monkeypatch):
        parser = MagicMock()
        parser.can_fetch.return_value = False
        monkeypatch.setattr(petbarn, "_get_robot_parser", lambda: parser)

        with pytest.raises(petbarn.ScrapeError):
            petbarn._ensure_allowed("https://www.petbarn.com.au/admin/secret")

    def test_allowed_path_passes(self, monkeypatch):
        parser = MagicMock()
        parser.can_fetch.return_value = True
        monkeypatch.setattr(petbarn, "_get_robot_parser", lambda: parser)

        petbarn._ensure_allowed("https://www.petbarn.com.au/p/some-product/123")

    def test_unreachable_robots_txt_fails_open(self, monkeypatch):
        monkeypatch.setattr(petbarn, "_get_robot_parser", lambda: None)

        petbarn._ensure_allowed("https://www.petbarn.com.au/p/some-product/123")


class TestExtractSpecs:
    def test_extracts_labelled_attributes_and_skips_sku(self):
        html = (
            r'{\"__typename\":\"AdditionalAttributes\",\"code\":\"sku\",\"label\":\"SKU\",\"value\":\"abc\"}'
            r'{\"__typename\":\"AdditionalAttributes\",\"code\":\"breed\",\"label\":\"Breed\",\"value\":\"All Breeds\"}'
        )
        assert petbarn._extract_specs(html) == {"Breed": "All Breeds"}

    def test_no_attributes_returns_empty_dict(self):
        assert petbarn._extract_specs("<html>nothing here</html>") == {}


class TestSanitizeHtmlFragment:
    def test_strips_script_and_style_tags(self):
        fragment = "Hello <script>alert(1)</script>World<style>body{color:red}</style>!"
        assert petbarn._sanitize_html_fragment(fragment) == "Hello World!"

    def test_leaves_plain_text_untouched(self):
        assert petbarn._sanitize_html_fragment("Just plain text.") == "Just plain text."


class TestExtractReviewStats:
    def test_builds_stats_from_filtered_review_statistics(self):
        payload = {
            "Includes": {
                "Products": {
                    "123": {
                        "FilteredReviewStatistics": {
                            "AverageOverallRating": 4.5123,
                            "TotalReviewCount": 10,
                            "RecommendedCount": 8,
                            "NotRecommendedCount": 2,
                            "RatingDistribution": [
                                {"RatingValue": 5, "Count": 6},
                                {"RatingValue": 1, "Count": 2},
                            ],
                            "SecondaryRatingsAverages": {
                                "Quality": {"AverageRating": 4.2},
                            },
                        }
                    }
                }
            }
        }
        stats = petbarn._extract_review_stats(payload, "123")
        assert stats["avg_rating"] == 4.51
        assert stats["review_count"] == 10
        assert stats["pct_recommend"] == 80
        assert stats["rating_histogram"] == {"5": 6, "1": 2}
        assert stats["secondary_ratings"] == {"Quality": 4.2}

    def test_missing_product_returns_empty_stats(self):
        stats = petbarn._extract_review_stats({"Includes": {"Products": {}}}, "999")
        assert stats["avg_rating"] is None
        assert stats["pct_recommend"] is None
        assert stats["rating_histogram"] == {}
        assert stats["secondary_ratings"] == {}
