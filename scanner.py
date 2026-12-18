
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

    if len(ranked) < TOP_N:
        raise RuntimeError("Insufficient ticker data")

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

    try:
        with urllib.request.urlopen(url, body, timeout=20) as r:
            result = json.load(r)

        if not result.get("ok"):
            raise RuntimeError("Telegram send failed")

    except Exception:
        raise RuntimeError("Telegram send failed") from None


def scan(symbol, cutoff):
    file = CACHE / f"{symbol}.json"

    state = (
        json.loads(file.read_text())
        if file.exists()
        else None
    )

    if state and state["ts"] >= cutoff:
        state = None

    rows = {}
    end = cutoff

    while True:
        batch = candles(symbol, end)

        if not batch:
            break

        for row in batch:
            ts = int(row[0])
            close = float(row[4])

            if ts < cutoff and close > 0:
                rows[ts] = close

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
        close = state["close"]
        last = state["ts"]

    else:
        if len(rows) < 896:
            return None

        last = min(rows)
        e448 = e896 = close = rows[last]

    for ts, price in sorted(rows.items()):
        if ts <= last:
            continue

        if ts - last != STEP:
            raise RuntimeError("Missing candles")

        e448 += (price - e448) * 2 / 449
        e896 += (price - e896) * 2 / 897

        close = price
        last = ts

    if last != cutoff - STEP:
        raise RuntimeError("Latest closed candle missing")

    temp = file.with_suffix(".tmp")

    temp.write_text(json.dumps({
        "ts": last,
        "close": close,
        "e448": e448,
        "e896": e896
    }))

    temp.replace(file)

    above = close > max(e448, e896)

    return {
        "above": above,
        "close": close,
        "e448": e448,
        "e896": e896
    }


def main():
    cutoff = int(time.time() * 1000) // STEP * STEP

    coins = symbols()

    matched = []
    errors = 0
    skipped = 0
    checked = 0

    print("Total symbols:", len(coins), flush=True)

    for rank, (symbol, change) in enumerate(coins, 1):
        try:
            result = scan(symbol, cutoff)

            if result is None:
                skipped += 1

                print(
                    f"[{rank}/50] {symbol} SKIP",
                    flush=True
                )

                continue

            checked += 1

            if result["above"]:
                matched.append((rank, symbol, change))
                status = "ABOVE EMA"

            else:
                status = "BELOW EMA"

            print(
                f"[{rank}/50] {symbol} {status}",
                flush=True
            )

        except Exception as e:
            errors += 1

            print(
                f"[{rank}/50] {symbol} "
                f"ERROR: {type(e).__name__}",
                flush=True
            )

    candle_time = time.strftime(
        "%Y-%m-%d %H:%M",
        time.gmtime(cutoff / 1000 + 32400)
    )

    message = (
        "📊 GEON EMA TOP 50 스캔\n"
        "━━━━━━━━━━━━━━\n"
        f"🕒 봉 마감: {candle_time} KST\n"
        f"🔍 대상 종목: {len(coins)}개\n"
        f"✅ 검사 완료: {checked}개\n"
        f"🟢 조건 충족: {len(matched)}개\n"
        f"⚠️ 오류: {errors}개\n"
        f"⏭ 데이터 부족: {skipped}개\n"
        "━━━━━━━━━━━━━━\n\n"
    )

    if matched:
        for rank, symbol, change in matched:
            message += (
                f"{rank}위 | {symbol} | "
                f"{change * 100:+.2f}%\n"
            )

    elif errors or skipped:
        message += "검사 완료 종목 중 조건 충족 없음\n"

    else:
        message += "조건 충족 종목 없음\n"

    message += (
        "\n━━━━━━━━━━━━━━\n"
        "📌 15분봉 EMA448·896 상방 마감\n"
        "📌 24시간 상승률 TOP 50 기준"
    )

    telegram(message)

    print("Telegram summary sent", flush=True)
    print("Matched:", len(matched), flush=True)
    print("Errors:", errors, flush=True)
    print("Skipped:", skipped, flush=True)
    print("Scan complete.", flush=True)

    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
