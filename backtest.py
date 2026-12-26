import time

import pandas as pd
import requests

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT",
           "DOGEUSDT", "NEARUSDT", "HYPEUSDT", "ZECUSDT"]
DAYS = 540                # first 2/3 to choose a method, last 1/3 to test it
COST_PER_SIDE = 0.0008    # fee 0.06% + slippage 0.02%
STOP_ATR = 2.0
MINUTES = {"1H": 60, "4H": 240}
DAY_MS = 86_400_000


def history(symbol, interval, days):
    end = int(time.time() * 1000)
    start = end - days * DAY_MS
    rows = {}
    while end > start:
        r = requests.get("https://api.bitget.com/api/v2/mix/market/history-candles", params={
            "symbol": symbol, "productType": "USDT-FUTURES",
            "granularity": interval, "endTime": str(end), "limit": "200"}, timeout=20)
        r.raise_for_status()
        batch = r.json().get("data") or []
        if not batch:
            break
        for c in batch:
            rows[int(c[0])] = c
        oldest = min(int(c[0]) for c in batch)
        if oldest >= end:
            break
        end = oldest
        time.sleep(0.1)
    cols = ["open_time", "open", "high", "low", "close", "volume", "quote_volume"]
    df = pd.DataFrame([rows[k] for k in sorted(rows)], columns=cols)
    df = df.apply(pd.to_numeric, errors="coerce").dropna()
    df["close_time"] = df["open_time"] + MINUTES[interval] * 60_000
    return df[df["close_time"] <= time.time() * 1000].reset_index(drop=True)


def wilder(s, n=14):
    return s.ewm(alpha=1 / n, min_periods=n, adjust=False).mean()


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def daily(df):
    g = df.groupby(df.open_time // DAY_MS)
    d = pd.DataFrame({"high": g.high.max(), "low": g.low.min(), "close": g.close.last()})
    d["day_end"] = (d.index + 1) * DAY_MS
    d["pivot"] = (d.high + d.low + d.close) / 3
    fast, slow = ema(d.close, 20), ema(d.close, 50)
    d["daily_trend"] = (fast > slow).astype(int) - (fast < slow).astype(int)
    return d.reset_index(drop=True)


def prepare(df, higher=None):
    """Adds long/short vote counts (0-10) and the higher-timeframe trend."""
    d = df.copy()
    c, h, l = d.close, d.high, d.low
    prev = c.shift(1)
    d["atr"] = wilder(pd.concat([h - l, (h - prev).abs(), (l - prev).abs()], axis=1).max(axis=1))
    ema20, ema50, ema200 = ema(c, 20), ema(c, 50), ema(c, 200)
    diff = c.diff()
    rsi = 100 - 100 / (1 + wilder(diff.clip(lower=0)) / wilder(-diff.clip(upper=0)))
    macd = ema(c, 12) - ema(c, 26)
    hist = macd - ema(macd, 9)
    mid = c.rolling(20).mean()
    band = 2 * c.rolling(20).std()
    up, down = h.diff(), -l.diff()
    plus = wilder(up.where((up > down) & (up > 0), 0.0)) / d.atr * 100
    minus = wilder(down.where((down > up) & (down > 0), 0.0)) / d.atr * 100
    adx = wilder(100 * (plus - minus).abs() / (plus + minus))
    lowest, highest = l.rolling(14).min(), h.rolling(14).max()
    k = (100 * (c - lowest) / (highest - lowest)).rolling(3).mean()
    obv = (diff.apply(lambda x: (x > 0) - (x < 0)) * d.volume).cumsum()

    # Supertrend (10, 3)
    mid_hl, a = (h + l) / 2, d.atr
    upper, lower = (mid_hl + 3 * a).to_numpy(copy=True), (mid_hl - 3 * a).to_numpy(copy=True)
    close, direction = c.to_numpy(), [1] * len(d)
    for i in range(1, len(d)):
        if close[i - 1] <= upper[i - 1]:
            upper[i] = min(upper[i], upper[i - 1])
        if close[i - 1] >= lower[i - 1]:
            lower[i] = max(lower[i], lower[i - 1])
        direction[i] = 1 if close[i] > upper[i - 1] else -1 if close[i] < lower[i - 1] else direction[i - 1]
    st = pd.Series(direction, index=d.index)

    days = daily(d)
    # pivot of the previous finished day
    d["pivot"] = pd.merge_asof(d[["open_time"]], days[["day_end", "pivot"]],
                               left_on="open_time", right_on="day_end")["pivot"].to_numpy()
    longs = [ema20 > ema50, c > ema200, rsi.between(50, 70), hist > 0,
             (c > mid) & (c < mid + band), c > d["pivot"], (adx > 20) & (plus > minus),
             st == 1, k > k.shift(1), obv > ema(obv, 20)]
    shorts = [ema20 < ema50, c < ema200, rsi.between(30, 50), hist < 0,
              (c < mid) & (c > mid - band), c < d["pivot"], (adx > 20) & (minus > plus),
              st == -1, k < k.shift(1), obv < ema(obv, 20)]
    d["long"] = sum(x.astype(int) for x in longs)
    d["short"] = sum(x.astype(int) for x in shorts)

    if higher is None:  # 4H entries use the daily trend
        t = days[["day_end", "daily_trend"]].rename(columns={"day_end": "t_time", "daily_trend": "trend"})
    else:               # 1H entries use the 4H trend
        fast, slow = ema(higher.close, 50), ema(higher.close, 200)
        t = pd.DataFrame({"t_time": higher.close_time,
                          "trend": (fast > slow).astype(int) - (fast < slow).astype(int)})
    d["trend"] = pd.merge_asof(d[["close_time"]], t, left_on="close_time",
                               right_on="t_time")["trend"].to_numpy()
    return d


def simulate(d, score, rr):
    long_ok = ((d["long"] >= score) & (d.trend == 1)).to_numpy()
    short_ok = ((d["short"] >= score) & (d.trend == -1)).to_numpy()
    o, h, l = d.open.to_numpy(), d.high.to_numpy(), d.low.to_numpy()
    atr, t = d.atr.to_numpy(), d.close_time.to_numpy()
    trades, i = [], 200
    while i < len(d) - 1:
        # act only when the signal first appears
        s = 1 if long_ok[i] and not long_ok[i - 1] else -1 if short_ok[i] and not short_ok[i - 1] else 0
        if s == 0 or not atr[i] > 0:
            i += 1
            continue
        entry = o[i + 1]
        risk = STOP_ATR * atr[i]
        sl, tp = entry - s * risk, entry + s * rr * risk
        result, j = None, i + 1
        while j < len(d):
            if (l[j] <= sl) if s == 1 else (h[j] >= sl):
                result = -1.0
            elif (h[j] >= tp) if s == 1 else (l[j] <= tp):
                result = float(rr)
            if result is not None:
                break
            j += 1
        if result is None:
            break
        net = result - 2 * COST_PER_SIDE * entry / risk
        trades.append({"start": t[i], "exit": t[j], "net": net})
        i = max(j, i + 1)
    return trades


def line(x):
    if x.empty:
        return "trades=0"
    return (f"trades={len(x):4} win={100 * (x.net > 0).mean():4.1f}% "
            f"avg={x.net.mean():+.3f}R total={x.net.sum():+.0f}R")


def main():
    data = {"1H": [], "4H": []}
    for symbol in SYMBOLS:
        try:
            h4 = history(symbol, "4H", DAYS)
            h1 = history(symbol, "1H", DAYS)
            data["1H"].append(prepare(h1, h4))
            data["4H"].append(prepare(h4))
            print(f"{symbol}: {len(h1)} 1H candles")
        except Exception as exc:
            print(f"{symbol}: error: {exc}")
    split = int(time.time() * 1000) - DAYS // 3 * DAY_MS
    results = []
    print("\n===== CHOOSING PERIOD (older data) =====")
    for tf, frames in data.items():
        for score in (6, 7, 8, 9):
            for rr in (2, 3):
                x = pd.DataFrame([t for d in frames for t in simulate(d, score, rr)],
                                 columns=["start", "exit", "net"])
                train, test = x[x.exit < split], x[x.start >= split]
                name = f"{tf} score>={score} target={rr}R"
                print(f"{name:24} {line(train)}")
                if len(train) >= 100:
                    results.append((train.net.mean(), name, test))
    if not results:
        print("Not enough trades to choose a method.")
        return
    best, name, test = max(results, key=lambda r: r[0])
    print(f"\n===== CHOSEN: {name} =====")
    print(f"Unseen last {DAYS // 3} days: {line(test)}")
    passed = best > 0 and len(test) >= 50 and test.net.mean() > 0
    print("RESULT:", "PASSED (next: paper trading)" if passed else "FAILED (do not trade)")


if __name__ == "__main__":
    main()
