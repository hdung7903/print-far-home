import json

import pytest

from pfh_agent.backends.windows import build_sumatra_settings, connection_of_port, state_of
from pfh_agent.config import ConfigError, load_config


def test_sumatra_settings():
    s = build_sumatra_settings({"copies": 2, "duplex": "two-sided-long-edge", "color": "monochrome",
                                "page_ranges": "1-3,5", "fit_to_page": True, "media": "A4",
                                "orientation": "auto"})
    assert s == "2x,duplexlong,monochrome,1-3,5,paper=A4,fit"
    assert build_sumatra_settings({"duplex": "two-sided-short-edge", "fit_to_page": False}) \
        == "duplexshort,paper=A4,noscale"
    assert build_sumatra_settings({}).startswith("simplex")


def test_win_helpers():
    assert connection_of_port("USB001") == "usb"
    assert connection_of_port("IP_192.168.1.5") == "network"
    assert connection_of_port("WSD-abc") == "network"
    assert state_of(0x80)[0] == "stopped" and state_of(0)[0] == "idle"


def test_config_precedence(tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"server": "http://127.0.0.1:1", "token": "ft", "only_brother": False,
                             "sumatra": "S.exe"}))
    env = {"PFH_SERVER": "http://127.0.0.1:2/", "PFH_AUTO_SETUP": "false"}
    cfg = load_config(["--config", str(f), "--token", "cli"], environ=env)
    assert cfg.server == "http://127.0.0.1:2"        # env beats file, trailing slash stripped
    assert cfg.token == "cli"                # cli beats file
    assert cfg.only_brother is False         # file value
    assert cfg.auto_setup is False           # env
    assert cfg.sumatra == "S.exe"
    cfg2 = load_config(["--server", "https://cli", "--only-brother", "true"], environ=env,
                       config_paths=[str(f)])
    assert cfg2.server == "https://cli" and cfg2.only_brother is True


def test_config_missing(tmp_path):
    with pytest.raises(ConfigError):
        load_config([], environ={}, config_paths=[str(tmp_path / "none.json")])
    with pytest.raises(ConfigError):
        load_config(["--server", "x", "--token", "t"], environ={}, config_paths=[])
    cfg = load_config([], environ={"PFH_SERVER": "http://127.0.0.1:3", "PFH_TOKEN": "t"}, config_paths=[])
    assert cfg.only_brother and cfg.auto_setup
