"""Hermetic tests: never depend on the real Tailscale of the dev machine."""
import pytest


@pytest.fixture(autouse=True)
def _tailnet_hermetic(monkeypatch):
    from app import channel
    monkeypatch.setattr(channel, "_known_tailnet", frozenset({channel._addr("100.100.1.1")}))
    monkeypatch.setattr(channel, "refresh_known_tailnet", lambda: ["100.100.1.1"])  # lifespan loop must not touch the CLI
    # tests drive admin_app with arbitrary fake peers; tests of the real peer rule use channel._orig_forced_admin_ok
    channel._orig_forced_admin_ok = channel.forced_admin_ok
    monkeypatch.setattr(channel, "forced_admin_ok", lambda scope: True)
    yield
