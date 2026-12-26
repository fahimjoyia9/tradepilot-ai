import os
import time

import pandas as pd

# signal_notifier reads these on import; a backtest sends nothing.
os.environ.setdefault("ONESIGNAL_APP_ID", "unused")
os.environ.setdefault("ONESIGNAL_REST_API_KEY", "unused")
from signal_notifier import PRODUCT_TYPE, get, indicators

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT",
           "DOGEUSDT", "NEARUSDT", "HYPEUSDT", "ZECUSDT"]
DAYS = 180
COST_PER_SIDE = 0.0008  # fee 0.06% + slippage 0.02%
MINUTES = {"15m": 15, "1H": 60, "4H": 240}
DAY_MS = 86_400_000


def history(symbol, interval, days):
    end = int(time.time() * 1000)
    start = end - days * DAY_MS
    rows = {}
    while end > start:
        batch = get("/api/v2/mix/market/history-candles", {
            "symbol": symbol, "productType": PRODUCT_TYPE,
            "granularity": interval, "endTime": str(end), "limit": "200"})
        if not batch:
            break
        for r in batch:
            rows[int(r[0])] = r
        oldest = min(int(r[0]) for r in batch)
        if oldest >= end:
            break
        end = oldest
        time.sleep(0.1)
    cols = ["open_time", "open", "high", "low", "close", "volume", "quote_volume"]
    df = pd.DataFrame([rows[k] for k in sorted(rows)], columns=cols)
    df = df.apply(pd.to_numeric, errors="coerce").dropna().reset_index(drop=True)
    df["close_time"] = df["open_time"] + MINUTES[interval] * 60_000
    return df[df["close_time"] <= time.time() * 1000].reset_index(drop=True)


def trend(df, name):
    d = indicators(df)
    d[name] = 0
    d.loc[(d.ema20 > d.ema50) & (d.close > d.ema200), name] = 1
    d.loc[(d.ema20 < d.ema50) & (d.close < d.ema200), name] = -1
    d.loc[d.index < 200, name] = 0  # warm-up
    return d[["close_time", name]]


def simulate(symbol, m15, h1, h4):
    d = indicators(m15)
    # Only higher-timeframe candles already closed at that moment are used.
    d = pd.merge_asof(d, trend(h1, "t1"), on="close_time")
    d = pd.merge_asof(d, trend(h4, "t4"), on="close_time")
    vol_ok = d.volume > d.vol_avg
    long_ok = (d.t1 == 1) & (d.t4 == 1) & d.rsi.between(50, 68) & (d.macd_hist > 0) & vol_ok
    short_ok = (d.t1 == -1) & (d.t4 == -1) & d.rsi.between(32, 50) & (d.macd_hist < 0) & vol_ok
    side = (long_ok.astype(int) - short_ok.astype(int)).to_numpy()
    o, h, l = d.open.to_numpy(), d.high.to_numpy(), d.low.to_numpy()
    atr, t = d.atr.to_numpy(), d.close_time.to_numpy()

    trades, i = [], 200
    while i < len(d) - 1:
        s = side[i]
        if s == 0 or not atr[i] > 0:
            i += 1
            continue
        entry = o[i + 1]  # next candle open, as a real user would get
        risk = 1.5 * atr[i]
        sl, tp = entry - s * risk, entry + s * 2 * risk
        j, result = i + 1, None
        while j < len(d):
            hit_sl = l[j] <= sl if s == 1 else h[j] >= sl
            hit_tp = h[j] >= tp if s == 1 else l[j] <= tp
            if hit_sl:  # both in one candle counts as a loss
                result = -1.0
            elif hit_tp:
                result = 2.0
            if result is not None:
                break
            j += 1
        if result is None:
            break  # still open at end of data
        cost = 2 * COST_PER_SIDE * entry / risk
        trades.append({"symbol": symbol, "side": "LONG" if s == 1 else "SHORT",
                       "exit": t[j], "gross": result, "net": result - cost})
        i = max(j, i + 1)  # one open trade per coin
    return trades


def report(name, x):
    if x.empty:
        print(f"{name:10} no trades")
        return
    print(f"{name:10} trades={len(x):4}  win={100 * (x.gross > 0).mean():5.1f}%  "
          f"avg={x.net.mean():+.3f}R  total={x.net.sum():+8.1f}R")


def main():
    trades = []
    for symbol in SYMBOLS:
        try:
            found = simulate(symbol, history(symbol, "15m", DAYS),
                             history(symbol, "1H", DAYS + 30),
                             history(symbol, "4H", DAYS + 120))
            trades += found
            print(f"{symbol}: {len(found)} trades")
        except Exception as exc:
            print(f"{symbol}: error: {exc}")
    if not trades:
        print("No trades to report.")
        return
    x = pd.DataFrame(trades).sort_values("exit")
    print(f"\n===== LAST {DAYS} DAYS, AFTER FEES =====")
    for symbol in SYMBOLS:
        report(symbol, x[x.symbol == symbol])
    for side in ["LONG", "SHORT"]:
        report(side, x[x.side == side])
    report("ALL", x)
    equity = x.net.cumsum()
    drawdown = (equity.cummax().clip(lower=0) - equity).max()
    print(f"Max drawdown: {drawdown:.1f}R")
    print(f"Before fees: avg={x.gross.mean():+.3f}R")


if __name__ == "__main__":
    main()
