# TradePilot AI — Prototype v0.1

Mobile-friendly, signal-only Binance USD-M Futures market scanner.

## What it does
- Finds the top 10 USDT-margined perpetual contracts by 24-hour quote volume.
- Reads public Binance Futures klines (no account login or API key).
- Uses closed candles on 4H, 1H and 15M.
- Calculates EMA 20/50/200, RSI 14, MACD and ATR 14.
- Displays LONG WATCH / SHORT WATCH / NO TRADE.
- Shows illustrative ATR-based reference levels only.
- Does not place orders and does not access your Binance account.

## Deploy from Android
1. Download and extract the ZIP.
2. Create or sign in to a GitHub account at https://github.com.
3. Create a new repository named `tradepilot-ai`.
4. Upload `app.py` and `requirements.txt` to the repository root.
5. Open https://share.streamlit.io/ or https://streamlit.io/cloud and connect GitHub.
6. Create an app using the repository, branch `main`, and main file `app.py`.
7. Deploy. Open the generated app URL in Chrome on Android.

## Important
- This is a prototype, not a profitable or validated strategy.
- Do not use 100x leverage. Never treat a signal as guaranteed.
- Test signals in paper trading and record outcomes before risking money.
- API/network limits or outages can cause missing data.
- For a private dashboard, configure access control before sharing the URL.
