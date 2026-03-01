"""Tests for core/monitor.py — Health monitoring endpoints."""

import json
import threading
import time
from http.client import HTTPConnection

from config.settings import load_settings
from core.monitor import MonitorServer
from core.state_machine import AhupuaaNode


def test_health_endpoint(monkeypatch):
    """The /health endpoint returns node status."""
    monkeypatch.setenv("GZ_FALKOR_PORT", "19999")
    monkeypatch.setenv("GZ_RNS_CONFIG_DIR", "/tmp/gz_monitor_test_rns")

    settings = load_settings()
    node = AhupuaaNode(settings=settings)
    node.boot()

    server = MonitorServer(node, host="127.0.0.1", port=18080)
    server.start()

    try:
        time.sleep(0.3)  # let server start
        conn = HTTPConnection("127.0.0.1", 18080, timeout=5)

        conn.request("GET", "/health")
        resp = conn.getresponse()
        assert resp.status == 200
        data = json.loads(resp.read())
        assert data["status"] == "ok"
        assert data["node_id"] == settings.node.node_id

        conn.close()
    finally:
        server.stop()
        node.shutdown()


def test_state_endpoint(monkeypatch):
    """The /state endpoint returns full node state."""
    monkeypatch.setenv("GZ_FALKOR_PORT", "19999")
    monkeypatch.setenv("GZ_RNS_CONFIG_DIR", "/tmp/gz_monitor_test_rns2")

    settings = load_settings()
    node = AhupuaaNode(settings=settings)
    node.boot()

    server = MonitorServer(node, host="127.0.0.1", port=18081)
    server.start()

    try:
        time.sleep(0.3)
        conn = HTTPConnection("127.0.0.1", 18081, timeout=5)

        conn.request("GET", "/state")
        resp = conn.getresponse()
        assert resp.status == 200
        data = json.loads(resp.read())
        assert "lagrangian_L" in data
        assert "neighbor_count" in data
        assert data["role"] == "garden"

        conn.close()
    finally:
        server.stop()
        node.shutdown()


def test_kapu_endpoint(monkeypatch):
    """The /kapu endpoint lists all registered Kapu."""
    monkeypatch.setenv("GZ_FALKOR_PORT", "19999")
    monkeypatch.setenv("GZ_RNS_CONFIG_DIR", "/tmp/gz_monitor_test_rns3")

    settings = load_settings()
    node = AhupuaaNode(settings=settings)
    node.boot()

    server = MonitorServer(node, host="127.0.0.1", port=18082)
    server.start()

    try:
        time.sleep(0.3)
        conn = HTTPConnection("127.0.0.1", 18082, timeout=5)

        conn.request("GET", "/kapu")
        resp = conn.getresponse()
        assert resp.status == 200
        data = json.loads(resp.read())
        assert data["count"] == 4  # 4 default Kapu
        assert len(data["kapu"]) == 4

        conn.close()
    finally:
        server.stop()
        node.shutdown()


def test_404_endpoint(monkeypatch):
    """Unknown endpoints return 404 with available endpoint list."""
    monkeypatch.setenv("GZ_FALKOR_PORT", "19999")
    monkeypatch.setenv("GZ_RNS_CONFIG_DIR", "/tmp/gz_monitor_test_rns4")

    settings = load_settings()
    node = AhupuaaNode(settings=settings)
    node.boot()

    server = MonitorServer(node, host="127.0.0.1", port=18083)
    server.start()

    try:
        time.sleep(0.3)
        conn = HTTPConnection("127.0.0.1", 18083, timeout=5)

        conn.request("GET", "/nonexistent")
        resp = conn.getresponse()
        assert resp.status == 404
        data = json.loads(resp.read())
        assert "endpoints" in data

        conn.close()
    finally:
        server.stop()
        node.shutdown()
