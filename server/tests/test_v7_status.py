"""CONTRACT-v7 "Printer status": strict validation, storage, notification dedupe, API shape."""
import json
import time

import pytest

from .test_flow import TestClient, admin_app  # noqa: F401  (sets env first)
from .test_v3 import SHARE_PW  # noqa: F401
from .test_v5 import AG, admin, clean, person_client  # noqa: F401  (autouse `clean` fixture)


def st(**kw):
    return {"state": "idle", "reasons": [], "markers": [], "accepting": True, **kw}


def test_clean_is_strict():
    from app import printerstatus as ps
    assert ps.clean("x") is None and ps.clean({"state": "weird"}) is None
    c = ps.clean({"state": "stopped", "reasons": ["media-empty", "media-empty", "evil", 5] + ["offline"] * 50,
                  "accepting": "yes",
                  "markers": [{"name": "Tóner\n" + "x" * 500, "level": 250, "kind": "bad", "color": "url(javascript:1)"},
                              {"name": "ok", "level": 42.6, "kind": "drum", "color": "#00ff00"},
                              {"name": "nan", "level": float("nan"), "kind": "toner"}, "junk", {"level": True}] + [{}] * 40})
    assert c["reasons"] == ["media-empty", "offline"] and c["accepting"] is True
    assert len(c["markers"]) == ps.MAX_MARKERS - 1  # 16 inspected, one non-object skipped
    m = c["markers"]
    assert len(m[0]["name"]) == 60 and "\n" not in m[0]["name"] and m[0]["level"] is None
    assert m[0]["kind"] == "other" and m[0]["color"] == ""
    assert m[1] == {"name": "ok", "level": 43, "kind": "drum", "color": "#00ff00"}
    assert m[2]["level"] is None


def test_store_view_and_notify_dedupe(clean):
    from app import db, hub, printerstatus as ps
    sent = clean
    db.set_setting("telegram_bot_token", "123456:ABCDEFGHIJKLMNOP")
    db.set_setting("telegram_chat_id", "42")
    assert not ps.on_status(AG, "Nhà v5", {"printer": "ghost", "status": st()})  # unknown printer
    assert not ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": {"state": "x"}})
    assert ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st()}) and sent == []
    # transition into media-empty notifies once, even when repeated or re-reported
    assert ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(state="stopped", reasons=["media-empty"])})
    assert len(sent) == 1 and "HL" in sent[0][2] and "Hết giấy" in sent[0][2]
    ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(state="stopped", reasons=["media-empty"])})
    assert len(sent) == 1
    # a different new reason notifies; toner-low text
    ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(state="stopped", reasons=["media-empty", "toner-low"])})
    assert len(sent) == 2 and "Sắp hết mực" in sent[1][2]
    # recovered, then the same problem again within 15 min is merged by notify's dedupe
    ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st()})
    ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(state="stopped", reasons=["media-empty"])})
    assert len(sent) == 2
    row = db.agent_by_id(AG)
    assert json.loads(row["printer_status_json"])["p1"]["reasons"] == ["media-empty"]
    # status is hidden while the agent is offline
    assert ps.view(row, "p1", "admin", False) is None
    v = ps.view(row, "p1", "admin", True)
    assert v["blocking"] and v["warning"] == "Hết giấy" and "markers" in v
    u = ps.view(row, "p1", "user", True)
    assert set(u) == {"state", "warning", "blocking", "problem", "checked_at"}
    assert ps.view(row, "p1", "user", True, now=time.time() + 3600) is None  # stale


def test_summary_priority():
    from app import printerstatus as ps
    assert ps.summary(st(reasons=["toner-low", "media-jam"])) == ("Kẹt giấy", True)
    assert ps.summary(st(reasons=["toner-low"])) == ("Sắp hết mực", False)
    assert ps.summary(st(reasons=["cover-open"])) == ("Nắp đang mở", True)
    assert ps.summary(st(state="stopped")) == ("Máy in đã dừng", True)
    assert ps.summary(st()) == ("", False)


def test_api_shape_and_websocket(clean):
    from app import db, hub
    tok = "v7-token"
    db.x("UPDATE agents SET token_sha256=? WHERE id=?", (db.sha(tok), AG))
    with admin() as a:
        c, _ = person_client(a, "Lan")
        with a.websocket_connect("/api/agent/ws", headers={"Authorization": f"Bearer {tok}"}) as ws:
            ws.send_json({"type": "hello", "hostname": "h", "os": "linux", "version": "1.0.0"})
            ws.send_json({"type": "printer_status", "printer": "p1", "status": st(
                state="stopped", reasons=["door-open", "toner-low"],
                markers=[{"name": "Black Toner", "level": 15, "kind": "toner", "color": "#000000"}])})
            ws.send_json({"type": "printer_status", "printer": "p1", "status": "garbage"})  # ignored, connection survives
            ws.send_json({"type": "printers", "printers": [{"id": "p1", "name": "HL", "state": "idle", "uri": "usb://secret"}]})
            ws.send_json({"type": "printer_status", "printer": "p1", "status": st(
                state="stopped", reasons=["door-open", "toner-low"],
                markers=[{"name": "Black Toner", "level": 15, "kind": "toner", "color": "#000000"}])})
            for _ in range(50):
                r = db.agent_by_id(AG)
                if json.loads(r["printer_status_json"]).get("p1", {}).get("markers"):
                    break
                time.sleep(0.05)
            ap = [p for ag in a.get("/api/agents").json() for p in ag["printers"] if ag["id"] == AG][0]
            assert ap["status"]["markers"][0]["level"] == 15 and ap["status"]["reasons"] == ["door-open", "toner-low"]
            assert ap["status"]["warning"] == "Nắp đang mở" and ap["status"]["blocking"] is True
            up = [p for p in c.get("/api/printers").json() if p["agent_id"] == AG][0]
            assert up["uri"] == "" and set(up["status"]) == {"state", "warning", "blocking", "problem", "checked_at"}
            assert "markers" not in json.dumps(up)


def test_status_throttle(clean, monkeypatch):
    from app import printerstatus as ps
    monkeypatch.setattr(ps, "MIN_INTERVAL", 5.0)
    t0 = time.time()
    assert ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st()}, now=t0)
    assert not ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(state="printing")}, now=t0 + 2)
    assert ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(state="printing")}, now=t0 + 6)


def test_new_reasons_win_supplies(clean):
    """output-full / attention are accepted (an old hub would drop them), warn and notify; users get `problem`."""
    from app import db, printerstatus as ps
    sent = clean
    db.set_setting("telegram_bot_token", "123456:ABCDEFGHIJKLMNOP")
    db.set_setting("telegram_chat_id", "42")
    c = ps.clean(st(state="stopped", reasons=["output-full", "attention", "bogus"]))
    assert c["reasons"] == ["output-full", "attention"]
    assert ps.summary(c) == ("Máy in cần được kiểm tra", False)
    assert ps.summary(st(reasons=["output-full"])) == ("Khay ra giấy đã đầy", False)
    assert ps.problem(st(reasons=["toner-low", "media-empty"])) == "media-empty" and ps.problem(st()) == ""
    assert ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(state="stopped", reasons=["attention"])})
    assert len(sent) == 1 and "cần được kiểm tra" in sent[0][2]
    ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(state="stopped", reasons=["attention"])})
    assert len(sent) == 1   # same reason again: no new alert


def test_warning_reason_is_non_blocking_and_silent(clean):
    from app import db, printerstatus as ps
    sent = clean
    db.set_setting("telegram_bot_token", "123456:ABCDEFGHIJKLMNOP")
    db.set_setting("telegram_chat_id", "42")
    assert ps.clean(st(reasons=["warning"]))["reasons"] == ["warning"]
    assert ps.summary(st(reasons=["warning"])) == ("Máy in có cảnh báo", False)
    assert ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(reasons=["warning"])})
    assert sent == []


def test_toner_low_flapping_alerts_once_per_12h(clean, monkeypatch):
    from app import db, notify, printerstatus as ps
    sent = clean
    db.set_setting("telegram_bot_token", "123456:ABCDEFGHIJKLMNOP")
    db.set_setting("telegram_chat_id", "42")
    clock = [1000.0]
    monkeypatch.setattr(notify.time, "monotonic", lambda: clock[0])
    t = [time.time()]

    def push(reasons):
        t[0] += 10
        assert ps.on_status(AG, "Nhà v5", {"printer": "p1", "status": st(reasons=reasons)}, now=t[0])
    push(["toner-low"])
    assert len(sent) == 1
    for _ in range(3):                      # flaps around the threshold across jobs, 20 min apart
        clock[0] += 20 * 60
        push([])
        push(["toner-low"])
    assert len(sent) == 1
    clock[0] += 12 * 3600 + 1               # 12 h later it may alert again
    db.x("UPDATE alert_dedupe SET sent_at = sent_at - ?", (12 * 3600 + 1,))  # the persisted rows age with the fake clock
    push([])
    push(["toner-low"])
    assert len(sent) == 2
    # a blocking reason still uses the short 15 min window
    push(["media-empty"])
    assert len(sent) == 3
    clock[0] += 16 * 60
    db.x("UPDATE alert_dedupe SET sent_at = sent_at - ?", (16 * 60,))
    push([])
    push(["media-empty"])
    assert len(sent) == 4
