import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from . import agentupdate, auth, db, hub, monitor, printerstatus, scans

log = logging.getLogger("pfh.ws")
router = APIRouter()

def clean_caps(c) -> dict:
    """Normalize Capabilities from an agent payload (always returns a full object)."""
    c = c if isinstance(c, dict) else {}

    def tri(v):
        return v if isinstance(v, bool) else None

    def strs(v, n=40):
        return [str(x)[:60] for x in v[:n] if isinstance(x, (str, int))] if isinstance(v, list) else []

    trays = []
    for t in c.get("trays", [])[:40] if isinstance(c.get("trays"), list) else []:
        if isinstance(t, dict) and t.get("id") not in (None, ""):
            trays.append({"id": str(t["id"])[:100], "name": str(t.get("name", t["id"]))[:100]})
    q = [x for x in strs(c.get("quality")) if x in ("draft", "normal", "high")]
    return {"duplex": tri(c.get("duplex")), "color": tri(c.get("color")), "media": strs(c.get("media")),
            "trays": trays, "quality": q}


STATUSES = ("downloading", "printing", "completed", "failed", "canceled")


@router.websocket("/api/agent/ws")
async def agent_ws(ws: WebSocket):
    tok = auth.bearer(ws.headers)
    agent = db.agent_by_token(tok) if tok else None
    await ws.accept()
    if not agent:
        await ws.close(code=4401)
        return
    aid = agent["id"]
    registered = False
    try:
        while True:
            try:
                msg = json.loads(await ws.receive_text())
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            t = msg.get("type")
            now = time.time()
            if t == "hello":
                db.x("UPDATE agents SET hostname=?, os=?, version=?, last_seen=? WHERE id=?",
                     (str(msg.get("hostname", ""))[:120], str(msg.get("os", ""))[:30],
                      str(msg.get("version", ""))[:30], now, aid))
                if "scanners" in msg:
                    scans.set_scanners(aid, msg.get("scanners"))
                await hub.register(aid, ws)
                registered = True
                await hub.deliver_pending(aid)
                await agentupdate.on_hello(aid, ws, str(msg.get("version", ""))[:30])
            elif not registered:
                continue
            elif t == "scanners":
                scans.set_scanners(aid, msg.get("scanners"))
            elif t == "scan_status":
                try:
                    scans.on_status(aid, msg)
                except Exception:
                    log.exception("scan status failed")
            elif t == "printers":
                if "scanners" in msg:
                    scans.set_scanners(aid, msg.get("scanners"))
                plist = msg.get("printers")
                if isinstance(plist, list):
                    plist = [{**{k: (v if isinstance(v, (bool, int, float)) else str(v)[:300])
                                 for k, v in p.items() if k != "capabilities"},
                              "capabilities": clean_caps(p.get("capabilities"))}
                             for p in plist[:100] if isinstance(p, dict)]
                    old = db.agent_by_id(aid)
                    db.x("UPDATE agents SET printers_json=?, last_seen=? WHERE id=?",
                         (json.dumps(plist, ensure_ascii=False), now, aid))
                    try:
                        monitor.on_printers(aid, old["name"] if old else aid, old["printers_json"] if old else "[]", plist)
                    except Exception:
                        log.exception("printer monitor failed")
            elif t == "printer_status":
                try:
                    a = db.agent_by_id(aid)
                    printerstatus.on_status(aid, a["name"] if a else aid, msg, now)
                except Exception:
                    log.exception("printer status failed")
            elif t == "update_result":
                agentupdate.on_result(aid, msg)
            elif t == "diagnostics":
                hub.resolve_diagnostics(aid, msg)
            elif t == "logs":
                hub.resolve_logs(aid, msg)
            elif t == "job_status":
                st = msg.get("status")
                r = db.q1("SELECT * FROM jobs WHERE id=? AND agent_id=?", (msg.get("job_id"), aid))
                if r and st in STATUSES:
                    hub.set_status(r["id"], st, str(msg.get("message", ""))[:500])
                db.x("UPDATE agents SET last_seen=? WHERE id=?", (now, aid))
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("agent ws error")
    finally:
        if registered:
            hub.unregister(aid, ws)
        db.x("UPDATE agents SET last_seen=? WHERE id=?", (time.time(), aid))
