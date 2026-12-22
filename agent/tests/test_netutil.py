import pytest

from pfh_agent.config import ConfigError, load_config
from pfh_agent.netutil import http_allowed


@pytest.mark.parametrize("url", [
    "https://print.example.com", "https://192.168.1.5",
    "http://127.0.0.1:8000", "http://127.9.9.9", "http://localhost:8000", "http://[::1]:8000",
    "http://100.64.0.1", "http://100.127.255.254:8000", "http://100.100.1.2",
    "http://[fd7a:115c:a1e0::1]:8000", "http://[fd7a:115c:a1e0:ab12::5]",
    "http://hub.tail1234.ts.net", "http://hub.tail1234.ts.net:8000", "http://HUB.Tail.TS.NET.",
])
def test_allowed(url):
    assert http_allowed(url, {})


@pytest.mark.parametrize("url", [
    "http://print.example.com", "http://192.168.1.5", "http://10.0.0.1",
    "http://100.63.255.255", "http://100.128.0.1", "http://[fd7b:115c:a1e0::1]", "http://[2001:db8::1]",
    "http://evil-ts.net", "http://ts.net.evil.com", "http://localhost.evil.com",
    "http://127.0.0.1.evil.com", "ftp://127.0.0.1", "", "http://",
])
def test_refused(url):
    assert not http_allowed(url, {})


def test_override():
    assert http_allowed("http://192.168.1.5", {"PFH_ALLOW_HTTP": "1"})
    assert not http_allowed("http://192.168.1.5", {"PFH_ALLOW_HTTP": "0"})
    assert http_allowed("http://192.168.1.5", {}, True)


def test_config_enforces(tmp_path):
    base = ["--token", "t", "--server"]
    with pytest.raises(ConfigError):
        load_config(base + ["http://192.168.1.5:8000"], environ={}, config_paths=[])
    assert load_config(base + ["http://192.168.1.5:8000"], environ={"PFH_ALLOW_HTTP": "1"},
                       config_paths=[]).server.startswith("http://")
    assert load_config(base + ["http://100.80.1.1"], environ={}, config_paths=[])
