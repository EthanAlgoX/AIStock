# -*- coding: utf-8 -*-
"""Tests for health check endpoints: /health, /api/health and /api/v1/health."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from api.app import create_app


def _make_client():
    temp_dir = tempfile.TemporaryDirectory()
    return temp_dir, TestClient(create_app(static_dir=Path(temp_dir.name)))


class HealthEndpointTestCase(unittest.TestCase):
    """Health endpoints should return 200 with valid payload."""

    @classmethod
    def setUpClass(cls):
        cls._temp_dir, cls.client = _make_client()

    @classmethod
    def tearDownClass(cls):
        cls._temp_dir.cleanup()

    def test_api_health_returns_200(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("timestamp", body)

    def test_desktop_launch_id_only_on_desktop_probe_and_never_reflected(self):
        header = "X-DSA-Desktop-Health"
        marker = "a" * 32
        for mode, configured in (("true", marker), ("false", marker), ("true", "invalid\nvalue"), ("true", "")):
            with self.subTest(mode=mode, configured=configured), patch.dict("os.environ", {
                "DSA_DESKTOP_MODE": mode, "DSA_DESKTOP_HEALTH_ID": configured,
            }):
                client = TestClient(create_app(static_dir=Path(self._temp_dir.name)))
            for path in ("/api/health", "/health", "/api/v1/health"):
                response = client.get(path, headers={header: "b" * 32})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["status"], "ok")
                if path == "/api/health" and mode == "true" and configured == marker:
                    self.assertEqual(response.headers.get(header), marker)
                    self.assertEqual(response.headers.get("cache-control"), "no-store")
                else:
                    self.assertNotIn(header, response.headers)

    def test_root_health_returns_200(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("timestamp", body)

    def test_api_v1_health_returns_200(self):
        resp = self.client.get("/api/v1/health")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["status"], "ok")
        self.assertIn("timestamp", body)

    def test_root_health_is_not_handled_by_spa_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            static_dir = Path(temp_dir)
            (static_dir / "assets").mkdir()
            (static_dir / "index.html").write_text("<!doctype html><div id=\"root\"></div>", encoding="utf-8")

            client = TestClient(create_app(static_dir=static_dir))
            resp = client.get("/health")

        self.assertEqual(resp.status_code, 200)
        self.assertIn("application/json", resp.headers["content-type"])
        self.assertEqual(resp.json()["status"], "ok")


class HealthEndpointAuthEnabledTestCase(unittest.TestCase):
    """Health endpoints must remain accessible when admin auth is enabled."""

    @classmethod
    def setUpClass(cls):
        cls._patcher = patch("api.middlewares.auth.is_auth_enabled", return_value=True)
        cls._patcher.start()
        cls._temp_dir, cls.client = _make_client()

    @classmethod
    def tearDownClass(cls):
        cls._temp_dir.cleanup()
        cls._patcher.stop()

    def test_api_health_returns_200_when_auth_enabled(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "ok")

    def test_root_health_returns_200_when_auth_enabled(self):
        resp = self.client.get("/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "ok")

    def test_api_v1_health_returns_200_when_auth_enabled(self):
        resp = self.client.get("/api/v1/health")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["status"], "ok")


if __name__ == "__main__":
    unittest.main()
