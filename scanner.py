import os
import time
import json
import urllib.request
import urllib.parse
from pathlib import Path

BASE = "https://api.bitget.com"
PRODUCT = "USDT-FUTURES"
STEP = 900000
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
    data = api("/api/v2/mix/market/contracts", {
        "productType": PRODUCT
    })
    return sorted(
        x["symbol"] for x in data
        if x.get("symbolStatus") == "normal"
    )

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
        print(message)
        return
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    body = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()
    with urllib.request.urlopen(url, body, timeout=20) as r:
        result = json.load(r)
        if not result.get("ok"):
            raise RuntimeError("Telegram send failed")

def scan(symbol, cutoff):
    file = CACHE / f"{symbol}.json"
    state = json.loads(file.read_text()) if file.exists() else None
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
            return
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
                order = "정배열" if e448 > e896 else "역배열"
                alerts.append(
                    f"🚀 EMA 상승 돌파\n"
                    f"종목: {symbol}\n"
                    f"시간봉: 15분\n"
                    f"배열: {order}\n"
                    f"돌파 종가: {close:.8g}\n"
                    f"EMA448: {e448:.8g}\n"
                    f"EMA896: {e896:.8g}\n"
                    f"2차 기준가: {lower:.8g}\n"
                    f"손절 기준가: {lower * 0.95:.8g}"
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

def main():
    cutoff = int(time.time() * 1000) // STEP * STEP
    coins = symbols()
    errors = 0

    print("Total symbols:", len(coins))

    for i, symbol in enumerate(coins, 1):
        try:
            scan(symbol, cutoff)
            print(f"[{i}/{len(coins)}] {symbol} OK")
        except Exception as e:
            errors += 1
            print(f"[{i}/{len(coins)}] {symbol} ERROR: {type(e).__name__}")

    print("Scan complete. Errors:", errors)

if __name__ == "__main__":
    main()
