"""Station part-metadata resolution: exact match, ambiguity guard, cookies."""
from __future__ import annotations

import json

import pytest

import partmeta


def test_resolve_exact_match_wins(monkeypatch):
    payload = {
        "Data": [
            {"ItemId": 1, "PartNumber": "ABC", "Title": "Wrong part"},
            {"ItemId": 2, "PartNumber": "XYZ", "Title": "Right part"},
        ]
    }

    def fake_get_json(url, cookie):
        if "GetItemSearchResult" in url:
            return payload
        return {"Data": {"ItemId": 2, "Title": "Right part", "ImageUrl": "https://x/p.jpg"}}

    monkeypatch.setattr(partmeta, "_get_json", fake_get_json)
    out = partmeta.resolve_part("xyz", "", "https://station")
    assert out["itemId"] == "2"
    assert out["title"] == "Right part"
    assert out["picture"] == "https://x/p.jpg"


def test_resolve_single_candidate_without_exact(monkeypatch):
    payload = {"Data": [{"ItemId": 5, "PartNumber": "NEAR-1", "Title": "Only"}]}
    monkeypatch.setattr(
        partmeta,
        "_get_json",
        lambda url, cookie: payload
        if "GetItemSearchResult" in url
        else {"Data": {"ItemId": 5, "Title": "Only"}},
    )
    out = partmeta.resolve_part("OTHER", "", "https://station")
    assert out["itemId"] == "5"


def test_resolve_ambiguous_without_exact_is_refused(monkeypatch):
    payload = {
        "Data": [
            {"ItemId": 1, "PartNumber": "NEAR-1", "Title": "A"},
            {"ItemId": 2, "PartNumber": "NEAR-2", "Title": "B"},
        ]
    }
    monkeypatch.setattr(partmeta, "_get_json", lambda url, cookie: payload)
    with pytest.raises(partmeta.StationFetchError):
        partmeta.resolve_part("OTHER", "", "https://station")


def test_cookie_header_filters_and_joins(tmp_path):
    cookie_file = tmp_path / "cookies.json"
    cookie_file.write_text(
        json.dumps(
            [
                {"name": "a", "value": "1", "domain": ".swedemom.com"},
                {"name": "b", "value": "2", "domain": "example.com"},
                {"name": "", "value": "x", "domain": ".swedemom.com"},
            ]
        ),
        encoding="utf-8",
    )
    assert partmeta.cookie_header(cookie_file) == "a=1"
    assert partmeta.cookie_header(cookie_file, "raw=1") == "raw=1"
    missing = tmp_path / "missing.json"
    assert partmeta.cookie_header(missing) == ""


def test_text_strips_html_and_clamps():
    assert partmeta._text("<b>Hello</b>   world") == "Hello world"
    assert len(partmeta._text("x" * 500, limit=10)) == 10
