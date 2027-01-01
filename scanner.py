import os
import time
import requests

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
CHAT_IDS = [
    os.environ.get("CHAT_ID1"),
    os.environ.get("CHAT_ID2")
]

DEPOSIT_USDT = 100.0
RISK_PER_TRADE_PCT = 2.5
MAX_LEVERAGE = 10

MIN_24H_VOLUME_USDT = 50_000_000
TOP_COINS_LIMIT = 25

THRESHOLDS = {
    "1m_price_pct": 2.2,
    "1m_vol_mult": 5.0,
    "15m_oi_pct": 4.5,
    "4h_oi_pct": 9.0,
    "1d_oi_pct": 18.0,
    "funding_extreme": 0.04
}

ENDPOINTS = [
    "https://binance.com",
    "https://binance.com",
    "https://binance.com",
    "https://binance.com",
    "https://binance.com"
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json"
}

TG_API_BASE = "https://telegram.org"
BINANCE_CHART_BASE = "https://binance.com"


def fetch_json(path: str, params: dict = None):
    last_err = None
    for attempt in range(3):
        for base in ENDPOINTS:
            try:
                resp = requests.get(f"{base}{path}", params=params, headers=HEADERS, timeout=12)
                if resp.status_code == 429:
                    wait_sec = int(resp.headers.get("Retry-After", 12))
                    time.sleep(wait_sec)
                    last_err = f"HTTP 429 на {base}"
                    continue
                if resp.status_code == 451:
                    last_err = f"HTTP 451 (геоблок США) на {base}"
                    continue
                resp.raise_for_status()
                if not resp.text or not resp.text.strip():
                    last_err = f"Пустой ответ от {base}"
                    continue
                return resp.json()
            except Exception as e:
                last_err = e
                continue
        time.sleep(3)
    raise RuntimeError(f"Не удалось получить данные {path}: {last_err}")


def send_telegram(text: str):
    active_ids = [cid.strip() for cid in CHAT_IDS if cid and cid.strip()]
    if not BOT_TOKEN or not active_ids:
        print("Не заданы TELEGRAM_BOT_TOKEN или CHAT_ID1 / CHAT_ID2")
        return

    url = f"{TG_API_BASE}/bot{BOT_TOKEN}/sendMessage"
    for cid in active_ids:
        payload = {
            "chat_id": cid,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        }
        try:
            resp = requests.post(url, json=payload, timeout=10)
            if resp.status_code != 200:
                print(f"Ошибка Telegram для {cid}: {resp.text}")
        except Exception as e:
            print(f"Ошибка отправки в Telegram для {cid}: {e}")


def get_top_liquid_symbols():
    data = fetch_json("/fapi/v1/ticker/24hr")
    usdt_pairs = [
        item for item in data
        if item["symbol"].endswith("USDT")
        and not item["symbol"].endswith("_PERP")
        and float(item["quoteVolume"]) >= MIN_24H_VOLUME_USDT
    ]
    usdt_pairs.sort(key=lambda x: float(x["quoteVolume"]), reverse=True)
    return usdt_pairs[:TOP_COINS_LIMIT]


def get_funding_map():
    data = fetch_json("/fapi/v1/premiumIndex")
    return {
        item["symbol"]: float(item["lastFundingRate"]) * 100
        for item in data
    }


def get_atr_and_direction(symbol: str, current_price: float):
    klines = fetch_json("/fapi/v1/klines", {"symbol": symbol, "interval": "15m", "limit": 16})
    if len(klines) < 15:
        return None, 0.0

    trs = []
    for i in range(1, len(klines) - 1):
        high = float(klines[i][2])
        low = float(klines[i][3])
        prev_close = float(klines[i - 1][4])
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)

    atr = sum(trs) / len(trs)
    open_45m = float(klines[-4][1])
    move_45m_pct = ((current_price - open_45m) / open_45m) * 100
    return atr, move_45m_pct


def calculate_compact_plan(price: float, atr: float, direction: str):
    risk_usd = DEPOSIT_USDT * (RISK_PER_TRADE_PCT / 100.0)

    raw_stop_dist = atr * 1.5
    min_dist = price * 0.008
    max_dist = price * 0.035
    stop_dist = max(min_dist, min(raw_stop_dist, max_dist))
    stop_pct = (stop_dist / price) * 100

    position_size_usdt = risk_usd / (stop_pct / 100.0)

    max_allowed_pos = DEPOSIT_USDT * MAX_LEVERAGE
    if position_size_usdt > max_allowed_pos:
        position_size_usdt = max_allowed_pos
        actual_risk_usd = position_size_usdt * (stop_pct / 100.0)
    else:
        actual_risk_usd = risk_usd

    rec_leverage = max(1, min(MAX_LEVERAGE, round(position_size_usdt / (DEPOSIT_USDT * 0.5))))
    margin_usd = position_size_usdt / rec_leverage

    if direction == "LONG":
        sl = price - stop_dist
        tp1 = price + (stop_dist * 2.0)
        tp2 = price + (stop_dist * 3.0)
    else:
        sl = price + stop_dist
        tp1 = price - (stop_dist * 2.0)
        tp2 = price - (stop_dist * 3.0)

    decimals = len(str(price).split(".")[1]) if "." in str(price) else 2
    decimals = min(decimals, 6)

    return (
        f"🎯 Вход: <code>{price}</code> | 🛑 SL: <code>{sl:.{decimals}f}</code> (-{stop_pct:.1f}%) | ✅ TP: <code>{tp1:.{decimals}f}</code> / <code>{tp2:.{decimals}f}</code>\n"
        f"💰 Позиция: <b>${position_size_usdt:.1f}</b> (плечо <code>{rec_leverage}x</code>, маржа <code>${margin_usd:.1f}</code>, риск <code>${actual_risk_usd:.2f}</code>)"
    )


def check_1m_anomaly(symbol: str):
    klines = fetch_json("/fapi/v1/klines", {"symbol": symbol, "interval": "1m", "limit": 15})
    if len(klines) < 10:
        return [], 0

    volumes = [float(k[7]) for k in klines[:-1]]
    avg_vol = sum(volumes) / len(volumes) if volumes else 1

    last_closed = klines[-2]
    open_p = float(last_closed[1])
    close_p = float(last_closed[4])
    vol_usdt = float(last_closed[7])

    price_chg = ((close_p - open_p) / open_p) * 100
    vol_mult = vol_usdt / avg_vol if avg_vol > 0 else 0

    if abs(price_chg) >= THRESHOLDS["1m_price_pct"] and vol_mult >= THRESHOLDS["1m_vol_mult"]:
        bias = 1 if price_chg > 0 else -1
        return [f"1м импульс <code>{price_chg:+.1f}%</code> (V x{vol_mult:.1f})"], bias

    return [], 0


def check_oi_multi_tf(symbol: str):
    alerts = []
    high_tf_hit = False
    tf_configs = [
        ("15m", "15m_oi_pct", "15м", False),
        ("4h", "4h_oi_pct", "4ч", True),
        ("1d", "1d_oi_pct", "1д", True)
    ]

    for period, threshold_key, label, is_high_tf in tf_configs:
        try:
            hist = fetch_json("/futures/data/openInterestHist", {"symbol": symbol, "period": period, "limit": 2})
        except Exception:
            continue
        if len(hist) < 2:
            continue

        prev_oi = float(hist[0]["sumOpenInterestValue"])
        curr_oi = float(hist[1]["sumOpenInterestValue"])
        if prev_oi == 0:
            continue

        oi_chg = ((curr_oi - prev_oi) / prev_oi) * 100
        if abs(oi_chg) >= THRESHOLDS[threshold_key]:
            alerts.append(f"OI {label} <code>{oi_chg:+.1f}%</code>")
            if is_high_tf:
                high_tf_hit = True
        time.sleep(0.1)

    return alerts, high_tf_hit


def run_scanner():
    print("Запуск компактного фильтра Binance Futures...")
    top_coins = get_top_liquid_symbols()
    funding_map = get_funding_map()
    triggered_reports = []

    for coin in top_coins:
        symbol = coin["symbol"]
        price = float(coin["lastPrice"])
        chg_24h = float(coin["priceChangePercent"])
        vol_24h_m = float(coin["quoteVolume"]) / 1_000_000
        funding = funding_map.get(symbol, 0.0)

        coin_alerts = []
        bias_score = 0

        if abs(funding) >= THRESHOLDS["funding_extreme"]:
            coin_alerts.append(f"Фандинг <code>{funding:+.3f}%</code>")
            bias_score += -1 if funding > 0 else 1

        m1_alerts, m1_bias = check_1m_anomaly(symbol)
        coin_alerts.extend(m1_alerts)
        bias_score += m1_bias

        oi_alerts, high_tf_hit = check_oi_multi_tf(symbol)
        coin_alerts.extend(oi_alerts)

        if len(coin_alerts) >= 2 or (len(coin_alerts) == 1 and high_tf_hit):
            atr, move_45m = get_atr_and_direction(symbol, price)
            if atr:
                if bias_score == 0:
                    bias_score = 1 if move_45m >= 0 else -1
                setup_dir = "LONG" if bias_score > 0 else "SHORT"
                dir_icon = "🟢" if setup_dir == "LONG" else "🔴"
                risk_line = calculate_compact_plan(price, atr, setup_dir)
            else:
                setup_dir = "—"
                dir_icon = "⚪️"
                risk_line = "⚠️ Нет данных ATR"

            chart_url = f"{BINANCE_CHART_BASE}{symbol}"
            quality_icon = "💎" if len(coin_alerts) >= 2 else "📌"
            triggers_str = ", ".join(coin_alerts)

            block = (
                f"{quality_icon} <b><a href='{chart_url}'>{symbol}</a></b> • {dir_icon} <b>{setup_dir}</b> ({chg_24h:+.1f}% за 24ч)\n"
                f"📊 {triggers_str} | V24ч: <code>${vol_24h_m:.0f}M</code>\n"
                f"{risk_line}"
            )
            triggered_reports.append(block)

        time.sleep(0.4)

    if triggered_reports:
        header = f"🎯 <b>Binance Сетапы ({len(triggered_reports)}) • Депо ${DEPOSIT_USDT:.0f}</b>\n\n"
        full_message = header + "\n\n".join(triggered_reports)
        for i in range(0, len(full_message), 4000):
            send_telegram(full_message[i:i+4000])
        print(f"Отправлено компактных сетапов: {len(triggered_reports)}")
    else:
        print("Качественных сетапов на этом цикле нет.")


if __name__ == "__main__":
    run_scanner()
