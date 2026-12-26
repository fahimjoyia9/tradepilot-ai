import json
import os
from pathlib import Path
from datetime import datetime, timezone

import pandas as pd
import requests

BITGET = "https://api.bitget.com"
ONESIGNAL = "https://api.onesignal.com/notifications"
APP_ID = os.environ["ONESIGNAL_APP_ID"]
REST_KEY = os.environ["ONESIGNAL_REST_API_KEY"]
STATE_FILE = Path("signal_state.json")
TIMEOUT = 20
PRODUCT_TYPE = "USDT-FUTURES"

# Liquidity filter: only contracts with at least 10 million USDT
# of 24-hour quote turnover are eligible. Then scan the top 50.
MIN_24H_QUOTE_VOLUME_USDT = 10_000_000
MAX_PAIRS = 50


def get(path, params=None):
    response = requests.get(BITGET + path, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    if payload.get("code") != "00000":
        raise RuntimeError(f"Bitget API error: {payload}")
    return payload.get("data", [])


def top_symbols(limit=MAX_PAIRS):
    tickers = get("/api/v2/mix/market/tickers", {"productType": PRODUCT_TYPE})
    eligible = []
    for row in tickers:
        symbol = row.get("symbol", "")
        try:
            quote_volume = float(row.get("quoteVolume", 0) or 0)
        except (TypeError, ValueError):
            continue
        if symbol.endswith("USDT") and quote_volume >= MIN_24H_QUOTE_VOLUME_USDT:
            row["_quote_volume_num"] = quote_volume
            eligible.append(row)

    eligible.sort(key=lambda row: row["_quote_volume_num"], reverse=True)
    chosen = eligible[:limit]
    if not chosen:
        raise RuntimeError(
            "No USDT-FUTURES contracts passed the 24h quote-volume filter "
            f"of {MIN_24H_QUOTE_VOLUME_USDT:,} USDT."
        )

    print(
        f"Liquidity filter: 24h quote volume >= "
        f"{MIN_24H_QUOTE_VOLUME_USDT:,} USDT"
    )
    print(f"Eligible contracts: {len(eligible)}; scanning: {len(chosen)}")
    print("Top symbols by 24h quote volume: " + ", ".join(x["symbol"] for x in chosen))
    return chosen


def candles(symbol, interval):
    raw = get(
        "/api/v2/mix/market/candles",
        {
            "symbol": symbol,
            "productType": PRODUCT_TYPE,
            "granularity": interval,
            "limit": "1000",
        },
    )
    if not raw:
        raise RuntimeError(f"No {interval} candles returned for {symbol}")
    cols = ["open_time", "open", "high", "low", "close", "volume", "quote_volume"]
    df = pd.DataFrame(raw, columns=cols)
    for col in ["open", "high", "low", "close", "volume", "quote_volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["open_time"] = pd.to_numeric(df["open_time"], errors="coerce")
    df = df.sort_values("open_time")
    # Exclude the currently forming candle.
    return df.iloc[:-1].dropna(subset=["open", "high", "low", "close"]).reset_index(drop=True)
def indicators(df):
    d = df.copy()
    close = d["close"]
    d["ema20"] = close.ewm(span=20, adjust=False).mean()
    d["ema50"] = close.ewm(span=50, adjust=False).mean()
    d["ema200"] = close.ewm(span=200, adjust=False).mean()

    delta = close.diff()
    gain, loss = delta.clip(lower=0), -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    d["rsi"] = (100 - 100 / (1 + rs)).fillna(50)

    macd = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    d["macd_hist"] = macd - macd.ewm(span=9, adjust=False).mean()

    prev = close.shift(1)
    tr = pd.concat(
        [d["high"] - d["low"], (d["high"] - prev).abs(), (d["low"] - prev).abs()],
        axis=1,
    ).max(axis=1)
    d["atr"] = tr.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    d["vol_avg"] = d["volume"].rolling(20).mean()
    return d


def analyze(symbol):
    h4_df = indicators(candles(symbol, "4H"))
    h1_df = indicators(candles(symbol, "1H"))
    m15_df = indicators(candles(symbol, "15m"))
    if min(len(h4_df), len(h1_df), len(m15_df)) < 205:
        raise RuntimeError(f"Not enough closed candles for indicators: {symbol}")

    h4 = h4_df.iloc[-1]
    h1 = h1_df.iloc[-1]
    m15 = m15_df.iloc[-1]
    price = float(m15["close"])
    atr = float(m15["atr"]) if pd.notna(m15["atr"]) else price * 0.005

    bullish = (
        h4.ema20 > h4.ema50 and h4.close > h4.ema200
        and h1.ema20 > h1.ema50 and h1.close > h1.ema200
    )
    bearish = (
        h4.ema20 < h4.ema50 and h4.close < h4.ema200
        and h1.ema20 < h1.ema50 and h1.close < h1.ema200
    )
    vol_ok = pd.notna(m15.vol_avg) and m15.volume > m15.vol_avg
    long_ok = bullish and 50 <= m15.rsi <= 68 and m15.macd_hist > 0 and vol_ok
    short_ok = bearish and 32 <= m15.rsi <= 50 and m15.macd_hist < 0 and vol_ok
    candle_time = int(m15_df.iloc[-1]["open_time"])

    if long_ok:
        return {
            "symbol": symbol, "side": "LONG", "entry": price,
            "sl": price - 1.5 * atr, "tp": price + 3 * atr,
            "candle": candle_time, "rsi": float(m15.rsi),
        }
    if short_ok:
        return {
            "symbol": symbol, "side": "SHORT", "entry": price,
            "sl": price + 1.5 * atr, "tp": price - 3 * atr,
            "candle": candle_time, "rsi": float(m15.rsi),
        }
    return None


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            pass
    return {}


def send_push(signal):
    side = signal["side"]
    symbol = signal["symbol"]
    title = f"TradePilot AI: {side} {symbol}"
    body = (
        f"Entry ref: {signal['entry']:.8g} | Stop: {signal['sl']:.8g} | "
        f"Target: {signal['tp']:.8g} | 15M RSI: {signal['rsi']:.1f}. "
        "Bitget market data; research alert only; verify before trading."
    )
    payload = {
        "app_id": APP_ID,
        "included_segments": ["Subscribed Users"],
        "headings": {"en": title},
        "contents": {"en": body},
        "url": "https://fahimjoyia9.github.io/tradepilot-ai/",
    }
    response = requests.post(
        ONESIGNAL,
        json=payload,
        timeout=TIMEOUT,
        headers={
            "Authorization": f"key {REST_KEY}",
            "Content-Type": "application/json",
        },
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("id"):
        raise RuntimeError(f"OneSignal did not create notification: {result}")
    print(f"Notification sent: {title}; id={result['id']}")


def main():
        send_push({"symbol": "TEST", "side": "LONG", "entry": 1, "sl": 1, "tp": 1, "rsi": 50})
    state = load_state()
    now = datetime.now(timezone.utc).isoformat()
    alerts = 0
    errors = 0
    symbols = top_symbols(MAX_PAIRS)

    for ticker in symbols:
        symbol = ticker["symbol"]
        try:
            signal = analyze(symbol)
            if not signal:
                print(f"{symbol}: NO TRADE")
                continue

            key = f"{symbol}:{signal['side']}"
            stamp = str(signal["candle"])
            if state.get(key) == stamp:
                print(f"{symbol}: duplicate candle alert skipped")
                continue

            send_push(signal)
            state[key] = stamp
            alerts += 1
        except Exception as exc:
            errors += 1
            print(f"{symbol}: scan/send error: {exc}")

    state["_last_run_utc"] = now
    STATE_FILE.write_text(json.dumps(state, indent=2))
    print(f"Scan complete. New alerts sent: {alerts}; symbol errors: {errors}")


if __name__ == "__main__":
    main()
