"""Quality mode — publish less, but only what has evidence; stop what loses in real life.

1. Evidence gate (backtest): a strategy may publish only if its latest walk-forward replay on real data is at least
   grade B (positive after fees). Default min grade "B"; changeable only through a versioned config (`quality`).
   Applies to the 30-minute HQ cycle AND the daily pick.
2. Live kill-switch (real outcomes): every hour each source's closed signals of the last 45 days are reviewed.
   If a source has ≥ 4 closed signals, ≥ 3 stop-losses and a negative average after costs, it is PAUSED automatically
   (protective: it only reduces exposure) and the owner is told why. HQ strategies are paused through a versioned
   config (rollback-able); the classic 11-agent engine through `classic_paused`. Re-enabling is the owner's decision.
"""
from __future__ import annotations

import statistics
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AppSetting, Signal, utcnow
from . import versions

GRADES = "ABCDF"
DEFAULT_MIN_GRADE = "B"
COST_PCT = 0.3  # fees + slippage, both sides (approx.)
LIVE_WINDOW = timedelta(days=45)
MIN_CLOSED, MIN_STOPS = 4, 3
CLASSIC_KEY = "classic_paused"


def min_grade(db: Session) -> str:
    g = str((versions.active_data(db, "quality") or {}).get("min_grade", DEFAULT_MIN_GRADE)).upper()
    return g if g in GRADES else DEFAULT_MIN_GRADE


def grade_ok(grade: str, minimum: str) -> bool:
    return GRADES.index(grade) <= GRADES.index(minimum)


def classic_paused(db: Session) -> dict | None:
    row = db.get(AppSetting, CLASSIC_KEY)
    return dict(row.value) if row and row.value else None


def live_record(db: Session, now=None) -> dict[str, dict]:
    """Closed signals by source: HQ strategy id, or 'classic' for the original engine."""
    now = now or utcnow()
    rows = db.scalars(select(Signal).where(Signal.created_at >= now - LIVE_WINDOW, Signal.theoretical_outcome.is_not(None)))
    by: dict[str, list[Signal]] = {}
    for s in rows:
        if s.theoretical_return_pct is None:
            continue
        key = s.strategy_id if s.source == "hq" and s.strategy_id else "classic"
        by.setdefault(key, []).append(s)
    out = {}
    for k, sigs in by.items():
        nets = [s.theoretical_return_pct - COST_PCT for s in sigs]
        out[k] = {"closed": len(sigs), "tp": sum(1 for s in sigs if s.theoretical_outcome == "TARGET_HIT"),
                  "sl": sum(1 for s in sigs if s.theoretical_outcome == "STOP_LOSS_HIT"),
                  "avg_net_pct": round(statistics.fmean(nets), 2), "sum_net_pct": round(sum(nets), 2)}
    return out


def _failing(r: dict) -> bool:
    return r["closed"] >= MIN_CLOSED and r["sl"] >= MIN_STOPS and r["avg_net_pct"] < 0


async def review_live(db: Session, notify_owner=None, now=None) -> list[str]:
    """Pause every source whose REAL signals are losing. Returns the paused keys."""
    from .strategies.registry import active_strategies

    now = now or utcnow()
    rec = live_record(db, now)
    active = {a.strategy.id: a for a in active_strategies(db)}
    paused, lines = [], []
    for key, r in rec.items():
        if not _failing(r):
            continue
        if key == "classic":
            if classic_paused(db):
                continue
            db.merge(AppSetting(key=CLASSIC_KEY, value={"at": now.isoformat(), "record": r}))
            db.commit()
        elif key in active:
            v = versions.create_candidate(db, f"strategy:{key}", {"enabled": False, "paused_by": "quality",
                                                                  "record": r, "params": {}}, "quality",
                                          note=f"auto-paused: losing live record {r}")
            versions.activate_version(db, v.id, None)
            db.commit()
        else:
            continue
        paused.append(key)
        lines.append(f"• {key}: {r['closed']} صفقات مغلقة — هدف {r['tp']}، ستوب {r['sl']}، المتوسط {r['avg_net_pct']:+.2f}% بعد التكاليف")
    if paused and notify_owner:
        await notify_owner("\n".join([
            "🛑 <b>وضع الجودة: أوقفت مصادر توصيات خاسرة في الواقع</b>", "", *lines, "",
            "التوقيف حماية فقط (لا يفتح أي شيء جديد). الباقي يستمر. لإعادة التفعيل: لوحة HQ ← Versions، أو اكتب لي.",
            "<i>ليست نصيحة مالية.</i>"]))
    return paused


def report_md(db: Session) -> str:
    from .loops.daily_pick import evidence
    from .strategies.registry import active_strategies

    mg = min_grade(db)
    rec = live_record(db)
    lines = [f"# وضع الجودة (الحد الأدنى للدليل: {mg})", "", "| المصدر | دليل الاختبار | ينشر؟ | النتائج الحقيقية (45 يوم) |", "|---|---|---|---|"]
    for a in active_strategies(db):
        ev = evidence(db, a.strategy.id)
        r = rec.get(a.strategy.id)
        live = f"{r['closed']} مغلقة، {r['avg_net_pct']:+.2f}%" if r else "—"
        lines.append(f"| {a.strategy.name} | {ev['grade']} | {'✅' if grade_ok(ev['grade'], mg) else '⛔'} | {live} |")
    c = rec.get("classic")
    lines.append(f"| المحرك الكلاسيكي | — | {'⛔ موقوف' if classic_paused(db) else '✅'} | "
                 f"{(str(c['closed']) + ' مغلقة، ' + format(c['avg_net_pct'], '+.2f') + '%') if c else '—'} |")
    return "\n".join(lines)
