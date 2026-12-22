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


@pytest.fixture(autouse=True)
def _telegram_no_network(monkeypatch):
    """The Telegram poller/bot must never reach the real API from tests; test_v6 installs its own mock."""
    import httpx
    from app import telegram_bot

    monkeypatch.setattr(telegram_bot, "make_client", lambda timeout=15.0: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(503, json={"ok": False})), timeout=timeout))
    telegram_bot._me.clear()
    telegram_bot._codes.clear()
    yield
