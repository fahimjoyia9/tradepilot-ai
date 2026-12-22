import time
from datetime import datetime, timezone

import pandas as pd
import requests
import streamlit as st

BASE_URL = "https://fapi.binance.com"
INTERVALS = {"4H": "4h", "1H": "1h", "15M": "15m"}
TIMEOUT = 12

st.set_page_config(page_title="TradePilot AI", page_icon="📈", layout="wide")

st.markdown("""
<style>
.block-container {padding-top: 1.2rem; padding-bottom: 2rem;}
[data-testid="stMetric"] {background: rgba(128,128,128,.08); padding: 12px; border-radius: 12px;}
.small-muted {color: #888; font-size: .85rem;}
</style>
""", unsafe_allow_html=True)

def api_get(path, params=None):
    r = requests.get(BASE_URL + path, params=params, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()

@st.cache_data(ttl=60, show_spinner=False)
def top_symbols(limit=10):
    info = api_get("/fapi/v1/exchangeInfo")
    valid = {
        x["symbol"] for x in info["symbols"]
        if x.get("status") == "TRADING"
        and x.get("contractType") == "PERPETUAL"
        and x.get("quoteAsset") == "USDT"
    }
    tickers = api_get("/fapi/v1/ticker/24hr")
    rows = [x for x in tickers if x["symbol"] in valid]
    rows.sort(key=lambda x: float(x.get("quoteVolume", 0)), reverse=True)
    return [x["symbol"] for x in rows[:limit]]

@st.cache_data(ttl=30, show_spinner=False)
def get_klines(symbol, interval, limit=260):
    raw = api_get("/fapi/v1/klines", {
        "symbol": symbol, "interval": interval, "limit": limit
    })
    cols = ["open_time","open","high","low","close","volume","close_time",
            "quote_volume","trades","taker_base","taker_quote","ignore"]
    df = pd.DataFrame(raw, columns=cols)
    for c in ["open","high","low","close","volume"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    # Ignore the currently forming candle; signals use closed candles only.
    if len(df) > 1:
        df = df.iloc[:-1].copy()
    return df.reset_index(drop=True)

def indicators(df):
    d = df.copy()
    close = d["close"]
    d["ema20"] = close.ewm(span=20, adjust=False).mean()
    d["ema50"] = close.ewm(span=50, adjust=False).mean()
    d["ema200"] = close.ewm(span=200, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, float("nan"))
    d["rsi"] = 100 - (100 / (1 + rs))
    d["rsi"] = d["rsi"].fillna(50)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    d["macd"] = ema12 - ema26
    d["macd_signal"] = d["macd"].ewm(span=9, adjust=False).mean()
    d["macd_hist"] = d["macd"] - d["macd_signal"]

    prev_close = close.shift(1)
    tr = pd.concat([
        d["high"] - d["low"],
        (d["high"] - prev_close).abs(),
        (d["low"] - prev_close).abs()
    ], axis=1).max(axis=1)
    d["atr"] = tr.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    d["vol_avg"] = d["volume"].rolling(20).mean()
    return d

def analyze_symbol(symbol):
    data = {}
    for label, interval in INTERVALS.items():
        data[label] = indicators(get_klines(symbol, interval))

    h4, h1, m15 = (data[k].iloc[-1] for k in ("4H", "1H", "15M"))
    price = float(m15["close"])
    atr = float(m15["atr"]) if pd.notna(m15["atr"]) else price * 0.005

    long_trend = (
        h4["ema20"] > h4["ema50"] and h4["close"] > h4["ema200"]
        and h1["ema20"] > h1["ema50"] and h1["close"] > h1["ema200"]
    )
    short_trend = (
        h4["ema20"] < h4["ema50"] and h4["close"] < h4["ema200"]
        and h1["ema20"] < h1["ema50"] and h1["close"] < h1["ema200"]
    )
    vol_ok = pd.notna(m15["vol_avg"]) and m15["volume"] > m15["vol_avg"]
    long_momentum = 50 <= m15["rsi"] <= 68 and m15["macd_hist"] > 0
    short_momentum = 32 <= m15["rsi"] <= 50 and m15["macd_hist"] < 0

    signal = "NO TRADE"
    reason = "تمام تصدیقی شرائط ایک ساتھ پوری نہیں ہوئیں۔"
    entry = sl = tp = None
    if long_trend and long_momentum and vol_ok:
        signal = "LONG WATCH"
        reason = "4H/1H bullish trend، 15M momentum اور volume confirmation۔"
        entry, sl, tp = price, price - 1.5 * atr, price + 3.0 * atr
    elif short_trend and short_momentum and vol_ok:
        signal = "SHORT WATCH"
        reason = "4H/1H bearish trend، 15M momentum اور volume confirmation۔"
        entry, sl, tp = price, price + 1.5 * atr, price - 3.0 * atr

    return {
        "Pair": symbol,
        "Price": price,
        "4H trend": "Bullish" if h4["ema20"] > h4["ema50"] else "Bearish",
        "1H trend": "Bullish" if h1["ema20"] > h1["ema50"] else "Bearish",
        "15M RSI": float(m15["rsi"]),
        "Volume": "Above avg" if vol_ok else "Normal/low",
        "Signal": signal,
        "Entry ref": entry,
        "Stop ref": sl,
        "Target ref": tp,
        "Reason": reason,
        "ATR": atr,
    }

def fmt_price(x):
    return "—" if x is None or pd.isna(x) else f"{x:,.5f}"

st.title("📈 TradePilot AI")
st.caption("Binance USDT-M Futures · Signal-only prototype · Mobile-friendly")

st.warning(
    "تعلیمی پروٹوٹائپ: یہ مالی مشورہ یا منافع کی ضمانت نہیں۔ "
    "یہ آرڈرز نہیں لگاتا، اور کسی سگنل کو فوراً ٹریڈ نہ سمجھیں۔"
)

with st.sidebar:
    st.header("Settings")
    refresh_sec = st.selectbox("Refresh interval", [30, 60, 120], index=1)
    st.caption("Top 10 کا انتخاب 24h quote volume سے ہوتا ہے۔")
    st.caption("Signals صرف بند ہو چکی candles پر بنتے ہیں۔")
    if st.button("Clear cached data"):
        st.cache_data.clear()
        st.rerun()

@st.fragment(run_every=f"{refresh_sec}s")
def dashboard():
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    st.caption(f"Last refresh: {now}")
    try:
        symbols = top_symbols(10)
        rows = []
        errors = []
        progress = st.progress(0, text="Scanning markets…")
        for i, symbol in enumerate(symbols):
            try:
                rows.append(analyze_symbol(symbol))
            except Exception as e:
                errors.append(f"{symbol}: {str(e)[:100]}")
            progress.progress((i + 1) / len(symbols), text=f"Scanning {symbol}…")
        progress.empty()

        if not rows:
            st.error("Market data حاصل نہیں ہو سکا۔ چند لمحوں بعد دوبارہ کوشش کریں۔")
            return

        df = pd.DataFrame(rows)
        long_count = int((df["Signal"] == "LONG WATCH").sum())
        short_count = int((df["Signal"] == "SHORT WATCH").sum())
        c1, c2, c3 = st.columns(3)
        c1.metric("Pairs scanned", len(rows))
        c2.metric("Long watch", long_count)
        c3.metric("Short watch", short_count)

        st.subheader("Top 10 Futures Scanner")
        view = df[["Pair","Price","4H trend","1H trend","15M RSI","Volume","Signal"]].copy()
        view["Price"] = view["Price"].map(fmt_price)
        view["15M RSI"] = view["15M RSI"].map(lambda x: f"{x:.1f}")
        st.dataframe(view, use_container_width=True, hide_index=True)

        st.subheader("Signal details")
        candidates = df[df["Signal"] != "NO TRADE"]
        if candidates.empty:
            st.info("اس وقت کوئی setup تمام شرائط پوری نہیں کر رہا۔ NO TRADE بھی ایک درست فیصلہ ہے۔")
        else:
            for _, row in candidates.iterrows():
                with st.container(border=True):
                    st.markdown(f"**{row['Pair']} — {row['Signal']}**")
                    st.write(row["Reason"])
                    a, b, c = st.columns(3)
                    a.metric("Reference entry", fmt_price(row["Entry ref"]))
                    b.metric("Illustrative stop", fmt_price(row["Stop ref"]))
                    c.metric("Illustrative target", fmt_price(row["Target ref"]))
                    st.caption("یہ ATR-based research levels ہیں، execution instructions نہیں۔ Slippage/fees/funding شامل نہیں۔")

        with st.expander("Indicator readings"):
            detail = df[["Pair","15M RSI","ATR","Entry ref","Stop ref","Target ref","Reason"]].copy()
            st.dataframe(detail, use_container_width=True, hide_index=True)
        if errors:
            with st.expander(f"Data warnings ({len(errors)})"):
                for err in errors:
                    st.write("• " + err)
    except requests.RequestException as e:
        st.error(f"Binance API connection issue: {e}")
    except Exception as e:
        st.error(f"Unexpected issue: {e}")

dashboard()
st.divider()
st.caption(
    "Prototype v0.1 · No account connection · No order execution · "
    "Market data may be delayed or temporarily unavailable."
)
