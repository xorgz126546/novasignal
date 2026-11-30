"""Starter protection — the first live trades of a new account are the most fragile.

Monte Carlo on our best strategy's real numbers (41% wins, win ≈ 1.86× the loss): over the first 10 trades there
is ~36% chance to end slightly negative whatever the size; the SIZE decides how much. At 0.5% risk per trade the
worst case (10 losses in a row) is −4.9% and a −5% drawdown is practically impossible; at 2% it is −18%.

While active (until N signals have closed since it started), every published signal must:
  - come from a strategy with backtest evidence (quality mode grade ≥ B) — the classic engine stays silent;
  - have a BTC market filter that is OK (no "decoupled leader" exception);
  - score at least `min_score`;
and sizing is reduced: 0.5% risk per trade, 1 open signal at a time, at most 2 new signals a day.
When it completes, the owner gets a summary and normal (quality) mode continues.
"""
from __future__ import annotations

import statistics

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AppSetting, Signal, utcnow
from ..trading_config import RiskConfig
from . import versions

KEY = "starter_state"
DEFAULTS = {"enabled": True, "trades": 10, "risk_pct": 0.5, "max_open": 1, "max_per_day": 2, "min_score": 65.0}


def settings(db: Session) -> dict:
    return {**DEFAULTS, **(versions.active_data(db, "starter") or {})}


def _state(db: Session) -> dict:
    row = db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY, value={"started_at": utcnow().isoformat(), "done": False})
        db.add(row)
        db.commit()
    return dict(row.value)


def progress(db: Session) -> dict:
    from datetime import datetime

    st = _state(db)
    since = datetime.fromisoformat(st["started_at"])
    sigs = list(db.scalars(select(Signal).where(Signal.created_at >= since, Signal.theoretical_outcome.is_not(None))))
    nets = [s.theoretical_return_pct - 0.3 for s in sigs if s.theoretical_return_pct is not None]
    return {"started_at": st["started_at"], "done": st.get("done", False), "closed": len(nets),
            "wins": sum(1 for x in nets if x > 0), "losses": sum(1 for x in nets if x <= 0),
            "avg_net_pct": round(statistics.fmean(nets), 2) if nets else None}


def active(db: Session) -> bool:
    from ..config import get_settings

    cfg = settings(db)
    if not get_settings().hq_starter or not cfg.get("enabled", True):
        return False
    st = _state(db)
    return not st.get("done") and progress(db)["closed"] < int(cfg["trades"])


def apply(db: Session, risk: RiskConfig) -> RiskConfig:
    """Smaller size and fewer concurrent signals while the starter phase is active."""
    if not active(db):
        return risk
    c = settings(db)
    return risk.model_copy(update={"risk_per_trade_pct": min(risk.risk_per_trade_pct, float(c["risk_pct"])),
                                   "max_open_signals": min(risk.max_open_signals, int(c["max_open"])),
                                   "max_signals_per_day": min(risk.max_signals_per_day, int(c["max_per_day"]))})


def min_score(db: Session, current: float) -> float:
    return max(current, float(settings(db)["min_score"])) if active(db) else current


async def check_complete(db: Session, notify_owner=None) -> bool:
    """Close the starter phase once enough signals have closed, and tell the owner how it went."""
    st = _state(db)
    if st.get("done"):
        return False
    p = progress(db)
    if p["closed"] < int(settings(db)["trades"]):
        return False
    row = db.get(AppSetting, KEY)
    row.value = {**st, "done": True, "finished_at": utcnow().isoformat(), "result": p}
    db.commit()
    if notify_owner:
        await notify_owner("\n".join([
            "🎓 <b>انتهت مرحلة الحماية (أول الصفقات)</b>",
            f"صفقات مغلقة: {p['closed']} — رابحة {p['wins']}، خاسرة {p['losses']}، المتوسط بعد التكاليف {p['avg_net_pct']:+.2f}%",
            "نكمل في وضع الجودة العادي (مخاطرة 1% للصفقة). إذا تحب نبقى في الحماية أكثر، قلّي.",
            "<i>ليست نصيحة مالية.</i>"]))
    return True
