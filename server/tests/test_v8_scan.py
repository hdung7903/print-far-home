"""CONTRACT-v8 "Scanning": scanner validation, scan lifecycle, agent upload rules, owner scoping, policy, purge."""
import io
import json
import time

import pytest

from .test_flow import TestClient, admin_app, make_pdf  # noqa: F401  (sets env first)
from .test_v3 import SHARE_PW, lan  # noqa: F401
from .test_v5 import AG, admin, clean, person_client  # noqa: F401  (autouse `clean` fixture)

TOK = "v8-token"
SC = {"id": "brother4:bus1;dev1", "name": "Brother DCP-L2550DW", "sources": ["Flatbed", "ADF"],
      "resolutions": [150, 300, 600], "modes": ["Color", "Gray", "Lineart"]}


def jpeg(n=64) -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (n, n), "white").save(b, "JPEG")
    return b.getvalue()


@pytest.fixture(autouse=True)
def scan_clean(clean):
    from app import config, db, devicetokens
    devicetokens.reset_rate()
    db.x("DELETE FROM scans")
    from app import policy
    policy.put(policy.Policy(allow_scan=True))  # default is off; most tests here need people to be allowed
    db.x("UPDATE agents SET token_sha256=?, scanners_json=? WHERE id=?", (db.sha(TOK), json.dumps([SC]), AG))
    yield
    policy.put(policy.Policy())
    db.x("DELETE FROM scans")
    for f in config.SCANS_DIR.glob("*"):
        f.unlink()


HDR = {"Authorization": f"Bearer {TOK}"}


def connect(c_any):
    return c_any.websocket_connect("/api/agent/ws", headers=HDR)


def hello(ws, scanners=None):
    ws.send_json({"type": "hello", "hostname": "h", "os": "linux", "version": "1.0.0"})
    if scanners is not None:
        ws.send_json({"type": "printers", "printers": [], "scanners": scanners})


def start(c, **opts):
    return c.post("/api/scans", json={"agent_id": AG, "scanner": SC["id"], "options": opts})


def test_clean_scanners_is_strict():
    from app import scans
    out = scans.clean_scanners([
        {"id": "a" * 300, "name": "X\n" + "y" * 500, "sources": ["ADF", "Evil", "ADF", 7], "resolutions": [300, 99, "150", True, 600],
         "modes": ["Gray", "Rainbow"]},
        {"id": "b", "resolutions": [], "modes": ["Color"]},        # no resolutions -> dropped
        {"id": "", "resolutions": [300], "modes": ["Color"]}, "junk", {"resolutions": [300]},
        {"id": "dup", "resolutions": [300], "modes": ["Color"]}, {"id": "dup", "resolutions": [300], "modes": ["Color"]}])
    assert len(out) == 2
    a = out[0]
    assert len(a["id"]) == 200 and "\n" not in a["name"] and len(a["name"]) <= 100
    assert a["sources"] == ["ADF"] and a["resolutions"] == [150, 300, 600] and a["modes"] == ["Gray"]
    assert out[1]["sources"] == ["Flatbed"]  # default when none valid
    assert scans.clean_scanners("x") == [] and len(scans.clean_scanners([{"id": str(i), "resolutions": [300], "modes": ["Color"]}
                                                                         for i in range(50)])) == scans.MAX_SCANNERS


def test_normalize_options():
    from fastapi import HTTPException
    from app import scans
    o = scans.normalize_options(None, SC)
    assert o == {"resolution": 300, "mode": "Color", "source": "Flatbed", "format": "pdf"}
    assert scans.normalize_options({"resolution": "600", "mode": "Gray", "source": "ADF", "format": "jpeg", "junk": 1}, SC)["resolution"] == 600
    for bad in ({"resolution": 1200}, {"resolution": True}, {"mode": "Rainbow"}, {"source": "Tray"}, {"format": "tiff"}):
        with pytest.raises(HTTPException) as e:
            scans.normalize_options(bad, SC)
        assert e.value.status_code == 400


def test_ws_scanners_and_full_flow(clean):
    with admin() as a:
        db_scanners = lambda: json.loads(__import__("app.db", fromlist=["db"]).agent_by_id(AG)["scanners_json"])  # noqa: E731
        with connect(a) as ws:
            hello(ws, [SC, {"id": "bad"}, "junk"])
            ws.send_json({"type": "ping"})
            for _ in range(50):
                if len(db_scanners()) == 1:
                    break
                time.sleep(0.05)
            assert db_scanners()[0]["id"] == SC["id"]
            listing = a.get("/api/scanners").json()
            assert listing["allowed"] and listing["scanners"][0]["online"] and listing["scanners"][0]["agent_id"] == AG

            r = start(a, resolution=300, format="jpeg")
            assert r.status_code == 200, r.text
            scan = r.json()["scan"]
            sid = scan["id"]
            assert scan["state"] == "pending" and not scan["ready"]
            frame = ws.receive_json()
            assert frame == {"type": "scan", "scan_id": sid, "scanner": SC["id"],
                             "options": {"resolution": 300, "mode": "Color", "source": "Flatbed", "format": "jpeg"}}
            # busy: one scan at a time per scanner
            r2 = start(a)
            assert r2.status_code == 409 and "bận" in r2.json()["detail"]
            ws.send_json({"type": "scan_status", "scan_id": sid, "state": "scanning"})
            for _ in range(50):
                if a.get(f"/api/scans/{sid}").json()["scan"]["state"] == "scanning":
                    break
                time.sleep(0.05)
            assert a.get(f"/api/scans/{sid}").json()["scan"]["state"] == "scanning"
            assert a.get(f"/api/scans/{sid}/file").status_code == 404  # not ready

            # agent upload rules
            up = f"/api/agent/scans/{sid}"
            assert a.post(up, content=jpeg()).status_code == 401                                   # no token
            assert a.post(up, content=jpeg(), headers={**HDR, "Content-Type": "application/pdf"}).status_code == 415
            assert a.post(up, content=b"not a jpeg", headers={**HDR, "Content-Type": "image/jpeg"}).status_code == 400
            assert a.post(up, content=b"", headers={**HDR, "Content-Type": "image/jpeg"}).status_code == 400
            assert a.post("/api/agent/scans/nope", content=jpeg(), headers={**HDR, "Content-Type": "image/jpeg"}).status_code == 404
            data = jpeg()
            assert a.post(up, content=data, headers={**HDR, "Content-Type": "image/jpeg"}).status_code == 200
            assert a.post(up, content=data, headers={**HDR, "Content-Type": "image/jpeg"}).status_code == 404  # no longer outstanding
            ws.send_json({"type": "scan_status", "scan_id": sid, "state": "done"})
            got = a.get(f"/api/scans/{sid}").json()["scan"]
            assert got["state"] == "done" and got["ready"] and got["size"] == len(data)

            f = a.get(f"/api/scans/{sid}/file")
            assert f.status_code == 200 and f.content == data and f.headers["content-type"] == "image/jpeg"
            assert f.headers["content-disposition"].startswith("attachment") and f.headers["cache-control"] == "no-store"
            assert a.get(f"/api/scans/{sid}/preview").headers["content-type"] == "image/jpeg"
            assert [s["id"] for s in a.get("/api/scans").json()] == [sid]

            # print a copy: becomes a normal upload
            pr = a.post(f"/api/scans/{sid}/print")
            assert pr.status_code == 200 and pr.json()["upload"]["pages"] == 1
            assert a.delete(f"/api/scans/{sid}").json() == {"ok": True}
            assert a.get(f"/api/scans/{sid}").status_code == 404 and a.get("/api/scans").json() == []

            # the scanner is free again; failure reported by the agent frees it too
            r3 = start(a)
            assert r3.status_code == 200
            sid3 = r3.json()["scan"]["id"]
            ws.send_json({"type": "scan_status", "scan_id": sid3, "state": "failed", "error": "Hết giấy trong khay ADF\n" + "x" * 500})
            for _ in range(50):
                s3 = a.get(f"/api/scans/{sid3}").json()["scan"]
                if s3["state"] == "failed":
                    break
                time.sleep(0.05)
            assert s3["state"] == "failed" and s3["error"].startswith("Hết giấy") and len(s3["error"]) <= 200
            assert start(a).status_code == 200


def test_pdf_result_preview_and_print(clean):
    with admin() as a, connect(a) as ws:
        hello(ws, [SC])
        ws.send_json({"type": "ping"})
        time.sleep(0.2)
        sid = start(a, format="pdf").json()["scan"]["id"]
        ws.receive_json()
        pdf = make_pdf()
        assert a.post(f"/api/agent/scans/{sid}", content=pdf, headers={**HDR, "Content-Type": "application/pdf; charset=x"}).status_code == 200
        assert a.get(f"/api/scans/{sid}/file").headers["content-disposition"].endswith('.pdf"')
        assert a.get(f"/api/scans/{sid}/preview").headers["content-type"] == "image/png"
        assert a.post(f"/api/scans/{sid}/print").json()["upload"]["source_type"] == "pdf"


def test_owner_scoping_agent_assignment_and_policy(clean):
    from app import db
    with admin() as a:
        c, _ = person_client(a, "Lan")
        c2, _ = person_client(a, "Mai")
        with connect(a) as ws:
            hello(ws, [SC])
            ws.send_json({"type": "ping"})
            time.sleep(0.2)
            sid = start(c).json()["scan"]["id"]
            ws.receive_json()
            # another agent (even valid) may not upload for a scan assigned to a different agent
            db.x("INSERT OR REPLACE INTO agents(id,name,token_sha256,created_at) VALUES('other','x',?,?)", (db.sha("other-tok"), time.time()))
            assert a.post(f"/api/agent/scans/{sid}", content=jpeg(), headers={"Authorization": "Bearer other-tok", "Content-Type": "image/jpeg"}).status_code == 404
            ws.send_json({"type": "scan_status", "scan_id": sid, "state": "done"})  # done without upload -> failed
            for _ in range(50):
                if c.get(f"/api/scans/{sid}").json()["scan"]["state"] == "failed":
                    break
                time.sleep(0.05)
            assert c.get(f"/api/scans/{sid}").json()["scan"]["state"] == "failed"
            # an unrelated agent id in scan_status cannot touch it either (row is bound to agent_id)
            assert c2.get(f"/api/scans/{sid}").status_code == 404
            assert c2.get(f"/api/scans/{sid}/file").status_code == 404
            assert c2.delete(f"/api/scans/{sid}").status_code == 404
            assert c2.post(f"/api/scans/{sid}/print").status_code == 404
            assert a.get(f"/api/scans/{sid}").status_code == 404  # admin sees only their own scans
            assert c2.get("/api/scans").json() == []

            # unknown scanner / agent / bad options
            assert c.post("/api/scans", json={"agent_id": AG, "scanner": "zzz"}).status_code == 404
            assert c.post("/api/scans", json={"agent_id": "zzz", "scanner": SC["id"]}).status_code == 404
            assert start(c, resolution=1200).status_code == 400

            # policy: people can be turned off, guests default off and can be enabled
            a.put("/api/settings/policy", json={"allow_scan": False})
            assert c.get("/api/scanners").json() == {"allowed": False, "scanners": []}
            assert start(c).status_code == 403
            assert start(a).status_code == 200  # admin never limited
            a.put("/api/settings/policy", json={"allow_scan": True})
            assert a.put("/api/settings/share-password", json={"password": SHARE_PW}).status_code == 200
            g = lan()
            assert g.post("/api/login", json={"password": SHARE_PW}).status_code == 200
            assert g.get("/api/scanners").json()["allowed"] is False and start(g).status_code == 403
            a.put("/api/settings/policy", json={"guest_allow_scan": True})
            assert g.get("/api/scanners").json()["allowed"] is True


def test_offline_agent_and_rate_limit(clean):
    from app import devicetokens
    with admin() as a:
        assert start(a).status_code == 409  # agent offline
        devicetokens.reset_rate()
        with connect(a) as ws:
            hello(ws, [SC])
            ws.send_json({"type": "ping"})
            time.sleep(0.2)
            codes = []
            for _ in range(8):
                r = start(a)
                codes.append(r.status_code)
                if r.status_code == 200:  # free the scanner for the next try
                    a.delete(f"/api/scans/{r.json()['scan']['id']}")
            assert codes[:6] == [200] * 6 and codes[6] == 429


def test_size_cap_and_guard(clean, monkeypatch):
    from app import scans
    with admin() as a, connect(a) as ws:
        hello(ws, [SC])
        ws.send_json({"type": "ping"})
        time.sleep(0.2)
        sid = start(a, format="jpeg").json()["scan"]["id"]
        ws.receive_json()
        monkeypatch.setattr(scans, "MAX_BYTES", 1000)
        big = jpeg(200)
        assert len(big) > 1000
        r = a.post(f"/api/agent/scans/{sid}", content=big, headers={**HDR, "Content-Type": "image/jpeg"})
        assert r.status_code == 413
        monkeypatch.setattr(scans, "MAX_BYTES", 50 * 1024 * 1024)
        assert not list(__import__("app.config", fromlist=["config"]).SCANS_DIR.glob("*.part"))
        assert a.post(f"/api/agent/scans/{sid}", content=big, headers={**HDR, "Content-Type": "image/jpeg"}).status_code == 200


def test_timeout_and_purge(clean):
    from app import config, db, scans
    now = time.time()
    config.SCANS_DIR.mkdir(parents=True, exist_ok=True)
    old = config.SCANS_DIR / "old1.jpg"
    old.write_bytes(b"x")
    ins = "INSERT INTO scans(id,owner,agent_id,scanner,options_json,state,file_path,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)"
    db.x(ins, ("stuck", "admin", AG, SC["id"], "{}", "scanning", "", now - 200, now - 200))
    db.x(ins, ("fresh", "admin", AG, SC["id"], "{}", "scanning", "", now - 10, now - 10))
    db.x(ins, ("old1", "admin", AG, SC["id"], "{}", "done", str(old), now - config.SCAN_TTL - 5, now))
    scans.purge()
    assert db.q1("SELECT state, error FROM scans WHERE id='stuck'")["state"] == "failed"
    assert db.q1("SELECT state FROM scans WHERE id='fresh'")["state"] == "scanning"
    assert db.q1("SELECT 1 FROM scans WHERE id='old1'") is None and not old.exists()
    # the API also reports the timeout without waiting for the purge loop
    db.x("UPDATE scans SET created_at=? WHERE id='fresh'", (now - 181,))
    with admin() as a:
        assert a.get("/api/scans/fresh").json()["scan"]["state"] == "failed"
    # purge_old (the real loop) calls it
    from app import main
    stale = config.SCANS_DIR / "orphan.jpg"
    stale.write_bytes(b"x")
    import os
    os.utime(stale, (now - config.SCAN_TTL - 100, now - config.SCAN_TTL - 100))
    main.purge_old()
    assert not stale.exists()


def test_scan_wire_messages_ignored_when_malformed(clean):
    from app import scans
    assert not scans.on_status(AG, {"scan_id": 5, "state": "done"})
    assert not scans.on_status(AG, {"scan_id": "x", "state": "weird"})
    assert not scans.on_status("other", {"scan_id": "nope", "state": "scanning"})


def test_scan_policy_defaults_off(clean):
    from app import db, policy
    db.x("DELETE FROM settings WHERE key=?", (policy.KEY,))
    pol = policy.get()
    assert pol["allow_scan"] is False and pol["guest_allow_scan"] is False
    with admin() as a:
        c, _ = person_client(a, "Hoa")
        assert c.get("/api/scanners").json() == {"allowed": False, "scanners": []}
        assert start(c).status_code == 403
        a.put("/api/settings/policy", json={"allow_scan": True})
        assert c.get("/api/scanners").json()["allowed"] is True
