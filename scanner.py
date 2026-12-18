import os
import time
import json
import math
import urllib.request
import urllib.parse
import urllib.error
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from threading import Lock

BASE = "https://api.bitget.com"
PRODUCT = "USDT-FUTURES"

STEP = 900000
TOP_N = 100
RECENT_BARS = 4
WARMUP = 5000

WORKERS = 5
REQUEST_INTERVAL = 0.12

CACHE = Path("ema_cache")
CACHE.mkdir(exist_ok=True)

TOKEN = os.environ.get(
    "TELEGRAM_BOT_TOKEN", ""
).strip()

CHAT_ID = os.environ.get(
    "TELEGRAM_CHAT_ID", ""
).strip()

API_LOCK = Lock()
NEXT_REQUEST = 0.0


def throttle():
    global NEXT_REQUEST

    with API_LOCK:
        now = time.monotonic()

        if NEXT_REQUEST > now:
            time.sleep(NEXT_REQUEST - now)

        NEXT_REQUEST = (
            time.monotonic() + REQUEST_INTERVAL
        )


def api(path, params):
    url = BASE + path + "?" + urllib.parse.urlencode(params)

    for i in range(5):
        try:
            throttle()

            with urllib.request.urlopen(
                url, timeout=20
            ) as r:
                result = json.load(r)

            if result.get("code") != "00000":
                raise RuntimeError(
                    result.get("msg", "API error")
                )

            return result["data"]

        except urllib.error.HTTPError as e:
            if i == 4:
                raise

            if e.code == 429:
                time.sleep(10 * (i + 1))
            else:
                time.sleep(2 ** i)

        except Exception:
            if i == 4:
                raise

            time.sleep(2 ** i)


def telegram_api(method, params=None):
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram secrets missing")

    url = (
        f"https://api.telegram.org/"
        f"bot{TOKEN}/{method}"
    )

    body = urllib.parse.urlencode(
        params or {}
    ).encode()

    try:
        request = urllib.request.Request(
            url,
            data=body,
            method="POST"
        )

        with urllib.request.urlopen(
            request, timeout=25
        ) as r:
            result = json.load(r)

        if not result.get("ok"):
            raise RuntimeError("Telegram API failed")

        return result["result"]

    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode())

            reason = str(
                detail.get("description", "Unknown")
            )

            reason = reason.replace(
                TOKEN, "[REDACTED]"
            ).replace(
                CHAT_ID, "[CHAT_ID]"
            )

        except Exception:
            reason = "Unknown"

        raise RuntimeError(
            f"Telegram HTTP {e.code}: {reason}"
        ) from None

    except Exception as e:
        raise RuntimeError(
            f"Telegram error: {type(e).__name__}"
        ) from None


def check_telegram():
    telegram_api("getMe")

    telegram_api("getChat", {
        "chat_id": CHAT_ID
    })

    print("Telegram connection OK", flush=True)


def telegram(message):
    telegram_api("sendMessage", {
        "chat_id": CHAT_ID,
        "text": message
    })

    print("Telegram summary sent", flush=True)


def symbols():
    contracts = api(
        "/api/v2/mix/market/contracts",
        {"productType": PRODUCT}
    )

    active = {
        x["symbol"] for x in contracts
        if x.get("symbolStatus") == "normal"
    }

    tickers = api(
        "/api/v2/mix/market/tickers",
        {"productType": PRODUCT}
    )

    coins = {}

    for x in tickers:
        try:
            symbol = x["symbol"]
            change24 = float(x["change24h"])

            if (
                symbol in active
                and math.isfinite(change24)
            ):
                coins[symbol] = change24

        except (KeyError, ValueError, TypeError):
            continue

    return coins


def candles(symbol, end, limit=200):
    return api(
        "/api/v2/mix/market/history-candles",
        {
            "symbol": symbol,
            "productType": PRODUCT,
            "granularity": "15m",
            "endTime": end,
            "limit": limit
        }
    )


def parse_candles(batch, cutoff):
    rows = {}

    for row in batch:
        ts = int(row[0])
        close = float(row[4])

        if (
            ts < cutoff
            and close > 0
            and math.isfinite(close)
        ):
            rows[ts] = close

    return rows


def get_hour_change(symbol, cutoff):
    batch = candles(symbol, cutoff, limit=10)

    rows = parse_candles(batch, cutoff)

    latest = cutoff - STEP
    previous = latest - STEP * 4

    if latest not in rows or previous not in rows:
        return None

    for i in range(5):
        if latest - STEP * i not in rows:
            return None

    return (
        rows[latest] / rows[previous] - 1
    ) * 100


def rank_hourly(coins, cutoff):
    ranked = []
    errors = 0
    skipped = 0
    completed = 0

    print(
        f"Ranking {len(coins)} symbols "
        f"by 1H change...",
        flush=True
    )

    with ThreadPoolExecutor(
        max_workers=WORKERS
    ) as executor:

        futures = {
            executor.submit(
                get_hour_change, symbol, cutoff
            ): symbol
            for symbol in coins
        }

        for future in as_completed(futures):
            symbol = futures[future]
            completed += 1

            try:
                change1h = future.result()

                if change1h is None:
                    skipped += 1

                else:
                    ranked.append((
                        symbol,
                        change1h,
                        coins[symbol] * 100
                    ))

            except Exception:
                errors += 1

            if (
                completed % 50 == 0
                or completed == len(coins)
            ):
                print(
                    f"Ranking: {completed}/{len(coins)}"
                    f" | Errors: {errors}"
                    f" | Skipped: {skipped}",
                    flush=True
                )

    ranked.sort(
        key=lambda x: x[1],
        reverse=True
    )

    if len(ranked) < TOP_N:
        raise RuntimeError(
            "Insufficient ranking data"
        )

    top = ranked[:TOP_N]

    print(
        f"=== 1H TOP {TOP_N} ===",
        flush=True
    )

    for rank, (symbol, change1h, change24h) in enumerate(
        top, 1
    ):
        print(
            f"{rank}. {symbol}"
            f" | 1H {change1h:+.2f}%"
            f" | 24H {change24h:+.2f}%",
            flush=True
        )

    return top, errors, skipped, len(ranked)


def scan(symbol, cutoff):
    file = CACHE / f"{symbol}.json"

    state = None

    if file.exists():
        try:
            state = json.loads(file.read_text())
        except Exception:
            state = None

    if state:
        if (
            state.get("version") != 2
            or state.get("ts", cutoff) >= cutoff
        ):
            state = None

    rows = {}
    end = cutoff

    while True:
        batch = candles(symbol, end)

        if not batch:
            break

        rows.update(
            parse_candles(batch, cutoff)
        )

        oldest = min(
            int(row[0]) for row in batch
        )

        if (
            state
            and oldest <= state["ts"] + STEP
        ):
            break

        if not state and len(rows) >= WARMUP:
            break

        if oldest >= end:
            break

        end = oldest

    if state:
        e448 = state["e448"]
        e896 = state["e896"]
        close = state["close"]
        last = state["ts"]
        last_cross = state.get("last_cross")
        count = state.get("count", WARMUP)

    else:
        if len(rows) < 896:
            return None

        last = min(rows)
        e448 = e896 = close = rows[last]

        last_cross = None
        count = 1

    for ts, price in sorted(rows.items()):
        if ts <= last:
            continue

        if ts - last != STEP:
            raise RuntimeError("Missing candles")

        prev_close = close
        prev_upper = max(e448, e896)

        e448 += (price - e448) * 2 / 449
        e896 += (price - e896) * 2 / 897

        upper = max(e448, e896)

        count += 1

        if (
            count >= 896
            and prev_close <= prev_upper
            and price > upper
        ):
            last_cross = ts

        close = price
        last = ts

    if last != cutoff - STEP:
        raise RuntimeError(
            "Latest closed candle missing"
        )

    upper = max(e448, e896)

    above = close > upper

    distance = (
        close / upper - 1
    ) * 100

    bars_since = None

    if last_cross is not None:
        bars_since = (
            last - last_cross
        ) // STEP

    recent_cross = (
        bars_since is not None
        and 0 <= bars_since < RECENT_BARS
    )

    # No EMA distance restriction
    matched = above and recent_cross

    temp = file.with_suffix(".tmp")

    temp.write_text(json.dumps({
        "version": 2,
        "ts": last,
        "close": close,
        "e448": e448,
        "e896": e896,
        "last_cross": last_cross,
        "count": count
    }))

    temp.replace(file)

    return {
        "matched": matched,
        "above": above,
        "distance": distance,
        "bars_since": bars_since,
        "close": close,
        "e448": e448,
        "e896": e896
    }


def main():
    print(
        "GEON EMA EARLY SURGE V3",
        flush=True
    )

    check_telegram()

    cutoff = (
        int(time.time() * 1000)
        // STEP * STEP
    )

    coins = symbols()

    print(
        "Total market symbols:",
        len(coins),
        flush=True
    )

    top, rank_errors, rank_skipped, ranked_count = (
        rank_hourly(coins, cutoff)
    )

    matched = []
    errors = 0
    skipped = 0
    checked = 0

    for rank, (symbol, change1h, change24h) in enumerate(
        top, 1
    ):
        try:
            result = scan(symbol, cutoff)

            if result is None:
                skipped += 1

                print(
                    f"[{rank}/{TOP_N}] "
                    f"{symbol} SKIP",
                    flush=True
                )

                continue

            checked += 1

            if result["matched"]:
                matched.append((
                    rank,
                    symbol,
                    change1h,
                    change24h,
                    result
                ))

                status = "MATCH"

            else:
                status = "NO MATCH"

            print(
                f"[{rank}/{TOP_N}] {symbol}"
                f" | {status}"
                f" | Distance: "
                f"{result['distance']:.2f}%"
                f" | Cross bars: "
                f"{result['bars_since']}",
                flush=True
            )

        except Exception as e:
            errors += 1

            print(
                f"[{rank}/{TOP_N}] "
                f"{symbol} ERROR: "
                f"{type(e).__name__}",
                flush=True
            )

    print("Matched:", len(matched), flush=True)
    print("Ranking errors:", rank_errors, flush=True)
    print("Ranking skipped:", rank_skipped, flush=True)
    print("EMA errors:", errors, flush=True)
    print("EMA skipped:", skipped, flush=True)

    # No matches: do not send Telegram message
    if not matched:
        print(
            "No matching symbols. "
            "Telegram notification skipped.",
            flush=True
        )

        print("Scan complete.", flush=True)

        if errors or rank_errors:
            raise SystemExit(1)

        return

    candle_time = time.strftime(
        "%Y-%m-%d %H:%M",
        time.gmtime(cutoff / 1000 + 32400)
    )

    message = (
        "🚀 GEON 상승 초입 스캐너 V3\n"
        "━━━━━━━━━━━━━━\n"
        f"🕒 봉 마감: {candle_time} KST\n"
        f"🌐 순위 산출: "
        f"{ranked_count}/{len(coins)}개\n"
        f"🔍 검색 대상: 1H TOP {TOP_N}\n"
        f"🟢 조건 충족: {len(matched)}개\n"
        "━━━━━━━━━━━━━━\n"
    )

    if rank_errors or rank_skipped:
        message += (
            "⚠️ 일부 종목 제외 순위입니다.\n"
        )

    if errors or skipped:
        message += (
            f"⚠️ EMA 검사 완료: {checked}/{TOP_N}개\n"
        )

    for rank, symbol, change1h, change24h, result in matched:

        minutes = result["bars_since"] * 15

        cross_text = (
            "최신 마감봉"
            if minutes == 0
            else f"{minutes}분 전 마감봉"
        )

        message += (
            f"\n🪙 {symbol}\n"
            f"🏆 1시간 상승률 {rank}위\n"
            f"📈 1H: {change1h:+.2f}%\n"
            f"📈 24H: {change24h:+.2f}%\n"
            f"💰 마감 종가: {result['close']:.8g}\n"
            f"📏 EMA 이격도: "
            f"{result['distance']:.2f}%\n"
            f"⏰ 돌파: {cross_text}\n"
            "━━━━━━━━━━━━━━\n"
        )

    message += (
        "\n📌 15분봉 EMA448·896\n"
        f"📌 최근 {RECENT_BARS}봉 이내 돌파\n"
        "📌 이격도 제한 없음"
    )

    if len(message) <= 3800:
        telegram(message)

    else:
        parts = []
        part = ""

        for line in message.splitlines():
            if len(part) + len(line) + 1 > 3500:
                parts.append(part)
                part = ""

            part += line + "\n"

        if part:
            parts.append(part)

        for i, part in enumerate(parts, 1):
            telegram(
                f"[{i}/{len(parts)}]\n" + part
            )

    print("Scan complete.", flush=True)

    if errors or rank_errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
