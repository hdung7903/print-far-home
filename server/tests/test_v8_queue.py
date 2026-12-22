"""CONTRACT-v8 "Queue management": pause, order, cancel all, retry, move, history, CSV, monthly stats."""
import asyncio
import csv
import io
import json
import time

import pytest

from .test_flow import TestClient, make_pdf  # noqa: F401  (sets env first)
from .test_v3 import ADMIN_PW, SHARE_PW, lan, tail  # noqa: F401
from .test_v5 import AG, admin, clean, job, person_client  # noqa: F401  (autouse `clean`)
from .test_v6 import FakeWS

AG2 = "v8ag2"


@pytest.fixture(autouse=True)
def v8(clean):
    from app import db, hub
    db.x("DELETE FROM printer_pause")
    db.x("DELETE FROM agents WHERE id=?", (AG2,))
    db.x("INSERT INTO agents(id,name,token_sha256,created_at,printers_json) VALUES(?,?,?,?,?)",
         (AG2, "Nhà 2", "y" * 64, time.time(), json.dumps([
             {"id": "q1", "name": "Canon", "state": "idle", "message": "",
              "capabilities": {"duplex": False, "color": False, "media": ["A4"], "trays": [], "quality": []}}])))
    yield
    db.x("DELETE FROM printer_pause")
    db.x("DELETE FROM agents WHERE id=?", (AG2,))
    hub.conns.pop(AG2, None)


def mk(jid, status="queued", printer="p1", agent=AG, created=None, owner="admin", person="Quản trị", color="monochrome",
       pages=1, filename="a.pdf", path=None, kind="file", pos=0, message=""):
    from app import db
    now = created or time.time()
    db.x("INSERT INTO jobs(id,kind,filename,size,agent_id,agent_name,printer_id,options_json,status,message,created_at,updated_at,"
         "file_path,pages,owner,person_name,pages_estimate,queue_pos) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (jid, kind, filename, 1, agent, "Nhà", printer, json.dumps({"color": color, "copies": 1, "duplex": "one-sided",
                                                                      "media": "A4"}), status, message, now, now, path,
          pages, owner, person, pages, pos))


def order(printer="p1", agent=AG):
    from app import jobqueue
    return jobqueue.queued_ids(agent, printer)


def sent_ids(ws):
    return [m["job_id"] for m in ws.sent if m.get("type") == "job"]


def audits(action):
    from app import db
    return [dict(r) for r in db.q("SELECT * FROM audit WHERE action=?", (action,))]


P = {"agent_id": AG, "printer_id": "p1"}


def test_dispatch_skips_paused_and_resume_sends_in_order():
    from app import db, hub
    ws = FakeWS()
    hub.conns[AG] = ws
    with admin() as a:
        assert a.post("/api/queue/pause", json=P).status_code == 200
        t = time.time()
        mk("j1", created=t - 3), mk("j2", created=t - 2), mk("j3", created=t - 1)
        asyncio.run(hub.dispatch("j1"))
        asyncio.run(hub.deliver_pending(AG))
        assert ws.sent == [] and {r["status"] for r in db.q("SELECT status FROM jobs")} == {"queued"}
        # other printers are unaffected
        mk("jo", printer="other", created=t)
        asyncio.run(hub.dispatch("jo"))
        assert sent_ids(ws) == ["jo"]
        assert a.post(f"/api/queue/jobs/j3/reorder", json={"direction": "top"}).status_code == 200
        assert a.post("/api/queue/resume", json=P).status_code == 200
        assert sent_ids(ws) == ["jo", "j3", "j1", "j2"]
        assert db.q1("SELECT status FROM jobs WHERE id='j3'")["status"] == "sent"
        assert [x["target"] for x in audits("queue_pause")] == [f"{AG}:p1"] and len(audits("queue_resume")) == 1


def test_new_job_on_paused_printer_stays_queued_and_user_sees_paused_and_position():
    from app import db, hub
    ws = FakeWS()
    hub.conns[AG] = ws
    with admin() as a:
        c, _ = person_client(a, "Lan")
        assert a.post("/api/queue/pause", json=P).status_code == 200
        assert any(p["paused"] for p in c.get("/api/printers").json() if p["id"] == "p1")
        assert not any(p["paused"] for p in a.get("/api/printers").json() if p["agent_id"] == AG2)
        r = job(c)
        assert r.status_code == 200 and r.json()["job"]["status"] == "queued" and ws.sent == []
        j = r.json()["job"]
        assert j["queue_position"] == 1 and j["printer_paused"] is True
        # resume and reconnect: dispatched
        a.post("/api/queue/resume", json=P)
        assert sent_ids(ws) == [j["id"]]


def test_positions_owner_sees_only_own():
    from app import hub
    with admin() as a:
        c, _ = person_client(a, "Lan")
        c2, _ = person_client(a, "Minh")
        a.post("/api/queue/pause", json=P)
        j1 = job(c).json()["job"]["id"]
        j2 = job(c2).json()["job"]["id"]
        j3 = job(c).json()["job"]["id"]
        mine = {x["id"]: x for x in c.get("/api/jobs").json()}
        assert set(mine) == {j1, j3}
        assert mine[j1]["queue_position"] == 1 and mine[j3]["queue_position"] == 3  # counts others, reveals nothing about them
        assert "queue_position" not in c2.get("/api/jobs").json()[0] or c2.get("/api/jobs").json()[0]["queue_position"] == 2
        assert {x["id"] for x in c2.get("/api/jobs").json()} == {j2}
        adm = {x["id"]: x for x in a.get("/api/jobs").json()}
        assert [adm[j]["queue_position"] for j in (j1, j2, j3)] == [1, 2, 3]
        # a job at the agent counts as ahead
        from app import db
        mk("act", status="printing", created=time.time() - 100)
        assert {x["id"]: x for x in c.get("/api/jobs").json()}[j1]["queue_position"] == 2
        # a user cannot read the queue
        assert c.get("/api/queue").status_code == 404


def test_reorder_edges():
    from app import db
    with admin() as a:
        t = time.time()
        for i in range(4):
            mk(f"j{i}", created=t + i)
        assert order() == ["j0", "j1", "j2", "j3"]
        r = a.post("/api/queue/jobs/j0/reorder", json={"direction": "up"})  # already first: clamped, no error
        assert r.status_code == 200 and order() == ["j0", "j1", "j2", "j3"]
        a.post("/api/queue/jobs/j3/reorder", json={"direction": "down"})
        assert order() == ["j0", "j1", "j2", "j3"]
        a.post("/api/queue/jobs/j3/reorder", json={"direction": "up"})
        assert order() == ["j0", "j1", "j3", "j2"]
        assert a.post("/api/queue/jobs/j1/reorder", json={"to": 99}).json()["position"] == 4  # clamped
        assert order() == ["j0", "j3", "j2", "j1"]
        a.post("/api/queue/jobs/j1/reorder", json={"to": 1})
        assert order() == ["j1", "j0", "j3", "j2"]
        a.post("/api/queue/jobs/j2/reorder", json={"direction": "top"})
        assert order()[0] == "j2"
        # a job created later goes to the end even after reordering
        mk("late", created=t + 100)
        assert order()[-1] == "late"
        # validation
        assert a.post("/api/queue/jobs/j0/reorder", json={}).status_code == 400
        assert a.post("/api/queue/jobs/j0/reorder", json={"to": 0}).status_code == 422
        assert a.post("/api/queue/jobs/j0/reorder", json={"direction": "sideways"}).status_code == 422
        assert a.post("/api/queue/jobs/nope/reorder", json={"to": 1}).status_code == 404
        mk("busy", status="printing")
        assert a.post("/api/queue/jobs/busy/reorder", json={"to": 1}).status_code == 409
        assert len(audits("queue_reorder")) >= 5
        # queues of other printers are untouched
        mk("o1", printer="other", created=t), mk("o2", printer="other", created=t + 1)
        a.post("/api/queue/jobs/o2/reorder", json={"direction": "top"})
        assert order("other") == ["o2", "o1"] and order()[0] == "j2"


def test_cancel_all_only_queued_of_that_printer():
    from app import db
    hub_ws = FakeWS()
    with admin() as a:
        mk("q1"), mk("q2"), mk("pr", status="printing"), mk("ap", status="pending_approval"), mk("oth", printer="other")
        r = a.post("/api/queue/cancel-all", json=P)
        assert r.json() == {"ok": True, "canceled": 2}
        st = {x["id"]: x["status"] for x in db.q("SELECT id,status FROM jobs")}
        assert st == {"q1": "canceled", "q2": "canceled", "pr": "printing", "ap": "pending_approval", "oth": "queued"}
        assert audits("queue_cancel_all")[0]["detail"] == "2 tác vụ"
        assert a.post("/api/queue/cancel-all", json={"agent_id": AG, "printer_id": "zzz"}).status_code == 404
        assert a.post("/api/queue/cancel-all", json={"agent_id": "nope", "printer_id": "p1"}).status_code == 404


def test_retry_with_and_without_file(tmp_path):
    from app import config, db, hub
    ws = FakeWS()
    hub.conns[AG] = ws
    f = tmp_path / "old.pdf"
    f.write_bytes(make_pdf())
    with admin() as a:
        mk("bad", status="failed", path=str(f), owner="p:x", person="Lan", message="lỗi")
        r = a.post("/api/queue/jobs/bad/retry")
        assert r.status_code == 200
        nj = r.json()["job"]
        assert nj["id"] != "bad" and nj["status"] == "sent" and sent_ids(ws) == [nj["id"]]
        row = db.q1("SELECT * FROM jobs WHERE id=?", (nj["id"],))
        assert row["owner"] == "p:x" and row["person_name"] == "Lan" and row["file_path"] != str(f)
        assert open(row["file_path"], "rb").read() == f.read_bytes()
        assert db.q1("SELECT status FROM jobs WHERE id='bad'")["status"] == "failed"
        assert audits("job_retry")[0]["target"] == "bad"
        # file gone (purged after 7 days)
        f.unlink()
        r = a.post("/api/queue/jobs/bad/retry")
        assert r.status_code == 410 and "7 ngày" in r.json()["detail"]
        mk("ok", status="completed"), mk("nofile", status="failed", path=None)
        assert a.post("/api/queue/jobs/ok/retry").status_code == 409
        assert a.post("/api/queue/jobs/nofile/retry").status_code == 410
        assert a.post("/api/queue/jobs/zzz/retry").status_code == 404
        # test pages have no file
        mk("tp", status="failed", kind="test", filename="Trang in thử")
        assert a.post("/api/queue/jobs/tp/retry").status_code == 200


def test_move_validation():
    from app import db, hub
    ws2 = FakeWS()
    with admin() as a:
        t = time.time()
        f = config_file()
        mk("m1", path=f, created=t), mk("m2", path=f, created=t + 1, color="color")
        mv = lambda j, ag, p: a.post(f"/api/queue/jobs/{j}/move", json={"agent_id": ag, "printer_id": p})  # noqa: E731
        # same agent, other printer name known? p1 only exists: same printer rejected, unknown printer 404
        assert mv("m1", AG, "p1").status_code == 400
        assert mv("m1", AG, "zzz").status_code == 404
        assert mv("m1", "nope", "p1").status_code == 404
        # other agent offline
        assert mv("m1", AG2, "q1").status_code == 409
        hub.conns[AG2] = ws2
        # colour job to a mono printer: capability mismatch
        r = mv("m2", AG2, "q1")
        assert r.status_code == 400 and "không in màu" in r.json()["detail"]
        assert db.q1("SELECT agent_id FROM jobs WHERE id='m2'")["agent_id"] == AG
        r = mv("m1", AG2, "q1")
        assert r.status_code == 200
        row = db.q1("SELECT * FROM jobs WHERE id='m1'")
        assert (row["agent_id"], row["agent_name"], row["printer_id"]) == (AG2, "Nhà 2", "q1") and row["status"] == "sent"
        assert sent_ids(ws2) == ["m1"] and sent_ids(hub.conns.get(AG) or FakeWS()) == []
        assert audits("queue_move")[0]["detail"].endswith(f"-> {AG2}:q1")
        # not queued any more
        assert mv("m1", AG, "p1").status_code == 409
        # file gone
        mk("m3", path="/nonexistent/x.pdf")
        assert mv("m3", AG2, "q1").status_code == 409
        # a paused target keeps it queued
        a.post("/api/queue/pause", json={"agent_id": AG2, "printer_id": "q1"})
        mk("m4", path=f)
        assert mv("m4", AG2, "q1").status_code == 200
        assert db.q1("SELECT status FROM jobs WHERE id='m4'")["status"] == "queued"


def config_file():
    import tempfile
    d = tempfile.mkdtemp()
    p = d + "/f.pdf"
    open(p, "wb").write(make_pdf())
    return p


def test_admin_only_404_on_print_channel_and_guest():
    with admin() as a:
        c, _ = person_client(a, "Lan")
    for method, path in (("get", "/api/queue"), ("post", "/api/queue/pause"), ("post", "/api/queue/resume"),
                         ("post", "/api/queue/cancel-all"), ("post", "/api/queue/jobs/x/reorder"),
                         ("post", "/api/queue/jobs/x/move"), ("post", "/api/queue/jobs/x/retry"),
                         ("get", "/api/jobs/history"), ("get", "/api/jobs/history.csv")):
        r = getattr(c, method)(path)
        assert r.status_code == 404, (path, r.status_code)
    from app import auth
    assert auth.is_admin_path("/api/jobs/history") and auth.is_admin_path("/api/jobs/history.csv") and auth.is_admin_path("/api/queue")
    assert not auth.is_admin_path("/api/jobs")


def test_overview_shape():
    with admin() as a:
        mk("a1", status="printing"), mk("a2"), mk("a3")
        a.post("/api/queue/pause", json=P)
        d = a.get("/api/queue").json()["printers"]
        p1 = next(x for x in d if x["agent_id"] == AG and x["printer_id"] == "p1")
        assert p1["paused"] is True and [j["id"] for j in p1["active"]] == ["a1"]
        assert [(j["id"], j["position"]) for j in p1["queued"]] == [("a2", 2), ("a3", 3)]
        assert any(x["agent_id"] == AG2 and not x["paused"] for x in d)


def test_pause_unknown_printer_and_agent_delete_clears():
    from app import jobqueue
    with admin() as a:
        assert a.post("/api/queue/pause", json={"agent_id": AG, "printer_id": "ghost"}).status_code == 404
        a.post("/api/queue/pause", json={"agent_id": AG2, "printer_id": "q1"})
        assert jobqueue.is_paused(AG2, "q1")
        assert a.delete(f"/api/agents/{AG2}").status_code == 200
        assert not jobqueue.is_paused(AG2, "q1")


# ---------------------------------------------------------------- history
def seed_history():
    t = time.time()
    day = 86400
    mk("h1", status="completed", created=t - 40 * day, owner="p:1", person="Lan", filename="Hóa đơn_100%.pdf", pages=3, color="color")
    mk("h2", status="completed", created=t - 3 * day, owner="p:1", person="Lan", filename="bài tập.pdf", pages=5)
    mk("h3", status="failed", created=t - 2 * day, owner="p:2", person="Minh", filename="x.pdf", pages=2, printer="p9")
    mk("h4", status="canceled", created=t - 1 * day, owner="g", person="Khách", filename="y.pdf", pages=7)
    mk("h5", status="completed", created=t, owner="p:2", person="Minh", filename="z.pdf", pages=4, color="color")
    return t


def test_history_filters_and_pagination():
    t = seed_history()
    ids = lambda r: [x["id"] for x in r.json()["items"]]  # noqa: E731
    with admin() as a:
        r = a.get("/api/jobs/history")
        assert ids(r) == ["h5", "h4", "h3", "h2", "h1"] and r.json()["total"] == 5 and r.json()["pages"] == 1
        assert ids(a.get("/api/jobs/history?person=Lan")) == ["h2", "h1"]
        assert ids(a.get("/api/jobs/history?status=failed,canceled")) == ["h4", "h3"]
        assert ids(a.get("/api/jobs/history?printer=p9")) == ["h3"]
        assert ids(a.get(f"/api/jobs/history?agent_id={AG2}")) == []
        # text search: LIKE wildcards are literal
        assert ids(a.get("/api/jobs/history?q=100%25")) == ["h1"]
        assert ids(a.get("/api/jobs/history?q=%25")) == ["h1"]
        assert ids(a.get("/api/jobs/history?q=_")) == ["h1"]
        assert ids(a.get("/api/jobs/history?q=bài")) == ["h2"]
        # date range, inclusive end day
        d = lambda off: time.strftime("%Y-%m-%d", time.gmtime(t + 7 * 3600 - off * 86400))  # noqa: E731
        assert ids(a.get(f"/api/jobs/history?date_from={d(3)}&date_to={d(2)}")) == ["h3", "h2"]
        assert ids(a.get(f"/api/jobs/history?date_to={d(30)}")) == ["h1"]
        # pagination
        r = a.get("/api/jobs/history?page_size=2&page=2").json()
        assert [x["id"] for x in r["items"]] == ["h3", "h2"] and r["total"] == 5 and r["pages"] == 3
        assert [x["id"] for x in a.get("/api/jobs/history?page_size=2&page=3").json()["items"]] == ["h1"]
        assert a.get("/api/jobs/history?page_size=2&page=9").json()["items"] == []
        assert len(a.get("/api/jobs/history?page_size=9999").json()["items"]) == 5  # clamped to 200
        # bad input
        assert a.get("/api/jobs/history?status=bogus").status_code == 400
        assert a.get("/api/jobs/history?date_from=yesterday").status_code == 400
        # SQL injection attempts are inert
        assert a.get("/api/jobs/history?person=' OR 1=1 --").json()["total"] == 0


def test_csv_bom_headers_escaping():
    from app import jobqueue
    t = time.time()
    mk("e1", filename='=HYPERLINK("http://x","a"),b.pdf', person="@evil", created=t, status="completed", message="+cmd")
    mk("e2", filename="-1+1.pdf", created=t - 1, color="color", message="dòng\nmới, \"trích\"")
    mk("e3", filename="Bình thường.pdf", created=t - 2, status="failed", person="Lan")
    with admin() as a:
        r = a.get("/api/jobs/history.csv")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
        assert "attachment" in r.headers["content-disposition"] and ".csv" in r.headers["content-disposition"]
        assert r.content.startswith(b"\xef\xbb\xbf")
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        assert rows[0] == jobqueue.CSV_HEAD and rows[0][0] == "Thời gian" and "Người in" in rows[0]
        assert len(rows) == 4
        by = {x[2].lstrip("'"): x for x in rows[1:]}
        e1 = rows[1]
        assert e1[1] == "'@evil" and e1[2].startswith("'=HYPERLINK") and e1[11] == "'+cmd"
        assert rows[2][2] == "'-1+1.pdf" and rows[2][8] == "Màu" and rows[2][11] == 'dòng\nmới, "trích"'
        assert rows[3][2] == "Bình thường.pdf" and rows[3][5] == "Lỗi" and rows[3][4] == "HL"
        assert not any(c[:1] in "=+-@" for row in rows[1:] for c in row if isinstance(c, str) and c)
        # filters apply to the export
        r = a.get("/api/jobs/history.csv?status=failed")
        assert len(list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))) == 2
        assert a.get("/api/jobs/history.csv?status=zzz").status_code == 400
        assert audits("history_export")


def test_cell_helper():
    from app import jobqueue
    for bad in ("=1", "+1", "-1", "@a", "\t=1", "\r1"):
        assert jobqueue.cell(bad) == "'" + bad
    assert jobqueue.cell("ok") == "ok" and jobqueue.cell(5) == 5 and jobqueue.cell("") == ""


def test_dashboard_monthly_stats():
    from app import jobqueue
    t = time.time()
    label, a0, b0 = jobqueue.month_range(None, t)
    mid = (a0 + b0) / 2 if a0 < t < b0 else t
    mk("s1", created=t, status="completed", owner="p:1", person="Lan", pages=3, color="color")
    mk("s2", created=t, status="completed", owner="p:1", person="Lan", pages=2, color="monochrome")
    mk("s3", created=t, status="failed", owner="p:1", person="Lan", pages=50)
    mk("s4", created=t, status="canceled", owner="p:1", person="Lan", pages=60)
    mk("s5", created=t, status="completed", owner="p:2", person="Minh", pages=9, color="auto")
    mk("s6", created=a0 - 10, status="completed", owner="p:2", person="Minh", pages=100)  # previous month
    mk("s7", created=t, status="pending_approval", owner="p:2", person="Minh", pages=100)
    with admin() as a:
        d = a.get("/api/dashboard").json()["monthly"]
        assert d["month"] == label
        assert d["people"] == [{"name": "Minh", "jobs": 1, "pages": 9, "color_pages": 0, "mono_pages": 9},
                               {"name": "Lan", "jobs": 2, "pages": 5, "color_pages": 3, "mono_pages": 2}]
        prev = a.get(f"/api/dashboard?month={jobqueue.month_range(None, a0 - 10)[0]}").json()["monthly"]
        assert prev["people"] == [{"name": "Minh", "jobs": 1, "pages": 100, "color_pages": 0, "mono_pages": 100}]
        assert a.get("/api/dashboard?month=2026-13").status_code == 400
    assert jobqueue.month_range("2026-12")[0] == "2026-12"
    assert jobqueue.month_range("2026-12")[2] - jobqueue.month_range("2026-12")[1] == 31 * 86400


def test_failed_job_keeps_file_until_purge(tmp_path):
    from app import db, hub
    f = tmp_path / "k.pdf"
    f.write_bytes(b"x")
    mk("k1", status="sent", path=str(f))
    assert hub.set_status("k1", "failed", "boom") and f.exists()
    mk("k2", status="sent", path=str(f))
    assert hub.set_status("k2", "completed", "") and not f.exists()
