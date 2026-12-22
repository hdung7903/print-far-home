"""CONTRACT-v9: driver_generic flag admin-only, and printing->printing message refresh."""
import json

from .test_flow import TestClient, admin_app  # noqa: F401
from .test_v5 import AG, admin, clean, person_client  # noqa: F401


def test_driver_flag_admin_only(clean):
    from app import db, routes
    plist = [{"id": "p1", "name": "HL", "state": "idle", "driver_generic": True, "driver_hint": "Cài driver HL-L2360D"},
             {"id": "p2", "name": "Old", "state": "idle"}]
    db.x("UPDATE agents SET printers_json=? WHERE id=?", (json.dumps(plist), AG))
    row = db.agent_by_id(AG)
    adm = {p["id"]: p for p in routes._printers(row, "admin")}
    usr = {p["id"]: p for p in routes._printers(row, "user")}
    assert adm["p1"]["driver_generic"] is True and "HL-L2360D" in adm["p1"]["driver_hint"]
    assert "driver_generic" not in adm["p2"]            # old agent: field omitted
    assert "driver_generic" not in usr["p1"] and "driver_hint" not in usr["p1"]


def test_printing_message_refresh():
    from app import hub
    assert hub._sources("printing") == ("queued", "sent", "downloading", "printing")  # message-only refresh allowed
    assert "sent" not in hub._sources("sent")                                          # other states never repeat
