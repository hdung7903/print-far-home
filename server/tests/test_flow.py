import io
import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.mkdtemp(prefix="pfh-test-")
os.environ.update(APP_PASSWORD="secret", DATA_DIR=_tmp, WEB_DIST=_tmp + "/nodist",
                  AGENT_DIST=_tmp + "/agentdist", LOCAL_AGENT_TOKEN="localtok")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app.main import app  # noqa: E402


def make_pdf() -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (200, 300), "white").save(b, "PDF")
    return b.getvalue()


def upload(c, agent_id, name="a.pdf", data=None, **extra):
    form = {"agent_id": agent_id, "printer_id": "p1", "copies": "2", **extra}
    return c.post("/api/jobs", data=form, files={"file": (name, data or make_pdf(), "application/pdf")})


def test_flow():
    with TestClient(app) as c:
        assert c.get("/healthz").json() == {"ok": True}
        assert c.get("/api/me").status_code == 401
        assert c.post("/api/login", json={"password": "bad"}).status_code == 401
        assert c.post("/api/login", json={"password": "secret"}).json() == {"ok": True}
        me = c.get("/api/me").json()
        assert ".pdf" in me["extensions"] and ".png" in me["extensions"]

        assert any(a["id"] == "local" for a in c.get("/api/agents").json())
        assert c.delete("/api/agents/local").status_code == 400

        r = c.post("/api/agents", json={"name": "Nhà"}).json()
        token, aid = r["token"], r["agent"]["id"]
        assert token in r["install"]["linux"] and set(r["install"]) == {"linux", "docker", "windows"}
        hdr = {"Authorization": f"Bearer {token}"}

        # bad token
        with c.websocket_connect("/api/agent/ws", headers={"Authorization": "Bearer nope"}) as bad:
            try:
                bad.receive_text()
                assert False
            except Exception as e:
                assert getattr(e, "code", None) == 4401

        # job queued while offline
        assert upload(c, aid, copies="99").status_code == 200
        assert upload(c, aid, copies="100").status_code == 400
        assert upload(c, aid, page_ranges="a-b").status_code == 400
        assert upload(c, aid, name="x.exe").status_code == 400
        queued = c.get("/api/jobs").json()[0]
        assert queued["status"] == "queued"

        with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
            ws.send_json({"type": "hello", "hostname": "h", "os": "linux", "version": "1.0.0"})
            f = ws.receive_json()  # queued job delivered after hello
            assert f["type"] == "job" and f["job_id"] == queued["id"]
            ws.send_json({"type": "printers", "printers": [
                {"id": "p1", "name": "HL", "model": "HL-L2", "uri": "usb://x", "state": "idle", "message": "",
                 "is_brother": True, "connection": "usb", "is_default": True}]})
            ws.send_json({"type": "job_status", "job_id": f["job_id"], "status": "canceled", "message": ""})

            pr = c.get("/api/printers").json()
            assert pr[0]["agent_id"] == aid and pr[0]["online"] is True
            assert c.get("/api/agents").json()[1]["online"] is True

            j = upload(c, aid).json()["job"]
            f = ws.receive_json()
            assert f["job_id"] == j["id"] and f["options"]["copies"] == 2 and f["download_url"]
            assert c.get("/api/agent/jobs/" + j["id"] + "/file").status_code == 401
            d = c.get(f["download_url"], headers=hdr)
            assert d.status_code == 200 and d.content.startswith(b"%PDF")
            ws.send_json({"type": "job_status", "job_id": j["id"], "status": "printing", "message": ""})
            ws.send_json({"type": "job_status", "job_id": j["id"], "status": "completed", "message": "ok"})
            jobs = {x["id"]: x for x in c.get("/api/jobs").json()}
            assert jobs[j["id"]]["status"] == "completed"
            assert c.get(f["download_url"], headers=hdr).status_code == 404  # file deleted

            # cancel flow
            j2 = upload(c, aid).json()["job"]
            assert ws.receive_json()["job_id"] == j2["id"]
            assert c.delete("/api/jobs/" + j2["id"]).json() == {"ok": True}
            assert ws.receive_json() == {"type": "cancel", "job_id": j2["id"]}
            assert {x["id"]: x for x in c.get("/api/jobs").json()}[j2["id"]]["status"] == "canceled"

            # test page
            t = c.post("/api/printers/test", json={"agent_id": aid, "printer_id": "p1"}).json()["job"]
            fr = ws.receive_json()
            assert fr["kind"] == "test" and fr["download_url"] is None and t["kind"] == "test"

        assert c.get("/api/agents").json()[1]["online"] is False
        assert c.get("/api/printers").json()[0]["online"] is False

        # image conversion
        b = io.BytesIO()
        Image.new("RGB", (50, 80), "red").save(b, "PNG")
        assert upload(c, aid, name="i.png", data=b.getvalue()).status_code == 200

        assert c.get("/agent/install.sh").status_code == 404
        assert c.get("/agent/evil.sh").status_code == 404
        assert c.get("/api/nothing").status_code in (401, 404)
        assert "WEB_DIST" in c.get("/").text
        assert c.delete("/api/agents/" + aid).json() == {"ok": True}
