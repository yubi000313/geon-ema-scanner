
import os
import time
import json
import math
import urllib.request
import urllib.parse
from pathlib import Path

BASE = "https://api.bitget.com"
PRODUCT = "USDT-FUTURES"
STEP = 900000
TOP_N = 50

CACHE = Path("ema_cache")
CACHE.mkdir(exist_ok=True)

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")


def api(path, params):
    url = BASE + path + "?" + urllib.parse.urlencode(params)

    for i in range(5):
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                result = json.load(r)

            if result.get("code") != "00000":
                raise RuntimeError(result.get("msg"))

            time.sleep(0.12)
            return result["data"]

        except Exception:
            if i == 4:
                raise
            time.sleep(2 ** i)


def symbols():
    contracts = api("/api/v2/mix/market/contracts", {
        "productType": PRODUCT
    })

    active = {
        x["symbol"] for x in contracts
        if x.get("symbolStatus") == "normal"
    }

    tickers = api("/api/v2/mix/market/tickers", {
        "productType": PRODUCT
    })

    ranked = {}

    for x in tickers:
        try:
            symbol = x["symbol"]
            change = float(x["change24h"])

            if symbol in active and math.isfinite(change):
                ranked[symbol] = change

        except (KeyError, ValueError, TypeError):
            continue

    if not ranked:
        raise RuntimeError("No valid ticker data")

    top = sorted(
        ranked.items(),
        key=lambda x: x[1],
        reverse=True
    )[:TOP_N]

    print("=== BITGET TOP 50 ===", flush=True)

    for rank, (symbol, change) in enumerate(top, 1):
        print(
            f"{rank}. {symbol}: {change * 100:+.2f}%",
            flush=True
        )

    return top


def candles(symbol, end):
    return api("/api/v2/mix/market/history-candles", {
        "symbol": symbol,
        "productType": PRODUCT,
        "granularity": "15m",
        "endTime": end,
        "limit": 200
    })


def telegram(message):
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram secrets missing")

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

    body = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    with urllib.request.urlopen(url, body, timeout=20) as r:
        result = json.load(r)

        if not result.get("ok"):
            raise RuntimeError("Telegram send failed")


def scan(symbol, cutoff, rank, change):
    file = CACHE / f"{symbol}.json"

    state = (
        json.loads(file.read_text())
        if file.exists()
        else None
    )

    rows = {}
    end = cutoff

    while True:
        batch = candles(symbol, end)

        if not batch:
            break

        for row in batch:
            ts = int(row[0])

            if ts < cutoff:
                rows[ts] = float(row[4])

        oldest = min(int(row[0]) for row in batch)

        if state and oldest <= state["ts"] + STEP:
            break

        if not state and len(rows) >= 5000:
            break

        if oldest >= end:
            break

        end = oldest

    if state:
        e448 = state["e448"]
        e896 = state["e896"]
        prev = state["close"]
        last = state["ts"]

    else:
        if len(rows) < 896:
            return "SKIP: insufficient candles"

        last = min(rows)
        e448 = e896 = prev = rows[last]

    alerts = []

    for ts, close in sorted(rows.items()):
        if ts <= last:
            continue

        if ts - last != STEP:
            raise RuntimeError("Missing candles")

        upper_prev = max(e448, e896)

        e448 += (close - e448) * 2 / 449
        e896 += (close - e896) * 2 / 897

        upper = max(e448, e896)
        lower = min(e448, e896)

        if prev <= upper_prev and close > upper:

            if ts >= cutoff - STEP * 4:
                order = (
                    "정배열"
                    if e448 > e896
                    else "역배열"
                )

                signal_time = time.strftime(
                    "%Y-%m-%d %H:%M",
                    time.gmtime(
                        (ts + STEP) / 1000 + 32400
                    )
                )

                alerts.append(
                    f"🚀 GEON EMA TOP 50\n"
                    f"━━━━━━━━━━━━━━\n"
                    f"🪙 종목: {symbol}\n"
                    f"🏆 상승률 순위: {rank}위\n"
                    f"📈 24시간 상승률: {change * 100:+.2f}%\n"
                    f"⏰ 봉 마감: {signal_time} KST\n"
                    f"📊 시간봉: 15분\n"
                    f"📊 배열: {order}\n"
                    f"━━━━━━━━━━━━━━\n"
                    f"💰 돌파 종가: {close:.8g}\n"
                    f"EMA448: {e448:.8g}\n"
                    f"EMA896: {e896:.8g}\n"
                    f"🔵 2차 기준가: {lower:.8g}\n"
                    f"🔴 손절 기준가: {lower * 0.95:.8g}"
                )

        prev = close
        last = ts

    for message in alerts:
        telegram(message)

    file.write_text(json.dumps({
        "ts": last,
        "close": prev,
        "e448": e448,
        "e896": e896
    }))

    return f"OK | Alerts: {len(alerts)}"


def main():
    cutoff = int(time.time() * 1000) // STEP * STEP

    coins = symbols()
    errors = 0

    print("Total symbols:", len(coins), flush=True)

    for rank, (symbol, change) in enumerate(coins, 1):
        try:
            status = scan(symbol, cutoff, rank, change)

            print(
                f"[{rank}/{len(coins)}] "
                f"{symbol} {status}",
                flush=True
            )

        except Exception as e:
            errors += 1

            print(
                f"[{rank}/{len(coins)}] "
                f"{symbol} ERROR: {type(e).__name__}",
                flush=True
            )

    print("Scan complete. Errors:", errors, flush=True)

    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
