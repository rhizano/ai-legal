"""Tests for the health-check endpoint and app skeleton."""

from __future__ import annotations


def test_health_returns_ok(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["app_name"]
    assert body["version"]
    assert body["database"] in {"connected", "unavailable", "unchecked"}


def test_root_endpoint(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "name" in resp.json()
