import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from . import auth, db, hub

log = logging.getLogger("pfh.ws")
router = APIRouter()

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
                await hub.register(aid, ws)
                registered = True
                await hub.deliver_pending(aid)
            elif not registered:
                continue
            elif t == "printers":
                plist = msg.get("printers")
                if isinstance(plist, list):
                    plist = [{k: (v if isinstance(v, (bool, int, float)) else str(v)[:300])
                              for k, v in p.items()} for p in plist[:100] if isinstance(p, dict)]
                    db.x("UPDATE agents SET printers_json=?, last_seen=? WHERE id=?",
                         (json.dumps(plist, ensure_ascii=False), now, aid))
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
