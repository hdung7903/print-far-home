"""Print policy (docs/CONTRACT-v5.md s.2): settings, pure rule helpers, per-day quota accounting."""
import json
import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator

from . import db, pdfprep

KEY = "policy"
DEFAULT_TZ = "Asia/Ho_Chi_Minh"
GUEST = "Khách"
ADMIN_LABEL = "Quản trị"
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_VN = timezone(timedelta(hours=7))  # Vietnam has no DST: fallback when tzdata is missing


def tzinfo(name: str):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return _VN if name == DEFAULT_TZ else None


class AllowedHours(BaseModel):
    start: str
    end: str
    tz: str = DEFAULT_TZ

    @field_validator("start", "end")
    @classmethod
    def _hhmm(cls, v: str) -> str:
        if not HHMM.match(v):
            raise ValueError("Giờ phải có dạng HH:MM")
        return v

    @field_validator("tz")
    @classmethod
    def _tz(cls, v: str) -> str:
        if tzinfo(v) is None:
            raise ValueError("Múi giờ không hợp lệ")
        return v


class Policy(BaseModel):
    force_monochrome: bool = False
    default_duplex: Literal["one-sided", "two-sided-long-edge", "two-sided-short-edge"] | None = None
    max_copies: int = Field(99, ge=1, le=99)
    max_pages_per_job: int | None = Field(None, ge=1, le=100000)
    approval_over_pages: int | None = Field(None, ge=1, le=100000)
    allowed_hours: AllowedHours | None = None
    guest_daily_page_limit: int | None = Field(None, ge=0, le=100000)
    allow_scan: bool = False  # named people (admin must allow explicitly) (admin is never limited)
    guest_allow_scan: bool = False


def get() -> dict:
    raw = db.get_setting(KEY)
    try:
        return Policy(**json.loads(raw)).model_dump() if raw else Policy().model_dump()
    except (ValueError, TypeError):
        return Policy().model_dump()


def put(p: Policy) -> dict:
    d = p.model_dump()
    db.set_setting(KEY, json.dumps(d))
    return d


# ---- pure helpers
def estimate_pages(total: int, opts: dict) -> int:
    """Printed paper sides: selected pages / pages_per_sheet (rounded up) x copies."""
    n = len(pdfprep.select_pages(total, opts["page_ranges"], opts["page_set"], opts["reverse"]))
    return math.ceil(n / opts["pages_per_sheet"]) * opts["copies"]


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def in_allowed_hours(ah: dict | None, now: float | None = None) -> bool:
    if not ah:
        return True
    tz = tzinfo(ah.get("tz") or DEFAULT_TZ) or _VN
    t = datetime.fromtimestamp(now or time.time(), tz)
    cur, a, b = t.hour * 60 + t.minute, _minutes(ah["start"]), _minutes(ah["end"])
    if a == b:
        return True
    return a <= cur < b if a < b else (cur >= a or cur < b)  # a > b: window wraps past midnight


def day_start(now: float | None = None) -> float:
    """Start of the current day in Asia/Ho_Chi_Minh (quota day)."""
    tz = tzinfo(DEFAULT_TZ) or _VN
    t = datetime.fromtimestamp(now or time.time(), tz)
    return t.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


COUNTED = "status NOT IN ('canceled','failed')"


def pages_since(owner: str | None, since: float, guests: bool = False) -> int:
    if guests:
        r = db.q1(f"SELECT COALESCE(SUM(pages_estimate),0) AS n FROM jobs WHERE owner NOT LIKE 'p:%' AND owner NOT IN ('admin','') "
                  f"AND created_at>=? AND {COUNTED}", (since,))
    else:
        r = db.q1(f"SELECT COALESCE(SUM(pages_estimate),0) AS n FROM jobs WHERE owner=? AND created_at>=? AND {COUNTED}",
                  (owner, since))
    return int(r["n"])


def quota_for(p: dict) -> tuple[int | None, int]:
    """(daily limit or None, pages used today) for this principal's quota bucket."""
    since = day_start()
    if p["role"] == "admin":
        return None, pages_since(p["owner"], since)
    if p.get("person"):
        r = db.q1("SELECT daily_page_limit FROM people WHERE id=?", (p["person"]["id"],))
        return (r["daily_page_limit"] if r else None), pages_since(p["owner"], since)
    return get()["guest_daily_page_limit"], pages_since(None, since, guests=True)


def check_quota(p: dict, est: int) -> None:
    limit, used = quota_for(p)
    if limit is not None and used + est > limit:
        left = max(0, limit - used)
        raise HTTPException(403, f"Vượt hạn mức in hôm nay: còn {left} trang (job này cần {est} trang)")


def apply_early(pol: dict, opts: dict, raw_opts: dict | None) -> None:
    """Rewrite/validate normalized options for a role=user job (400/403 on violation)."""
    if pol["force_monochrome"]:
        opts["color"] = "monochrome"
    if pol["default_duplex"] and not (isinstance(raw_opts, dict) and "duplex" in raw_opts):
        opts["duplex"] = pol["default_duplex"]
    if opts["copies"] > pol["max_copies"]:
        raise HTTPException(400, f"Số bản in tối đa là {pol['max_copies']}")
    ah = pol["allowed_hours"]
    if not in_allowed_hours(ah):
        raise HTTPException(403, f"Ngoài giờ cho phép in ({ah['start']}–{ah['end']})")
