import json
import os
from pathlib import Path
from datetime import datetime, timezone

import pandas as pd
import requests

BINANCE = "https://fapi.binance.com"
ONESIGNAL = "https://api.onesignal.com/notifications"
APP_ID = os.environ["ONESIGNAL_APP_ID"]
REST_KEY = os.environ["ONESIGNAL_REST_API_KEY"]
STATE_FILE = Path("signal_state.json")
TIMEOUT = 15

def get(path, params=None):
    response = requests.get(BINANCE + path, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()

def top_symbols(limit=10):
    info, tickers = get("/fapi/v1/exchangeInfo"), get("/fapi/v1/ticker/24hr")
    valid = {
        x["symbol"] for x in info["symbols"]
        if x.get("status") == "TRADING"
        and x.get("contractType") == "PERPETUAL"
        and x.get("quoteAsset") == "USDT"
    }
    rows = [x for x in tickers if x["symbol"] in valid]
    rows.sort(key=lambda x: float(x.get("quoteVolume", 0)), reverse=True)
    return rows[:limit]

def candles(symbol, interval):
    raw = get("/fapi/v1/klines", {"symbol": symbol, "interval": interval, "limit": 260})
    cols = ["open_time","open","high","low","close","volume","close_time",
            "quote_volume","trades","taker_base","taker_quote","ignore"]
    df = pd.DataFrame(raw, columns=cols)
    for col in ["open","high","low","close","volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    # Exclude the currently forming candle.
    return df.iloc[:-1].reset_index(drop=True)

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
    tr = pd.concat([d["high"]-d["low"], (d["high"]-prev).abs(),
                    (d["low"]-prev).abs()], axis=1).max(axis=1)
    d["atr"] = tr.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    d["vol_avg"] = d["volume"].rolling(20).mean()
    return d

def analyze(symbol):
    h4 = indicators(candles(symbol, "4h")).iloc[-1]
    h1 = indicators(candles(symbol, "1h")).iloc[-1]
    m15_df = indicators(candles(symbol, "15m"))
    m15 = m15_df.iloc[-1]
    price = float(m15["close"])
    atr = float(m15["atr"]) if pd.notna(m15["atr"]) else price * 0.005
    bullish = (h4.ema20 > h4.ema50 and h4.close > h4.ema200
               and h1.ema20 > h1.ema50 and h1.close > h1.ema200)
    bearish = (h4.ema20 < h4.ema50 and h4.close < h4.ema200
               and h1.ema20 < h1.ema50 and h1.close < h1.ema200)
    vol_ok = pd.notna(m15.vol_avg) and m15.volume > m15.vol_avg
    long_ok = bullish and 50 <= m15.rsi <= 68 and m15.macd_hist > 0 and vol_ok
    short_ok = bearish and 32 <= m15.rsi <= 50 and m15.macd_hist < 0 and vol_ok
    candle_time = int(m15_df.iloc[-1]["open_time"])
    if long_ok:
        return {"symbol": symbol, "side": "LONG", "entry": price,
                "sl": price - 1.5*atr, "tp": price + 3*atr, "candle": candle_time,
                "rsi": float(m15.rsi)}
    if short_ok:
        return {"symbol": symbol, "side": "SHORT", "entry": price,
                "sl": price + 1.5*atr, "tp": price - 3*atr, "candle": candle_time,
                "rsi": float(m15.rsi)}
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
        "Research alert only; verify before trading."
    )
    payload = {
        "app_id": APP_ID,
        "included_segments": ["Subscribed Users"],
        "headings": {"en": title},
        "contents": {"en": body},
        "url": "https://fahimjoyia9.github.io/tradepilot-ai/"
    }
    r = requests.post(
        ONESIGNAL, json=payload, timeout=TIMEOUT,
        headers={"Authorization": f"key {REST_KEY}", "Content-Type": "application/json"}
    )
    r.raise_for_status()
    result = r.json()
    if not result.get("id"):
        raise RuntimeError(f"OneSignal did not create notification: {result}")
    print(f"Notification sent: {title}; id={result['id']}")

def main():
    state = load_state()
    now = datetime.now(timezone.utc).isoformat()
    alerts = 0
    for ticker in top_symbols(10):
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
            print(f"{symbol}: scan/send error: {exc}")
    state["_last_run_utc"] = now
    STATE_FILE.write_text(json.dumps(state, indent=2))
    print(f"Scan complete. New alerts sent: {alerts}")

if __name__ == "__main__":
    main()
