"""Quality mode: no evidence → no live signals; sources that lose in real life are paused automatically."""
from datetime import timedelta

from app.hq import quality
from app.hq.agents import risk as riskmod
from app.hq.loops import trading
from app.hq.models import HQBacktestRun
from app.hq.strategies.base import Setup
from app.hq.strategies.builtin import BUILTINS
from app.hq.strategies.registry import active_strategies
from app.models import Signal, utcnow
from test_hq_trading import FakeMarket


def _forced(monkeypatch, sid="trend_pullback"):
    def fake_eval(self, ctx, p, risk):
        e = ctx.last_price
        return Setup(self.id, ctx.symbol, e, round(e * 0.987, 4), round(e * 1.04, 4), round(e * 0.99, 4), 0.9, ["x"], 3.08, 2.33, 4.0, 1.3)
    monkeypatch.setattr(BUILTINS[sid].__class__, "evaluate", fake_eval)
    monkeypatch.setattr(riskmod, "btc_filter", lambda btc: (True, "BTC market filter: OK"))


def _grade(db, sid, exp, trades=30):
    db.add(HQBacktestRun(subject=f"strategy:{sid}@tournament", passed=False,
                         result={"summary": {"trades": trades, "expectancy_pct": exp, "win_rate": 0.4}}))
    db.commit()


async def test_untested_or_losing_strategies_cannot_publish(db, monkeypatch):
    _forced(monkeypatch)
    r = await trading.run_hq_cycle(db, FakeMarket("up"))  # untested → grade C
    assert r["signals"] == []
    _grade(db, "trend_pullback", -0.3)  # grade D
    assert (await trading.run_hq_cycle(db, FakeMarket("up")))["signals"] == []
    _grade(db, "trend_pullback", 0.4)  # grade B → allowed
    assert len((await trading.run_hq_cycle(db, FakeMarket("up")))["signals"]) == 1


def _closed(db, n_sl, n_tp, source="hq", sid="trend_pullback"):
    now = utcnow()
    for k in range(n_sl + n_tp):
        tp = k < n_tp
        db.add(Signal(symbol=f"S{k}USDT", entry_price=100, take_profit=104, stop_loss=98.7, expected_move_pct=4, risk_reward=3,
                      confidence=60, status="TARGET_HIT" if tp else "STOP_LOSS_HIT", source=source, strategy_id=sid if source == "hq" else None,
                      theoretical_outcome="TARGET_HIT" if tp else "STOP_LOSS_HIT", theoretical_return_pct=4.0 if tp else -1.3,
                      created_at=now - timedelta(days=2), entry_valid_until=now, expires_at=now))
    db.commit()


async def test_live_losers_are_paused_and_owner_is_told(db):
    _closed(db, 4, 0)  # HQ trend_pullback: 4 stop-losses
    _closed(db, 5, 1, source=None)  # classic engine: 5 SL, 1 TP → negative
    msgs = []

    async def owner(m, markup=None):
        msgs.append(m)
    paused = await quality.review_live(db, owner)
    assert set(paused) == {"trend_pullback", "classic"}
    assert "trend_pullback" not in {a.strategy.id for a in active_strategies(db)}
    assert quality.classic_paused(db) and msgs and "أوقفت" in msgs[0]
    assert await quality.review_live(db, owner) == []  # not twice


async def test_winners_are_not_paused(db):
    _closed(db, 3, 3)  # 3 SL (-1.3) and 3 TP (+4) → positive average
    assert await quality.review_live(db, None) == []


async def test_classic_engine_skips_when_paused(db):
    from app.engine.pipeline import run_scan_cycle
    from app.models import AppSetting
    db.add(AppSetting(key=quality.CLASSIC_KEY, value={"at": utcnow().isoformat()}))
    db.commit()
    c = await run_scan_cycle(db, FakeMarket("up"))
    assert c.status == "skipped" and "quality" in c.notes


def test_quality_report_lists_every_source(db):
    md = quality.report_md(db)
    assert "المحرك الكلاسيكي" in md and md.count("⛔") >= 13  # nothing graded yet → nothing publishes
