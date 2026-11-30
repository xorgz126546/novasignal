"""Our indicators must match the industry reference (TA-Lib, BSD-2). Dev-only dependency: skipped if absent."""
import math

import pytest

talib = pytest.importorskip("talib")
np = pytest.importorskip("numpy")

from app.market import indicators as ta  # noqa: E402
from app.market.tools import tool_features  # noqa: E402
from conftest import make_candles  # noqa: E402


def _series(n=600):
    return [100 * (1 + 0.0007 * i) * (1 + 0.03 * math.sin(i / 7) + 0.015 * math.sin(i / 2.3)) for i in range(n)]


def _close(a, b, skip=150, tol=1e-5):
    a = np.array([np.nan if x is None else x for x in a], dtype=float)
    b = np.asarray(b, dtype=float)
    m = ~np.isnan(a) & ~np.isnan(b)
    m[:skip] = False
    assert m.sum() > 100 and np.max(np.abs(a[m] - b[m]) / np.maximum(np.abs(b[m]), 1e-9)) < tol


def test_core_indicators_match_talib():
    cs = make_candles(_series())
    c, h, lo = [x.close for x in cs], [x.high for x in cs], [x.low for x in cs]
    C, H, L = (np.array(v, dtype=float) for v in (c, h, lo))
    _close(ta.ema(c, 50), talib.EMA(C, 50))
    _close(ta.rsi(c, 14), talib.RSI(C, 14))
    _close(ta.macd(c)[0], talib.MACD(C, 12, 26, 9)[0])
    _close(ta.bollinger(c, 20, 2)[0], talib.BBANDS(C, 20, 2, 2)[0])
    _close(ta.atr(h, lo, c, 14), talib.ATR(H, L, C, 14))
    _close(ta.adx(h, lo, c, 14), talib.ADX(H, L, C, 14), tol=1e-4)  # Wilder seed differs by <0.01%


def test_tool_indicators_match_talib():
    cs = make_candles(_series(300), vols=[100 + (i * 37) % 90 for i in range(300)])
    C, H, L, V = (np.array([getattr(x, k) for x in cs], dtype=float) for k in ("close", "high", "low", "volume"))
    f = tool_features(cs, "1h", {"mfi", "cci", "williams_r"})
    assert abs(f["mfi_1h"] - talib.MFI(H, L, C, V, 14)[-1]) < 1e-6
    assert abs(f["cci_1h"] - talib.CCI(H, L, C, 20)[-1]) < 1e-6
    assert abs(f["willr_1h"] - talib.WILLR(H, L, C, 14)[-1]) < 1e-6
