"""Starter protection: first live trades are evidence-only, smaller and one at a time; classic engine silent."""
from datetime import timedelta

import pytest

from app.config import get_settings
from app.hq import starter
from app.models import Signal, utcnow
from app.trading_config import RiskConfig
from test_hq_trading import FakeMarket


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(get_settings(), "hq_starter", True)


def test_starter_shrinks_size_and_concurrency(db, on):
    r = starter.apply(db, RiskConfig())
    assert r.risk_per_trade_pct == 0.5 and r.max_open_signals == 1 and r.max_signals_per_day <= 2
    assert starter.min_score(db, 50) == 65


async def test_starter_completes_after_ten_closed_and_reports(db, on):
    now = utcnow()
    assert starter.active(db)
    for k in range(10):
        db.add(Signal(symbol=f"S{k}USDT", entry_price=100, take_profit=112, stop_loss=94, expected_move_pct=12, risk_reward=2,
                      confidence=70, status="TARGET_HIT", theoretical_outcome="TARGET_HIT" if k % 2 else "STOP_LOSS_HIT",
                      theoretical_return_pct=12.0 if k % 2 else -6.0, created_at=now + timedelta(minutes=1),
                      entry_valid_until=now, expires_at=now))
    db.commit()
    msgs = []

    async def owner(m, markup=None):
        msgs.append(m)
    assert await starter.check_complete(db, owner) and not starter.active(db)
    assert "انتهت مرحلة الحماية" in msgs[0] and starter.apply(db, RiskConfig()).risk_per_trade_pct == RiskConfig().risk_per_trade_pct


async def test_classic_engine_is_silent_during_starter(db, on):
    from app.engine.pipeline import run_scan_cycle
    c = await run_scan_cycle(db, FakeMarket("up"))
    assert c.status == "skipped" and "starter" in c.notes


def test_starter_can_be_switched_off(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "hq_starter", False)
    assert not starter.active(db) and starter.apply(db, RiskConfig()) == RiskConfig()
