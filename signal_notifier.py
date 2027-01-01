"""DEMO alerts for the method that passed the backtest: 4H, 9/10 indicators, 3R target."""
import json
import os
import time
from pathlib import Path

import requests

from backtest import COST_PER_SIDE, STOP_ATR, SYMBOLS, history, prepare

APP_ID = os.environ["ONESIGNAL_APP_ID"]
REST_KEY = os.environ["ONESIGNAL_REST_API_KEY"]
STATE_FILE = Path("signal_state.json")

SCORE, TARGET_R = 9, 3
CAPITAL = 300.0
RISK_PCT = 0.01          # lose at most about 1% ($3) on one trade
LEVERAGE = 10
MAX_STOP = 0.07            # 10x liquidates near 9-10% against you; keep the stop well before it
MAX_OPEN = 3             # coins move together, so limit open trades
MAX_AGE_MIN = 90         # ignore a signal if its candle closed long ago


def push(title, body):
    r = requests.post("https://api.onesignal.com/notifications", timeout=20,
                      headers={"Authorization": f"key {REST_KEY}"},
                      json={"app_id": APP_ID, "included_segments": ["Total Users"],
                            "headings": {"en": title}, "contents": {"en": body},
                            "web_push_topic": f"tp-{time.time_ns()}",  # unique, so alerts stack
                            "url": "https://fahimjoyia9.github.io/tradepilot-ai/"})
    r.raise_for_status()
    if not r.json().get("id"):
        raise RuntimeError(f"OneSignal: {r.json()}")
    print("Sent:", title)


def book_imbalance(symbol):
    """Order book pressure from -1 (sellers) to +1 (buyers). Recorded only, never filters signals."""
    try:
        r = requests.get("https://api.bitget.com/api/v2/mix/market/merge-depth",
                         params={"symbol": symbol, "productType": "usdt-futures", "limit": "50"},
                         timeout=10)
        r.raise_for_status()
        d = r.json()["data"]
        bid = sum(float(q) for _, q in d["bids"])
        ask = sum(float(q) for _, q in d["asks"])
        return round((bid - ask) / (bid + ask), 3)
    except Exception as exc:
        print(f"{symbol}: order book error: {exc}")
        return None


def check_exit(trade, d):
    """Returns the result in R if the stop or target was touched, else None."""
    s = trade["side"]
    for c in d[d.open_time >= trade["opened"]].itertuples():
        if (c.low <= trade["sl"]) if s == 1 else (c.high >= trade["sl"]):
            return -1.0
        if (c.high >= trade["tp"]) if s == 1 else (c.low <= trade["tp"]):
            return float(TARGET_R)
    return None


def main():
    try:
        state = json.loads(STATE_FILE.read_text())
    except Exception:
        state = {}
    open_trades = state.setdefault("open", {})
    results = state.setdefault("results", [])
    seen = state.setdefault("seen", {})
    warned = state.setdefault("warned", {})
    errors = 0

    for symbol in SYMBOLS:
        try:
            d = prepare(history(symbol, "4H", 300))
            last, before = d.iloc[-1], d.iloc[-2]
            state.setdefault("market", {})[symbol] = {
                "close": float(last.close), "long": int(last["long"]), "short": int(last["short"]),
                "trend": 0 if last.trend != last.trend else int(last.trend)}

            trade = open_trades.get(symbol)
            gross = check_exit(trade, d) if trade else None
            if gross is not None:
                cost = 2 * COST_PER_SIDE * trade["entry"] / abs(trade["entry"] - trade["sl"])
                results.append({"symbol": symbol, "side": trade["side"], "imb": trade.get("imb"),
                                "r": round(gross - cost, 3)})
                del open_trades[symbol]
                total = sum(x["r"] for x in results)
                push(f"DEMO closed: {symbol} {'WIN' if gross > 0 else 'LOSS'}",
                     f"This trade {gross - cost:+.2f}R. Total {total:+.2f}R in {len(results)} trades.")

            def side_of(row):
                if row["long"] >= SCORE and row.trend == 1:
                    return 1
                if row["short"] >= SCORE and row.trend == -1:
                    return -1
                return 0

            s = side_of(last)
            age = (time.time() * 1000 - last.close_time) / 60_000

            # 9+ score AGAINST the daily trend: information only, never tracked as a trade
            def against(row):
                if row["long"] >= SCORE and row.trend == -1:
                    return "LONG", int(row["long"]), "DOWN"
                if row["short"] >= SCORE and row.trend == 1:
                    return "SHORT", int(row["short"]), "UP"
                return None

            warn, prev = against(last), against(before)
            if (warn and (not prev or prev[0] != warn[0]) and age <= MAX_AGE_MIN
                    and warned.get(symbol) != int(last.open_time)):
                d_ = 1 if warn[0] == "LONG" else -1
                price, gap = float(last.close), STOP_ATR * float(last.atr)
                push(f"WARNING {symbol}: {warn[0]} score {warn[1]}/10",
                     f"{symbol} daily trend is {warn[2]}, against this {warn[0]}. UNTESTED. "
                     f"Entry {price:.6g} | Stop {price - d_ * gap:.6g} | "
                     f"Target {price + d_ * TARGET_R * gap:.6g}")
                warned[symbol] = int(last.open_time)
            if (s == 0 or s == side_of(before) or age > MAX_AGE_MIN
                    or seen.get(symbol) == int(last.open_time)):
                print(f"{symbol}: {'trade still open, no new setup' if symbol in open_trades else 'NO TRADE'}")
                continue
            entry = float(last.close)
            risk = STOP_ATR * float(last.atr)
            if risk / entry > MAX_STOP:
                print(f"{symbol}: skipped, stop too close to liquidation")
                continue
            sl, tp = entry - s * risk, entry + s * TARGET_R * risk
            size = CAPITAL * RISK_PCT / (risk / entry + 2 * COST_PER_SIDE)
            # a new setup always alerts; it is only tracked if there is room for it
            extra = symbol in open_trades or len(open_trades) >= MAX_OPEN
            push(f"DEMO {'LONG' if s == 1 else 'SHORT'} {symbol}{' (EXTRA, not tracked)' if extra else ''}",
                 f"Entry {entry:.6g} | Stop {sl:.6g} | Target {tp:.6g} | "
                 f"Position ${size:.0f}, margin ${size / LEVERAGE:.0f} at {LEVERAGE}x isolated")
            if not extra:
                open_trades[symbol] = {"side": s, "entry": entry, "sl": sl, "tp": tp,
                                       "opened": int(last.close_time),
                                       "imb": book_imbalance(symbol)}
            seen[symbol] = int(last.open_time)
        except Exception as exc:
            errors += 1
            print(f"{symbol}: error: {exc}")

    state["updated"] = int(time.time() * 1000)
    STATE_FILE.write_text(json.dumps(state, indent=2))
    print(f"Done. Open: {len(open_trades)}; closed so far: {len(results)}; errors: {errors}")


if __name__ == "__main__":
    main()
