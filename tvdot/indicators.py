"""Pure pandas/numpy technical indicator engine, S/R pivots & composite scoring."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd


def _wilder_rma(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(alpha=1.0 / length, min_periods=length, adjust=False).mean()


def _compute_supertrend(
    df: pd.DataFrame, period: int = 10, multiplier: float = 3.0
) -> tuple[pd.Series, pd.Series]:
    high = df["High"].to_numpy(dtype=float)
    low = df["Low"].to_numpy(dtype=float)
    close = df["Close"].to_numpy(dtype=float)
    n = len(df)
    if n == 0:
        return pd.Series(dtype=float, index=df.index), pd.Series(dtype=float, index=df.index)

    prev_close = np.roll(close, 1)
    prev_close[0] = close[0]
    tr = np.maximum(
        high - low,
        np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)),
    )
    atr = pd.Series(tr, index=df.index).ewm(alpha=1.0 / period, adjust=False).mean().to_numpy()

    hl2 = (high + low) / 2.0
    upper_basic = hl2 + multiplier * atr
    lower_basic = hl2 - multiplier * atr

    final_upper = upper_basic.copy()
    final_lower = lower_basic.copy()
    direction = np.ones(n, dtype=int)
    supertrend = np.full(n, np.nan, dtype=float)

    for i in range(1, n):
        if upper_basic[i] < final_upper[i - 1] or close[i - 1] > final_upper[i - 1]:
            final_upper[i] = upper_basic[i]
        else:
            final_upper[i] = final_upper[i - 1]

        if lower_basic[i] > final_lower[i - 1] or close[i - 1] < final_lower[i - 1]:
            final_lower[i] = lower_basic[i]
        else:
            final_lower[i] = final_lower[i - 1]

        if direction[i - 1] == 1:
            if close[i] < final_lower[i]:
                direction[i] = -1
                supertrend[i] = final_upper[i]
            else:
                direction[i] = 1
                supertrend[i] = final_lower[i]
        else:
            if close[i] > final_upper[i]:
                direction[i] = 1
                supertrend[i] = final_lower[i]
            else:
                direction[i] = -1
                supertrend[i] = final_upper[i]

    supertrend[0] = final_lower[0]
    return pd.Series(supertrend, index=df.index), pd.Series(direction, index=df.index)


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Compute comprehensive US stock overlay & oscillator indicators."""
    if df is None or df.empty:
        return pd.DataFrame()

    out = df.copy()
    close = out["Close"]
    high = out["High"]
    low = out["Low"]
    volume = out["Volume"]

    # --- Moving Averages & GMMA (Guppy 12-EMA Ribbon) ---
    out["SMA5"] = close.rolling(5, min_periods=1).mean()
    out["SMA10"] = close.rolling(10, min_periods=1).mean()
    out["SMA20"] = close.rolling(20, min_periods=1).mean()
    out["SMA50"] = close.rolling(50, min_periods=1).mean()
    out["SMA200"] = close.rolling(200, min_periods=20).mean()
    for span in (3, 5, 8, 9, 10, 12, 15, 20, 30, 35, 40, 45, 50, 60):
        out[f"EMA{span}"] = close.ewm(span=span, adjust=False).mean()

    # --- VWAP (session VWAP for intraday, 20-bar rolling VWAP for daily+) ---
    typical_price = (high + low + close) / 3.0
    tpv = typical_price * volume
    dates = out.index.date
    is_intraday = len(out) > 1 and len(set(dates)) < len(out) * 0.8
    if is_intraday:
        cum_tpv = tpv.groupby(dates).cumsum()
        cum_vol = volume.groupby(dates).cumsum().replace(0, np.nan)
        out["VWAP"] = cum_tpv / cum_vol
    else:
        vol_sum = volume.rolling(20, min_periods=1).sum().replace(0, np.nan)
        out["VWAP"] = tpv.rolling(20, min_periods=1).sum() / vol_sum

    # --- True Range & ATR(14) ---
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    out["ATR"] = _wilder_rma(tr, 14)

    # --- Bollinger Bands (20, 2.0) ---
    bb_mid = close.rolling(20, min_periods=5).mean()
    bb_std = close.rolling(20, min_periods=5).std(ddof=0)
    out["BB_MID"] = bb_mid
    out["BB_UPPER"] = bb_mid + 2.0 * bb_std
    out["BB_LOWER"] = bb_mid - 2.0 * bb_std
    bb_width_abs = (out["BB_UPPER"] - out["BB_LOWER"]).replace(0, np.nan)
    out["BB_POS"] = (close - out["BB_LOWER"]) / bb_width_abs
    out["BB_WIDTH"] = bb_width_abs / bb_mid.replace(0, np.nan)

    # --- Keltner Channel (20, 1.5 * ATR20) ---
    kc_atr = _wilder_rma(tr, 20)
    out["KC_MID"] = out["EMA20"]
    out["KC_UPPER"] = out["KC_MID"] + 1.5 * kc_atr
    out["KC_LOWER"] = out["KC_MID"] - 1.5 * kc_atr

    # --- Bollinger Squeeze ---
    out["BB_SQUEEZE"] = (out["BB_UPPER"] < out["KC_UPPER"]) & (
        out["BB_LOWER"] > out["KC_LOWER"]
    )

    # --- Donchian Channel (20) ---
    out["DONCHIAN_UPPER"] = high.rolling(20, min_periods=1).max()
    out["DONCHIAN_LOWER"] = low.rolling(20, min_periods=1).min()
    out["DONCHIAN_MID"] = (out["DONCHIAN_UPPER"] + out["DONCHIAN_LOWER"]) / 2.0

    # --- SuperTrend (10, 3.0) ---
    st_val, st_dir = _compute_supertrend(out, period=10, multiplier=3.0)
    out["SUPERTREND"] = st_val
    out["SUPERTREND_DIR"] = st_dir

    # --- Ichimoku Cloud (9, 26, 52) ---
    tenkan = (high.rolling(9, min_periods=1).max() + low.rolling(9, min_periods=1).min()) / 2.0
    kijun = (high.rolling(26, min_periods=1).max() + low.rolling(26, min_periods=1).min()) / 2.0
    senkou_a = (tenkan + kijun) / 2.0
    senkou_b = (high.rolling(52, min_periods=1).max() + low.rolling(52, min_periods=1).min()) / 2.0
    out["ICHIMOKU_TENKAN"] = tenkan
    out["ICHIMOKU_KIJUN"] = kijun
    out["ICHIMOKU_SENKOU_A"] = senkou_a
    out["ICHIMOKU_SENKOU_B"] = senkou_b

    # --- RSI (14, Wilder smoothing) ---
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = _wilder_rma(gain, 14)
    avg_loss = _wilder_rma(loss, 14)
    rs = avg_gain / avg_loss.replace(0, np.nan)
    out["RSI"] = 100.0 - (100.0 / (1.0 + rs))
    out.loc[(avg_loss == 0) & (avg_gain > 0), "RSI"] = 100.0

    # --- MACD (12, 26, 9) ---
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    out["MACD"] = ema12 - ema26
    out["MACD_SIGNAL"] = out["MACD"].ewm(span=9, adjust=False).mean()
    out["MACD_HIST"] = out["MACD"] - out["MACD_SIGNAL"]

    # --- KDJ (9, 3, 3) ---
    low_9 = low.rolling(9, min_periods=1).min()
    high_9 = high.rolling(9, min_periods=1).max()
    denom = (high_9 - low_9).replace(0, np.nan)
    rsv = ((close - low_9) / denom * 100.0).fillna(50.0)
    out["KDJ_K"] = rsv.ewm(com=2, adjust=False).mean()
    out["KDJ_D"] = out["KDJ_K"].ewm(com=2, adjust=False).mean()
    out["KDJ_J"] = 3.0 * out["KDJ_K"] - 2.0 * out["KDJ_D"]

    # --- Williams %R (14) ---
    high_14 = high.rolling(14, min_periods=1).max()
    low_14 = low.rolling(14, min_periods=1).min()
    out["WILLR"] = -100.0 * (high_14 - close) / (high_14 - low_14).replace(0, np.nan)

    # --- Money Flow Index (MFI 14) ---
    mf_raw = typical_price * volume
    tp_diff = typical_price.diff()
    pos_mf = np.where(tp_diff > 0, mf_raw, 0.0)
    neg_mf = np.where(tp_diff < 0, mf_raw, 0.0)
    pos_mf_14 = pd.Series(pos_mf, index=out.index).rolling(14, min_periods=1).sum()
    neg_mf_14 = pd.Series(neg_mf, index=out.index).rolling(14, min_periods=1).sum()
    mfi_ratio = pos_mf_14 / neg_mf_14.replace(0, np.nan)
    out["MFI"] = 100.0 - (100.0 / (1.0 + mfi_ratio))
    out.loc[(neg_mf_14 == 0) & (pos_mf_14 > 0), "MFI"] = 100.0

    # --- ADX (14) ---
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    atr14 = out["ATR"].replace(0, np.nan)
    plus_di = 100.0 * _wilder_rma(pd.Series(plus_dm, index=out.index), 14) / atr14
    minus_di = 100.0 * _wilder_rma(pd.Series(minus_dm, index=out.index), 14) / atr14
    dx = (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan) * 100.0
    out["PLUS_DI"] = plus_di
    out["MINUS_DI"] = minus_di
    out["ADX"] = _wilder_rma(dx, 14)

    # --- OBV & Volume Ratio / Volume MAs ---
    price_dir = np.sign(close.diff().fillna(0.0))
    out["OBV"] = (price_dir * volume).cumsum()
    out["VOL_MA5"] = volume.rolling(5, min_periods=1).mean()
    out["VOL_MA10"] = volume.rolling(10, min_periods=1).mean()
    out["VOL_MA20"] = volume.rolling(20, min_periods=1).mean().replace(0, np.nan)
    out["VOL_RATIO"] = volume / out["VOL_MA20"]

    # --- TD Sequential Setup (1..9) + Aggressive 13 (A13) + Standard 13 with TDST Cancellation ---
    c_arr = close.to_numpy(dtype=float)
    h_arr = high.to_numpy(dtype=float)
    l_arr = low.to_numpy(dtype=float)
    n_bars = len(c_arr)
    td_buy = np.zeros(n_bars, dtype=int)
    td_sell = np.zeros(n_bars, dtype=int)
    td_buy_a13 = np.zeros(n_bars, dtype=int)
    td_sell_a13 = np.zeros(n_bars, dtype=int)
    td_buy_cd = np.zeros(n_bars, dtype=int)
    td_sell_cd = np.zeros(n_bars, dtype=int)

    b_cnt = 0
    s_cnt = 0

    buy_cd_active = False
    buy_a13_cnt = 0
    buy_a13_done = False
    buy_cd_cnt = 0
    buy_cd_done = False
    buy_cd_bar8_close: float | None = None
    buy_tdst: float | None = None

    sell_cd_active = False
    sell_a13_cnt = 0
    sell_a13_done = False
    sell_cd_cnt = 0
    sell_cd_done = False
    sell_cd_bar8_close: float | None = None
    sell_tdst: float | None = None

    for idx in range(n_bars):
        just_completed_buy9 = False
        just_completed_sell9 = False

        if idx >= 4:
            if c_arr[idx] < c_arr[idx - 4]:
                b_cnt = 1 if b_cnt >= 9 else b_cnt + 1
                s_cnt = 0
            elif c_arr[idx] > c_arr[idx - 4]:
                s_cnt = 1 if s_cnt >= 9 else s_cnt + 1
                b_cnt = 0
            else:
                b_cnt = 0
                s_cnt = 0
        td_buy[idx] = b_cnt
        td_sell[idx] = s_cnt

        if b_cnt == 9:
            just_completed_buy9 = True
            start_i = max(0, idx - 8)
            buy_tdst = float(np.max(h_arr[start_i : idx + 1]))
            buy_cd_active = True
            buy_a13_cnt = 0
            buy_a13_done = False
            buy_cd_cnt = 0
            buy_cd_done = False
            buy_cd_bar8_close = None
            # Cancel opposite countdown
            sell_cd_active = False
            sell_a13_cnt = 0
            sell_a13_done = False
            sell_cd_cnt = 0
            sell_cd_done = False
            sell_cd_bar8_close = None
            sell_tdst = None
        elif s_cnt == 9:
            just_completed_sell9 = True
            start_i = max(0, idx - 8)
            sell_tdst = float(np.min(l_arr[start_i : idx + 1]))
            sell_cd_active = True
            sell_a13_cnt = 0
            sell_a13_done = False
            sell_cd_cnt = 0
            sell_cd_done = False
            sell_cd_bar8_close = None
            # Cancel opposite countdown
            buy_cd_active = False
            buy_a13_cnt = 0
            buy_a13_done = False
            buy_cd_cnt = 0
            buy_cd_done = False
            buy_cd_bar8_close = None
            buy_tdst = None

        # TDST cancellation on subsequent bars
        if buy_cd_active and not just_completed_buy9 and buy_tdst is not None and c_arr[idx] > buy_tdst:
            buy_cd_active = False
            buy_a13_cnt = 0
            buy_cd_cnt = 0
            buy_cd_bar8_close = None
            buy_tdst = None
        if sell_cd_active and not just_completed_sell9 and sell_tdst is not None and c_arr[idx] < sell_tdst:
            sell_cd_active = False
            sell_a13_cnt = 0
            sell_cd_cnt = 0
            sell_cd_bar8_close = None
            sell_tdst = None

        if idx >= 2:
            if buy_cd_active:
                if not buy_a13_done:
                    if l_arr[idx] <= l_arr[idx - 2]:
                        buy_a13_cnt += 1
                        if buy_a13_cnt >= 13:
                            td_buy_a13[idx] = 13
                            buy_a13_done = True
                        else:
                            td_buy_a13[idx] = buy_a13_cnt
                    else:
                        td_buy_a13[idx] = buy_a13_cnt
                if not buy_cd_done:
                    if c_arr[idx] <= l_arr[idx - 2]:
                        if buy_cd_cnt < 12:
                            buy_cd_cnt += 1
                            td_buy_cd[idx] = buy_cd_cnt
                            if buy_cd_cnt == 8:
                                buy_cd_bar8_close = c_arr[idx]
                        else:
                            if buy_cd_bar8_close is None or l_arr[idx] <= buy_cd_bar8_close:
                                buy_cd_cnt = 13
                                td_buy_cd[idx] = 13
                                buy_cd_done = True
                            else:
                                td_buy_cd[idx] = buy_cd_cnt
                    else:
                        td_buy_cd[idx] = buy_cd_cnt
                if buy_a13_done and buy_cd_done:
                    buy_cd_active = False

            if sell_cd_active:
                if not sell_a13_done:
                    if h_arr[idx] >= h_arr[idx - 2]:
                        sell_a13_cnt += 1
                        if sell_a13_cnt >= 13:
                            td_sell_a13[idx] = 13
                            sell_a13_done = True
                        else:
                            td_sell_a13[idx] = sell_a13_cnt
                    else:
                        td_sell_a13[idx] = sell_a13_cnt
                if not sell_cd_done:
                    if c_arr[idx] >= h_arr[idx - 2]:
                        if sell_cd_cnt < 12:
                            sell_cd_cnt += 1
                            td_sell_cd[idx] = sell_cd_cnt
                            if sell_cd_cnt == 8:
                                sell_cd_bar8_close = c_arr[idx]
                        else:
                            if sell_cd_bar8_close is None or h_arr[idx] >= sell_cd_bar8_close:
                                sell_cd_cnt = 13
                                td_sell_cd[idx] = 13
                                sell_cd_done = True
                            else:
                                td_sell_cd[idx] = sell_cd_cnt
                    else:
                        td_sell_cd[idx] = sell_cd_cnt
                if sell_a13_done and sell_cd_done:
                    sell_cd_active = False

    out["TD_BUY_SETUP"] = td_buy
    out["TD_SELL_SETUP"] = td_sell
    out["TD_BUY_A13"] = td_buy_a13
    out["TD_SELL_A13"] = td_sell_a13
    out["TD_BUY_CD"] = td_buy_cd
    out["TD_SELL_CD"] = td_sell_cd

    return out


def compute_pivot_levels(df: pd.DataFrame) -> dict[str, float | None]:
    """Compute classic floor pivot S/R from previous bar + 20D/60D swing levels."""
    if df is None or len(df) < 2:
        return {}
    ref = df.iloc[-2]
    h = float(ref["High"])
    l = float(ref["Low"])
    c = float(ref["Close"])
    p = (h + l + c) / 3.0
    r1 = 2.0 * p - l
    s1 = 2.0 * p - h
    r2 = p + (h - l)
    s2 = p - (h - l)

    tail20 = df.tail(20)
    tail60 = df.tail(60)
    return {
        "pivot_p": round(p, 2),
        "pivot_r1": round(r1, 2),
        "pivot_r2": round(r2, 2),
        "pivot_s1": round(s1, 2),
        "pivot_s2": round(s2, 2),
        "high_20d": round(float(tail20["High"].max()), 2),
        "low_20d": round(float(tail20["Low"].min()), 2),
        "high_60d": round(float(tail60["High"].max()), 2),
        "low_60d": round(float(tail60["Low"].min()), 2),
    }


def _safe_float(val: Any, digits: int = 2) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, digits)


def _sanitize_value(val: Any) -> Any:
    if isinstance(val, (float, np.floating)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else round(f, 4)
    if isinstance(val, (bool, np.bool_)):
        return bool(val)
    if isinstance(val, (int, np.integer)):
        return int(val)
    if isinstance(val, list):
        return [_sanitize_value(item) for item in val]
    if isinstance(val, dict):
        return {k: _sanitize_value(v) for k, v in val.items()}
    if val is None:
        return None
    try:
        if bool(pd.isna(val)):
            return None
    except (TypeError, ValueError):
        pass
    return val


def sanitize_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace NaN/Inf values with None for strict JSON compliance."""
    return [{k: _sanitize_value(v) for k, v in row.items()} for row in records]


def compute_signal_summary(
    df: pd.DataFrame, symbol: str, *, indicators: pd.DataFrame | None = None
) -> dict[str, Any]:
    """Produce composite -100..+100 technical score and structured signal notes."""
    ind = compute_indicators(df) if indicators is None else indicators
    if ind.empty:
        return {"symbol": symbol, "error": "No market data available"}

    last = ind.iloc[-1]
    prev = ind.iloc[-2] if len(ind) >= 2 else last

    close = float(last["Close"])
    prev_close = float(prev["Close"])
    chg_pct = ((close - prev_close) / prev_close * 100.0) if prev_close else 0.0

    score = 0
    notes: list[str] = []

    # 1. Moving average trend alignment (-30 to +30)
    ema20 = _safe_float(last.get("EMA20"))
    ema50 = _safe_float(last.get("EMA50"))
    sma200 = _safe_float(last.get("SMA200"))

    if ema20 is not None and ema50 is not None:
        if close > ema20 > ema50:
            score += 20
            notes.append("Bullish MA alignment (Close > EMA20 > EMA50)")
        elif close < ema20 < ema50:
            score -= 20
            notes.append("Bearish MA alignment (Close < EMA20 < EMA50)")
        elif close > ema20:
            score += 8
            notes.append("Above EMA20")
        else:
            score -= 8
            notes.append("Below EMA20")

    if sma200 is not None:
        if close > sma200:
            score += 10
            notes.append("Above SMA200 bull/bear line")
        else:
            score -= 10
            notes.append("Below SMA200 bull/bear line")

    # 2. SuperTrend (-20 to +20)
    st_dir = int(last.get("SUPERTREND_DIR", 1))
    st_val = _safe_float(last.get("SUPERTREND"))
    if st_dir == 1:
        score += 20
        notes.append(f"SuperTrend Bullish (trailing stop {st_val})")
    else:
        score -= 20
        notes.append(f"SuperTrend Bearish (resistance {st_val})")

    # 3. MACD momentum (-20 to +20)
    macd = _safe_float(last.get("MACD"), 3)
    macd_sig = _safe_float(last.get("MACD_SIGNAL"), 3)
    macd_hist = _safe_float(last.get("MACD_HIST"), 3)
    prev_hist = _safe_float(prev.get("MACD_HIST"), 3)
    macd_status = "Neutral"
    if macd is not None and macd_sig is not None and macd_hist is not None:
        if macd > macd_sig and macd_hist > 0:
            score += 15
            macd_status = "Bullish Cross"
            if prev_hist is not None and macd_hist > prev_hist:
                score += 5
                macd_status = "Bullish Expanding"
        elif macd < macd_sig and macd_hist < 0:
            score -= 15
            macd_status = "Bearish Cross"
            if prev_hist is not None and macd_hist < prev_hist:
                score -= 5
                macd_status = "Bearish Expanding"

    # 4. RSI (14) (-15 to +15)
    rsi = _safe_float(last.get("RSI"), 2)
    if rsi is not None:
        if rsi >= 70:
            score -= 10
            notes.append(f"RSI(14)={rsi:.1f} Overbought (>=70)")
        elif rsi <= 30:
            score += 10
            notes.append(f"RSI(14)={rsi:.1f} Oversold (<=30)")
        elif rsi >= 55:
            score += 10
            notes.append(f"RSI(14)={rsi:.1f} Bullish momentum")
        elif rsi <= 45:
            score -= 10
            notes.append(f"RSI(14)={rsi:.1f} Weak momentum")

    # 5. ADX + DI trend strength (-15 to +15)
    adx = _safe_float(last.get("ADX"), 2)
    plus_di = _safe_float(last.get("PLUS_DI"), 2)
    minus_di = _safe_float(last.get("MINUS_DI"), 2)
    if adx is not None and plus_di is not None and minus_di is not None and adx >= 20:
        if plus_di > minus_di:
            score += 15
            notes.append(f"ADX={adx:.1f} (+DI > -DI), strong uptrend")
        else:
            score -= 15
            notes.append(f"ADX={adx:.1f} (-DI > +DI), strong downtrend")

    score = max(-100, min(100, score))
    if score >= 45:
        trend = "Strong Bullish"
    elif score >= 15:
        trend = "Bullish"
    elif score > -15:
        trend = "Neutral"
    elif score > -45:
        trend = "Bearish"
    else:
        trend = "Strong Bearish"

    squeeze = bool(last.get("BB_SQUEEZE", False))
    if squeeze:
        notes.append("Bollinger Squeeze active (volatility compression)")

    td_ba13 = int(last.get("TD_BUY_A13", 0) or 0)
    td_sa13 = int(last.get("TD_SELL_A13", 0) or 0)
    td_bcd = int(last.get("TD_BUY_CD", 0) or 0)
    td_scd = int(last.get("TD_SELL_CD", 0) or 0)
    td_bs = int(last.get("TD_BUY_SETUP", 0) or 0)
    td_ss = int(last.get("TD_SELL_SETUP", 0) or 0)

    td_status = "Neutral"
    if td_ba13 == 13:
        td_status = "Buy A13 衰竭信号"
        notes.append("TD Aggressive 13 底部衰竭信号触发 (A13 Buy)")
    elif td_sa13 == 13:
        td_status = "Sell A13 衰竭信号"
        notes.append("TD Aggressive 13 顶部衰竭信号触发 (A13 Sell)")
    elif td_bcd == 13:
        td_status = "Buy 13 衰竭确认"
        notes.append("TD 标准 Countdown 13 买入确认")
    elif td_scd == 13:
        td_status = "Sell 13 衰竭确认"
        notes.append("TD 标准 Countdown 13 卖出确认")
    elif td_ba13 > 0:
        td_status = f"Buy A13 计数 {td_ba13}/13"
    elif td_sa13 > 0:
        td_status = f"Sell A13 计数 {td_sa13}/13"
    elif td_bs == 9:
        td_status = "Setup 买9 (启动A13计数)"
    elif td_ss == 9:
        td_status = "Setup 卖9 (启动A13计数)"

    atr = _safe_float(last.get("ATR"), 2)
    vol_ratio = _safe_float(last.get("VOL_RATIO"), 2)
    pivots = compute_pivot_levels(df)

    return {
        "symbol": symbol.upper(),
        "as_of": str(ind.index[-1])[:19],
        "close": round(close, 2),
        "change_pct": round(chg_pct, 2),
        "score": score,
        "trend": trend,
        "rsi14": rsi,
        "mfi14": _safe_float(last.get("MFI"), 2),
        "willr14": _safe_float(last.get("WILLR"), 2),
        "macd": macd,
        "macd_signal": macd_sig,
        "macd_hist": macd_hist,
        "macd_status": macd_status,
        "kdj_k": _safe_float(last.get("KDJ_K"), 2),
        "kdj_d": _safe_float(last.get("KDJ_D"), 2),
        "kdj_j": _safe_float(last.get("KDJ_J"), 2),
        "adx14": adx,
        "plus_di": plus_di,
        "minus_di": minus_di,
        "atr14": atr,
        "atr_stop_1_5x": round(close - 1.5 * atr, 2) if atr is not None else None,
        "atr_stop_2x": round(close - 2.0 * atr, 2) if atr is not None else None,
        "supertrend": st_val,
        "supertrend_dir": "Bullish" if st_dir == 1 else "Bearish",
        "td_buy_a13": td_ba13,
        "td_sell_a13": td_sa13,
        "td_buy_cd": td_bcd,
        "td_sell_cd": td_scd,
        "td_status": td_status,
        "bb_upper": _safe_float(last.get("BB_UPPER"), 2),
        "bb_lower": _safe_float(last.get("BB_LOWER"), 2),
        "bb_pos": _safe_float(last.get("BB_POS"), 2),
        "bb_squeeze": squeeze,
        "ema9": _safe_float(last.get("EMA9"), 2),
        "ema20": ema20,
        "ema50": ema50,
        "sma200": sma200,
        "vwap": _safe_float(last.get("VWAP"), 2),
        "vol_ratio": vol_ratio,
        "support_20d": pivots.get("low_20d"),
        "resistance_20d": pivots.get("high_20d"),
        "pivots": pivots,
        "notes": notes,
    }


def compute_price_action(df: pd.DataFrame) -> dict[str, Any]:
    """Compute Price Action supply/demand zones, previous bar PDH/PDL/PDC, and L1/L2/L3 confluence levels."""
    if df is None or len(df) < 2:
        return {}

    ind = compute_indicators(df)
    last = ind.iloc[-1]
    prev = ind.iloc[-2]

    close = float(last["Close"])
    atr = _safe_float(last.get("ATR"), 4) or max(close * 0.015, 0.5)
    piv = compute_pivot_levels(df)

    pdh = round(float(prev["High"]), 2)
    pdl = round(float(prev["Low"]), 2)
    pdc = round(float(prev["Close"]), 2)
    h20 = piv.get("high_20d") or pdh
    l20 = piv.get("low_20d") or pdl
    h60 = piv.get("high_60d") or h20
    l60 = piv.get("low_60d") or l20

    band = round(max(0.35 * atr, (h20 - l20) * 0.05), 2)
    supply_zone = {
        "low": round(h20 - band, 2),
        "high": round(h20, 2),
        "label": "Supply",
    }
    demand_zone = {
        "low": round(l20, 2),
        "high": round(l20 + band, 2),
        "label": "Demand",
    }

    r1 = piv.get("pivot_r1") or h20
    p_mid = piv.get("pivot_p") or _safe_float(last.get("VWAP"), 2) or close
    s1 = piv.get("pivot_s1") or l20
    ema20 = _safe_float(last.get("EMA20"), 2)

    l1_price = round(float(max(r1, ema20 or r1) if close < (ema20 or r1) else r1), 2)
    l2_price = round(float(p_mid), 2)
    l3_price = round(float(min(s1, ema20 or s1) if close > (ema20 or s1) else s1), 2)

    return {
        "pdh": pdh,
        "pdl": pdl,
        "pdc": pdc,
        "h20": round(float(h20), 2),
        "l20": round(float(l20), 2),
        "h60": round(float(h60), 2),
        "l60": round(float(l60), 2),
        "supply_zone": supply_zone,
        "demand_zone": demand_zone,
        "levels": [
            {"id": "L1", "price": l1_price, "label": "L1 阻力位"},
            {"id": "L2", "price": l2_price, "label": "L2 枢轴平衡"},
            {"id": "L3", "price": l3_price, "label": "L3 支撑位"},
        ],
    }


def compute_trade_scenario(
    ind: pd.DataFrame,
    summary: dict[str, Any],
    pa: dict[str, Any],
) -> dict[str, Any]:
    """Compute zero-lookahead forward risk/reward projection scenario."""
    if ind is None or ind.empty:
        return {}
    close = float(ind.iloc[-1]["Close"])
    atr = _safe_float(summary.get("atr14"), 2) or round(max(close * 0.018, 0.5), 2)
    score = int(summary.get("score") or 0)

    if score >= 15:
        bias = "bull"
        direction_label = "偏多"
    elif score <= -15:
        bias = "bear"
        direction_label = "偏空"
    else:
        bias = "neutral"
        direction_label = "震荡"

    confidence = min(88, max(35, int(45 + abs(score) * 0.45)))
    status = "TREND_ACTIVE" if abs(score) >= 45 else "WAITING_SIGNAL"

    if bias == "bear":
        target = round(close - 2.0 * atr, 2)
        stop = round(close + 1.5 * atr, 2)
        alt_target = round(close + 1.8 * atr, 2)
    else:
        target = round(close + 2.2 * atr, 2)
        stop = round(close - 1.5 * atr, 2)
        alt_target = round(close - 1.8 * atr, 2)

    rr_ratio = round(abs(target - close) / max(abs(close - stop), 1e-6), 2)

    return {
        "bias": bias,
        "direction_label": direction_label,
        "confidence": confidence,
        "status": status,
        "entry": round(close, 2),
        "target": target,
        "stop": stop,
        "alt_target": alt_target,
        "atr14": round(float(atr), 2),
        "rr_ratio": rr_ratio,
        "horizon_bars": 6,
    }


def extract_signal_events(ind: pd.DataFrame, is_intraday: bool) -> list[dict[str, Any]]:
    """Scan up to latest 160 bars for historical signal events for the Decision Track."""
    if ind is None or len(ind) < 3:
        return []

    sub = ind.tail(160)
    events: list[dict[str, Any]] = []
    idx_list = list(sub.index)

    for i in range(1, len(sub)):
        row = sub.iloc[i]
        prev = sub.iloc[i - 1]
        ts = idx_list[i]
        t_val: int | str = int(ts.timestamp()) if is_intraday else ts.strftime("%Y-%m-%d")
        t_label = ts.strftime("%m-%d %H:%M" if is_intraday else "%Y-%m-%d")
        price = round(float(row["Close"]), 2)

        # SuperTrend flip
        st_now = row.get("SUPERTREND_DIR")
        st_prev = prev.get("SUPERTREND_DIR")
        if pd.notna(st_now) and pd.notna(st_prev) and int(st_now) != int(st_prev):
            if int(st_now) == 1:
                events.append({
                    "time": t_val, "time_label": t_label, "kind": "supertrend_bull",
                    "label": "ST 翻多", "bias": "bull", "price": price,
                    "detail": f"SuperTrend 翻多 @ {price}",
                })
            else:
                events.append({
                    "time": t_val, "time_label": t_label, "kind": "supertrend_bear",
                    "label": "ST 翻空", "bias": "bear", "price": price,
                    "detail": f"SuperTrend 翻空 @ {price}",
                })

        # MACD cross
        m0, s0 = row.get("MACD"), row.get("MACD_SIGNAL")
        m1, s1 = prev.get("MACD"), prev.get("MACD_SIGNAL")
        if pd.notna(m0) and pd.notna(s0) and pd.notna(m1) and pd.notna(s1):
            if float(m0) > float(s0) and float(m1) <= float(s1):
                events.append({
                    "time": t_val, "time_label": t_label, "kind": "macd_golden",
                    "label": "MACD 金叉", "bias": "bull", "price": price,
                    "detail": f"MACD 金叉 @ {price}",
                })
            elif float(m0) < float(s0) and float(m1) >= float(s1):
                events.append({
                    "time": t_val, "time_label": t_label, "kind": "macd_death",
                    "label": "MACD 死叉", "bias": "bear", "price": price,
                    "detail": f"MACD 死叉 @ {price}",
                })

        # TD Aggressive 13, Standard 13, and Setup 9
        if int(row.get("TD_BUY_A13", 0) or 0) == 13:
            events.append({
                "time": t_val, "time_label": t_label, "kind": "td_a13_buy",
                "label": "A13 买点", "bias": "bull", "price": price,
                "detail": f"TD Aggressive 13 底部衰竭 @ {price}",
            })
        if int(row.get("TD_SELL_A13", 0) or 0) == 13:
            events.append({
                "time": t_val, "time_label": t_label, "kind": "td_a13_sell",
                "label": "A13 卖点", "bias": "bear", "price": price,
                "detail": f"TD Aggressive 13 顶部衰竭 @ {price}",
            })
        if int(row.get("TD_BUY_CD", 0) or 0) == 13:
            events.append({
                "time": t_val, "time_label": t_label, "kind": "td_13_buy",
                "label": "TD 13买", "bias": "bull", "price": price,
                "detail": f"TD 标准 13 买入确认 @ {price}",
            })
        if int(row.get("TD_SELL_CD", 0) or 0) == 13:
            events.append({
                "time": t_val, "time_label": t_label, "kind": "td_13_sell",
                "label": "TD 13卖", "bias": "bear", "price": price,
                "detail": f"TD 标准 13 卖出确认 @ {price}",
            })
        if int(row.get("TD_BUY_SETUP", 0) or 0) == 9:
            events.append({
                "time": t_val, "time_label": t_label, "kind": "td_buy_9",
                "label": "Setup 买9", "bias": "bull", "price": price,
                "detail": f"TD 买入结构 9 @ {price}",
            })
        if int(row.get("TD_SELL_SETUP", 0) or 0) == 9:
            events.append({
                "time": t_val, "time_label": t_label, "kind": "td_sell_9",
                "label": "Setup 卖9", "bias": "bear", "price": price,
                "detail": f"TD 卖出结构 9 @ {price}",
            })

        # Volume surge
        vr = row.get("VOL_RATIO")
        if pd.notna(vr) and float(vr) >= 2.2:
            bias = "bull" if float(row["Close"]) >= float(row["Open"]) else "bear"
            events.append({
                "time": t_val, "time_label": t_label, "kind": "vol_surge",
                "label": f"放量 {float(vr):.1f}x", "bias": bias, "price": price,
                "detail": f"异常放量 {float(vr):.1f}x @ {price}",
            })

        # BB Squeeze start
        sq0 = bool(row.get("BB_SQUEEZE", False))
        sq1 = bool(prev.get("BB_SQUEEZE", False))
        if sq0 and not sq1:
            events.append({
                "time": t_val, "time_label": t_label, "kind": "bb_squeeze_start",
                "label": "波动率收口", "bias": "neutral", "price": price,
                "detail": f"布林带收口进入 Keltner @ {price}",
            })

    return events[-40:]


def compute_factor_agents(
    primary_ind: pd.DataFrame,
    tf_summaries: dict[str, dict[str, Any]],
    pa: dict[str, Any],
) -> list[dict[str, Any]]:
    """Compute 4 structured sub-agent factor scorecards for the right HUD."""
    if primary_ind is None or primary_ind.empty:
        return []

    last = primary_ind.iloc[-1]
    close = float(last["Close"])

    def _bias_meta(score_val: float) -> tuple[str, str, int]:
        conf = min(92, max(30, int(50 + abs(score_val) * 0.42)))
        if score_val >= 15:
            return "bull", f"偏多 {conf}%", conf
        if score_val <= -15:
            return "bear", f"偏空 {conf}%", conf
        return "neutral", f"中性 {conf}%", conf

    # 1. macro-trend
    d1 = tf_summaries.get("1d") or next(iter(tf_summaries.values()), {})
    sma200 = d1.get("sma200")
    ema50 = d1.get("ema50")
    ema_fast_avg = float(
        np.mean([float(last.get(f"EMA{s}", close)) for s in (3, 5, 8, 10, 12, 15)])
    )
    ema_slow_avg = float(
        np.mean([float(last.get(f"EMA{s}", close)) for s in (30, 35, 40, 45, 50, 60)])
    )
    gmma_bull = ema_fast_avg > ema_slow_avg
    macro_score = 0
    if sma200 is not None:
        macro_score += 35 if close > sma200 else -35
    macro_score += 30 if gmma_bull else -30
    h60 = pa.get("h60") or close
    l60 = pa.get("l60") or close
    pos_60 = int(round((close - l60) / max(h60 - l60, 1e-6) * 100))
    m_bias, m_label, m_conf = _bias_meta(macro_score)
    macro_summary = (
        f"GMMA {'多头扩散' if gmma_bull else '空头排列'}；"
        f"1D 200MA={sma200 or '-'}（现价{'上方' if sma200 and close > sma200 else '下方'}）；"
        f"近60Bar区间 {l60}–{h60} (位阶 {pos_60}%)。"
    )

    # 2. mtf-confluence
    tf_parts = []
    tf_scores = []
    for tf in ("1d", "4h", "1h", "15m"):
        if tf in tf_summaries:
            sc = int(tf_summaries[tf].get("score", 0))
            tf_scores.append(sc)
            tag = "多" if sc >= 15 else "空" if sc <= -15 else "平"
            tf_parts.append(f"{tf.upper()}({tag}{sc:+d})")
    avg_tf = float(np.mean(tf_scores)) if tf_scores else 0.0
    c_bias, c_label, c_conf = _bias_meta(avg_tf)
    confl_summary = (
        f"共振序列: {' · '.join(tf_parts) or '-'}；"
        f"L1阻力 {pa.get('levels', [{}])[0].get('price', '-')} / "
        f"L3支撑 {pa.get('levels', [{}, {}, {}])[2].get('price', '-')}。"
    )

    # 3. momentum-flow
    rsi = d1.get("rsi14") or _safe_float(last.get("RSI"), 1) or 50.0
    kdj_j = d1.get("kdj_j") or _safe_float(last.get("KDJ_J"), 1) or 50.0
    vol_ratio = d1.get("vol_ratio") or _safe_float(last.get("VOL_RATIO"), 2) or 1.0
    macd_st = d1.get("macd_status", "Neutral")
    mom_score = 0
    if "Bullish" in macd_st:
        mom_score += 30
    elif "Bearish" in macd_st:
        mom_score -= 30
    if rsi >= 55:
        mom_score += 25
    elif rsi <= 45:
        mom_score -= 25
    if kdj_j >= 80:
        mom_score += 10
    elif kdj_j <= 20:
        mom_score -= 10
    mo_bias, mo_label, mo_conf = _bias_meta(mom_score)
    mom_summary = (
        f"MACD={macd_st}；RSI(14)={rsi}；KDJ_J={kdj_j}；量比={vol_ratio}x。"
    )

    # 4. volatility-pa
    st_dir = d1.get("supertrend_dir", "Bullish")
    squeeze = bool(d1.get("bb_squeeze", False))
    sup = pa.get("supply_zone") or {}
    dem = pa.get("demand_zone") or {}
    pa_score = 35 if st_dir == "Bullish" else -35
    if close <= float(dem.get("high", 0)):
        pa_score += 20
    elif close >= float(sup.get("low", 1e12)):
        pa_score -= 20

    recent3 = primary_ind.tail(3)
    td_buy_hit = bool((recent3.get("TD_BUY_A13", pd.Series(dtype=int)) == 13).any() or (recent3.get("TD_BUY_CD", pd.Series(dtype=int)) == 13).any())
    td_sell_hit = bool((recent3.get("TD_SELL_A13", pd.Series(dtype=int)) == 13).any() or (recent3.get("TD_SELL_CD", pd.Series(dtype=int)) == 13).any())
    td_tag = d1.get("td_status", "Neutral")
    if td_buy_hit:
        pa_score += 25
        td_tag = "近期触发 A13/13 买点"
    elif td_sell_hit:
        pa_score -= 25
        td_tag = "近期触发 A13/13 卖点"

    v_bias, v_label, v_conf = _bias_meta(pa_score)
    pa_summary = (
        f"SuperTrend={st_dir} ({d1.get('supertrend', '-')})；TD={td_tag}；"
        f"需求区 {dem.get('low', '-')}–{dem.get('high', '-')} / 供给区 {sup.get('low', '-')}–{sup.get('high', '-')}；"
        f"布林收口={'是' if squeeze else '否'}。"
    )

    return [
        {"id": "macro-trend", "title": "大周期结构 (GMMA/200MA)", "bias": m_bias, "bias_label": m_label, "confidence": m_conf, "summary": macro_summary},
        {"id": "mtf-confluence", "title": "多周期共振 (MTF)", "bias": c_bias, "bias_label": c_label, "confidence": c_conf, "summary": confl_summary},
        {"id": "momentum-flow", "title": "动量与量能 (MACD/KDJ)", "bias": mo_bias, "bias_label": mo_label, "confidence": mo_conf, "summary": mom_summary},
        {"id": "volatility-pa", "title": "波动与价格行为 (ST/PA)", "bias": v_bias, "bias_label": v_label, "confidence": v_conf, "summary": pa_summary},
    ]

