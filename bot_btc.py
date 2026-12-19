#!/usr/bin/env python3
"""BTC Diamond Weekend - BTC/USD scalping Sabtu-Minggu (WIB). Garis Sakti + SnD (H4 -> M30 -> M5).

python bot_btc.py --cek    tes semua koneksi dan API key
python bot_btc.py --once   satu kali jalan
"""
import html
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
import numpy as np
import pandas as pd
import requests

# ============================ KONFIGURASI ============================
BOT_NAME = "BTC Diamond Weekend"
WIB = ZoneInfo("Asia/Jakarta")
NY = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")

TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or ""
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID") or ""
GEMINI_KEYS = [k for k in [
    os.getenv("GEMINI_KEY_1") or "",
    os.getenv("GEMINI_KEY_2") or "",
    os.getenv("GEMINI_KEY_3") or "",
] if k]

CHARTIMG_KEYS = [k for k in [
    os.getenv("CHARTIMG_KEY_1") or "",
    os.getenv("CHARTIMG_KEY_2") or "",
    os.getenv("CHARTIMG_KEY_3") or "",
] if k]

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def read_twelvedata_keys():
    """Dari environment TWELVEDATA_API_KEY atau file twelvedata.txt (boleh lebih dari satu key)."""
    raw = os.getenv("TWELVEDATA_API_KEY") or ""
    if not raw:
        try:
            with open(os.path.join(BASE_DIR, "twelvedata.txt"), encoding="utf-8") as fh:
                raw = fh.read()
        except OSError:
            raw = ""
    return [k for k in re.split(r"[\s,;]+", raw) if k]


TWELVEDATA_KEYS = read_twelvedata_keys()
MAX_DIFF = 0.005           # selisih maks 0,5% terhadap sumber pembanding

GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-2.5-flash"]
# Selisih harga broker Anda terhadap Binance (contoh: 25 atau -40)
BROKER_OFFSET = float(os.getenv("BROKER_OFFSET") or 0)
LOOP_MIN = float(os.getenv("LOOP_MINUTES") or 340)   # lama satu run pemantauan
MARKET_TITLE = "BTC/USD SCALPING"
DATA_SOURCE = "Binance BTC/USDT"
TV_SYMBOL = "BINANCE:BTCUSDT"
STATE_FILE = os.path.join(BASE_DIR, "state_btc", "state.json")
NEWS_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
NEWS_WINDOW_MIN = 30
# Ukuran scalping BTC mengikuti persen harga (dihitung ulang tiap cek di set_sizes)
PCT = {"MIN_SL": 0.0025, "MAX_SL": 0.0060, "ZONE_WIDTH": 0.0015, "MERGE": 0.0015,
       "NEAR_DIST": 0.003, "BUF": 0.0002, "SPREAD": 0.0002}
MIN_SL = MAX_SL = ZONE_WIDTH = MERGE = NEAR_DIST = BUF = SPREAD = 0.0
PAIR = "BTCUSDT"
ACTIVE_DAYS = (5, 6)         # HANYA Sabtu (5) dan Minggu (6) WIB
QUIET_HOURS = range(2, 7)    # 02.00 - 06.59 WIB tanpa notifikasi
BINANCE_URLS = ["https://data-api.binance.vision/api/v3/klines",
                "https://api.binance.com/api/v3/klines"]


def set_sizes(price):
    global MIN_SL, MAX_SL, ZONE_WIDTH, MERGE, NEAR_DIST, BUF, SPREAD
    MIN_SL, MAX_SL = price * PCT["MIN_SL"], price * PCT["MAX_SL"]
    ZONE_WIDTH, MERGE = price * PCT["ZONE_WIDTH"], price * PCT["MERGE"]
    NEAR_DIST, BUF = price * PCT["NEAR_DIST"], price * PCT["BUF"]
    SPREAD = float(os.getenv("SPREAD") or price * PCT["SPREAD"])


MINUTES = {"5m": 5, "30m": 30, "1h": 60}
TF_PLAN = {"5m": (3000, 0), "30m": (1500, 300), "1h": (1500, 300)}   # (jumlah awal, jeda ambil ekor detik)
FRAMES, FRAME_TS, HIST = {}, {}, {"val": None, "ts": 0.0}
KEYPOS = 0
REF = {"ts": 0.0, "val": None}


# ============================ HELPER ================================
def mask(text):
    out = str(text)
    for secret in [TELEGRAM_TOKEN, *GEMINI_KEYS, *CHARTIMG_KEYS, *TWELVEDATA_KEYS]:
        if secret:
            out = out.replace(secret, "***")
    return out


def log(level, msg):
    print(f"[{level}] {datetime.now(WIB):%H:%M:%S} {mask(msg)}", flush=True)


def num(value, default=np.nan):
    try:
        x = float(value)
        return x if np.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def fmt(price):
    return f"{price:,.2f}"


def esc(text, limit=250):
    return html.escape(str(text or "-")[:limit])


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump(state, fh)


def is_active(now):
    """Hanya Sabtu-Minggu (WIB), di luar jam tenang (02.00 - 06.59 WIB)."""
    t = now.astimezone(WIB)
    return t.weekday() in ACTIVE_DAYS and t.hour not in QUIET_HOURS


def poll_interval():
    return 60.0


def session_now(now):
    hour = now.astimezone(WIB).hour
    if 7 <= hour < 10:
        return "PAGI", "🌅 PAGI"
    if 14 <= hour < 17:
        return "SIANG", "☀️ SIANG (Eropa)"
    if 20 <= hour < 23:
        return "MALAM", "🌙 MALAM (AS)"
    return None, None


def is_dead_sideways(m5):
    """Akhir pekan sering sepi: 1 jam terakhir nyaris tidak bergerak."""
    recent = m5.tail(12)
    span = float(recent["High"].max() - recent["Low"].min())
    return span < 1.8 * atr(m5, 96) or span / float(m5["Close"].iloc[-1]) < 0.0012


# ============================ DATA ==================================
def make_frame(rows):
    df = pd.DataFrame(rows, columns=["ts", "Open", "High", "Low", "Close"]).dropna()
    df.index = pd.to_datetime(df.pop("ts"), unit="s", utc=True)
    df = df[~df.index.duplicated()].sort_index()
    return df


def fetch_candles(interval, total):
    """Candle BTC asli dari Binance (gratis, tanpa API key)."""
    error = "tidak diketahui"
    for url in BINANCE_URLS:
        try:
            rows, end = [], None
            while len(rows) < total:
                params = {"symbol": PAIR, "interval": interval, "limit": min(1000, total - len(rows))}
                if end:
                    params["endTime"] = end
                res = requests.get(url, params=params, timeout=20)
                if res.status_code != 200:
                    raise ValueError(f"HTTP {res.status_code}")
                page = res.json()
                if not page:
                    break
                rows = [[int(k[0]) / 1000] + [num(x) for x in k[1:5]] for k in page] + rows
                end = int(page[0][0]) - 1
            return make_frame(rows)
        except (requests.RequestException, ValueError, KeyError, TypeError, IndexError) as exc:
            error = mask(exc)
            log("WARN", f"Binance {interval} {url.split('/')[2]} gagal: {error}")
    raise RuntimeError(f"Harga BTC asli tidak bisa diambil: {error}")


def get_reference():
    """Harga pembanding dari bursa lain (Coinbase, cadangan Kraken), disimpan 4 menit."""
    if REF["val"] and time.time() - REF["ts"] < 240:
        return REF["val"]
    sources = (("https://api.coinbase.com/v2/prices/BTC-USD/spot", lambda j: j["data"]["amount"]),
               ("https://api.kraken.com/0/public/Ticker?pair=XBTUSD",
                lambda j: j["result"]["XXBTZUSD"]["c"][0]))
    for url, pick in sources:
        try:
            res = requests.get(url, timeout=15)
            res.raise_for_status()
            price = num(pick(res.json()))
            if price > 1000:
                REF.update(ts=time.time(), val=price)
                return price
        except (requests.RequestException, ValueError, KeyError, TypeError, IndexError) as exc:
            log("WARN", f"Harga pembanding gagal: {exc}")
    return REF["val"] if time.time() - REF["ts"] < 900 else None


def load_market(now):
    """Candle BTC asli. Jika basi atau tidak cocok dengan pembanding, tidak ada sinyal."""
    raw = get_frames()
    if min(len(v) for v in raw.values()) < 250:
        raise RuntimeError("Data candle kurang")
    age = (now - raw["5m"].index[-1].to_pydatetime()).total_seconds() / 60
    if age > 15:
        raise RuntimeError(f"Data basi {age:.0f} menit")
    price = float(raw["5m"]["Close"].iloc[-1])
    reference = get_reference()
    if reference and abs(price - reference) > MAX_DIFF * price:
        raise RuntimeError(f"Harga tidak cocok: Binance {price:.2f} vs pembanding {reference:.2f}")
    data = {}
    for tf, df in raw.items():
        df = df + BROKER_OFFSET
        closed = df.index + pd.Timedelta(minutes=MINUTES[tf]) <= pd.Timestamp(now)
        data[tf] = df[closed]
        if tf == "5m":
            data["live"] = df[~closed]
    data["price"] = price + BROKER_OFFSET
    data["verified"] = bool(reference)
    set_sizes(data["price"])
    log("INFO", f"BTC {price:.2f} (pembanding: {reference or 'tidak ada'})")
    return data


def resample(df, rule):
    out = df.resample(rule).agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"})
    return out.dropna()


def get_frames():
    """Riwayat diambil sekali. Setelah itu hanya candle terbaru yang ditambahkan (hemat kuota API)."""
    now = time.time()
    out = {}
    for tf, (total, every) in TF_PLAN.items():
        if tf not in FRAMES:
            FRAMES[tf], FRAME_TS[tf] = fetch_candles(tf, total), now
        elif now - FRAME_TS[tf] >= every:
            tail, old = fetch_candles(tf, 12), FRAMES[tf]
            FRAMES[tf] = pd.concat([old[~old.index.isin(tail.index)], tail]).sort_index().tail(total + 300)
            FRAME_TS[tf] = now
        out[tf] = FRAMES[tf].copy()
    return out


def daily_bars(h1):
    """Candle harian kripto berganti pukul 00.00 UTC."""
    return resample(h1, "1D")


# ============================ ANALISIS ==============================
def atr(df, period=14):
    prev = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - prev).abs(),
                    (df["Low"] - prev).abs()], axis=1).max(axis=1)
    value = num(tr.tail(period).mean(), 0.0)
    return value if value > 0 else 1.0


def sacred_lines(df, tf, max_lines=6):
    """Garis Sakti Bang Ran: harga tempat paling banyak tepi body candle berkumpul."""
    a = atr(df)
    body = df[["Open", "Close"]].to_numpy()
    prices = np.concatenate([body.max(axis=1), body.min(axis=1)])
    ids = np.concatenate([np.arange(len(df))] * 2)
    order = np.argsort(prices)
    prices, ids = prices[order], ids[order]
    ends = np.searchsorted(prices, prices + 0.3 * a, side="right")
    cand = sorted(((int(j - i), i, j) for i, j in enumerate(ends) if j - i >= 3), reverse=True)
    chosen = []
    for _, i, j in cand:
        price = float(np.median(prices[i:j]))
        if all(abs(price - c["price"]) > 1.2 * a for c in chosen):
            chosen.append({"price": price, "touches": len(set(ids[i:j])), "tf": tf})
        if len(chosen) >= max_lines:
            break
    best = max((c["touches"] for c in chosen), default=1)
    for c in chosen:
        r = c["touches"] / best
        c["power"] = "KUAT" if r >= 0.75 else "SEDANG" if r >= 0.5 else "LEMAH"
    return chosen


def snd_zones(df, tf):
    """SnD: base kecil lalu impuls. Zona yang sudah ditembus close dibuang.
    FRESH hanya jika harga belum pernah kembali menyentuhnya."""
    a = atr(df)
    o, h, lw, c = (df[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    zones = []
    for i in range(20, len(df) - 2):
        move = c[i + 1] - o[i + 1]
        if abs(c[i] - o[i]) > 0.7 * a or abs(move) < 1.2 * a:
            continue
        lo, hi = float(lw[i]), float(h[i])
        if move > 0:
            if (c[i + 2:] < lo).any():
                continue
            kind, side = "DEMAND", "BUY"
            bos = c[i + 1:i + 4].max() > h[i - 20:i].max()
            touched = (lw[i + 3:] <= hi).any()
        else:
            if (c[i + 2:] > hi).any():
                continue
            kind, side = "SUPPLY", "SELL"
            bos = c[i + 1:i + 4].min() < lw[i - 20:i].min()
            touched = (h[i + 3:] >= lo).any()
        status = ("SUDAH DITES" if touched else "FRESH") + (" + BOS" if bos else "")
        zones.append({"kind": kind, "side": side, "lo": lo, "hi": hi, "tf": tf, "status": status,
                      "fresh": not touched, "bos": bool(bos), "start": i})
    price = float(c[-1])
    out = []
    for kind in ("DEMAND", "SUPPLY"):
        pool = [z for z in zones if z["kind"] == kind and (z["fresh"] or z["bos"])]
        pool.sort(key=lambda z: abs((z["lo"] + z["hi"]) / 2 - price))
        out += pool[:3]
    return out


def swings(df, k=3):
    h, lw = df["High"].to_numpy(), df["Low"].to_numpy()
    highs = [i for i in range(k, len(df) - k) if h[i] == h[i - k:i + k + 1].max()]
    lows = [i for i in range(k, len(df) - k) if lw[i] == lw[i - k:i + k + 1].min()]
    return highs, lows


def channel(df, length=80):
    """Garis tren miring (channel) beserta garis tengah 50%."""
    part = df.tail(length)
    x = np.arange(len(part))
    slope, icpt = np.polyfit(x, part["Close"].to_numpy(), 1)
    base = slope * x + icpt
    upper = base + (part["High"].to_numpy() - base).max()
    lower = base + (part["Low"].to_numpy() - base).min()
    drift = slope * len(part) / atr(df)
    trend = "NAIK" if drift > 2 else "TURUN" if drift < -2 else "DATAR"
    return {"upper": upper, "lower": lower, "mid": (upper + lower) / 2, "trend": trend}


def study(df, tf):
    """Semua unsur satu timeframe."""
    highs, lows = swings(df)
    h, lw, n = df["High"].to_numpy(), df["Low"].to_numpy(), len(df)

    def trendline(idx, series):
        if len(idx) < 2:
            return None
        i, j = idx[-2], idx[-1]
        slope = (series[j] - series[i]) / (j - i)
        return {"i": i, "yi": float(series[i]), "slope": float(slope), "now": float(series[j] + slope * (n - j))}

    trend = "DATAR"
    if len(highs) >= 2 and len(lows) >= 2:
        up_h, up_l = h[highs[-1]] > h[highs[-2]], lw[lows[-1]] > lw[lows[-2]]
        if up_h and up_l:
            trend = "NAIK"
        elif not up_h and not up_l:
            trend = "TURUN"
    if trend == "DATAR":
        mean = float(df["Close"].tail(50).mean())
        gap = float(df["Close"].iloc[-1]) - mean
        trend = "NAIK" if gap > atr(df) else "TURUN" if gap < -atr(df) else "DATAR"
    part = df.tail(100)
    top, bottom = float(part["High"].max()), float(part["Low"].min())
    up = int(part["Low"].to_numpy().argmin()) < int(part["High"].to_numpy().argmax())
    return {"df": df, "channel": channel(df), "tf": tf, "a": atr(df), "trend": trend,
            "lines": sacred_lines(df, tf), "zones": snd_zones(df, tf),
            "res_line": trendline(highs, h), "sup_line": trendline(lows, lw),
            "swing_high": [float(h[i]) for i in highs[-6:]], "swing_low": [float(lw[i]) for i in lows[-6:]],
            "fibo": (bottom + 1.618 * (top - bottom)) if up else (top - 1.618 * (top - bottom)),
            "fibo_dir": "NAIK" if up else "TURUN"}


def pattern(df):
    """Nama pola candle tutup terakhir."""
    d, p = df.iloc[-1], df.iloc[-2]
    rng = max(d["High"] - d["Low"], 0.01)
    body = abs(d["Close"] - d["Open"])
    up, down = d["High"] - max(d["Open"], d["Close"]), min(d["Open"], d["Close"]) - d["Low"]
    bull = d["Close"] > d["Open"]
    if bull and p["Close"] < p["Open"] and d["Close"] >= p["Open"] and d["Open"] <= p["Close"]:
        return "BULLISH ENGULFING"
    if not bull and p["Close"] > p["Open"] and d["Close"] <= p["Open"] and d["Open"] >= p["Close"]:
        return "BEARISH ENGULFING"
    if d["High"] <= p["High"] and d["Low"] >= p["Low"]:
        return "INSIDE BAR"
    if body <= 0.1 * rng:
        return "DOJI"
    if down >= 2 * body and down > 2 * up:
        return "PIN BAR BAWAH"
    if up >= 2 * body and up > 2 * down:
        return "PIN BAR ATAS"
    return "CANDLE BULLISH" if bull else "CANDLE BEARISH"


def build_areas(h4, m30, m5_zones, ref):
    """Area scalping sempit: gabungan SnD, Garis Sakti, garis tren, dan SnR M30/H4."""
    items = []
    for st in (m30, h4):
        tf = st["tf"]
        for z in st["zones"]:
            score = (2 if z["fresh"] else 1) + z["bos"] + (tf == "H4")
            items.append((z["side"], z["hi"] if z["side"] == "BUY" else z["lo"], score,
                          f"SnD {tf} {z['status']}"))
        for l in st["lines"]:
            if l["power"] != "LEMAH":
                items.append(("BUY" if l["price"] < ref else "SELL", l["price"],
                              2 if l["power"] == "KUAT" else 1, f"Garis Sakti {tf} {l['power']}"))
    for key, side, label in (("sup_line", "BUY", "Garis Tren M30"), ("res_line", "SELL", "Garis Tren M30")):
        if m30[key]:
            items.append((side, m30[key]["now"], 1, label))
    items += [("BUY", p, 1, "Support M30") for p in m30["swing_low"] if p < ref]
    items += [("SELL", p, 1, "Resisten M30") for p in m30["swing_high"] if p > ref]

    areas = []
    for side in ("BUY", "SELL"):
        sign = 1 if side == "BUY" else -1
        pool = sorted((x for x in items if x[0] == side), key=lambda x: -sign * x[1])
        groups = []
        for item in pool:
            if groups and abs(groups[-1][0][1] - item[1]) <= MERGE:
                groups[-1].append(item)
            else:
                groups.append([item])
        for group in groups:
            labels = {}
            for _, _, score, label in group:
                labels[label] = max(score, labels.get(label, 0))
            total = sum(labels.values())
            if total < 2:
                continue
            level = group[0][1]
            near_edge = level + sign * BUF
            far_edge = near_edge - sign * ZONE_WIDTH
            lo, hi = sorted((near_edge, far_edge))
            names = list(labels)
            if any(z["side"] == side and z["lo"] <= hi and z["hi"] >= lo for z in m5_zones):
                names.append("SnD M5")
                total += 1
            areas.append({"side": side, "lo": lo, "hi": hi, "level": near_edge,
                          "score": total, "labels": names})
    return areas


def make_setup(area, entry, levels, areas, a5, sl=None):
    """SL mengikuti persentase harga BTC. TP memakai level nyata di chart atau proyeksi."""
    side = area["side"]
    sign = 1 if side == "BUY" else -1
    if sl is None:
        risk = min(MAX_SL, max(MIN_SL, ZONE_WIDTH + BUF, 1.2 * a5))
        sl = entry - sign * risk
    risk = (entry - sl) * sign
    if not 0 < risk <= MAX_SL + 0.01:
        return None
    against = [a["level"] for a in areas if a["side"] != side]
    ahead = sorted({round(t, 2) for t in levels + against if (t - entry) * sign > 0},
                   key=lambda t: abs(t - entry))
    narrow = any(a["side"] != side and a["score"] >= 3 and 0 < (a["level"] - entry) * sign < risk
                 for a in areas)
    first = next((t for t in ahead if 1.2 * risk <= abs(t - entry) <= 2.5 * risk), None)
    tp1 = first if first is not None else entry + sign * 1.5 * risk
    low2 = max(2 * risk, abs(tp1 - entry) + 0.5 * risk)
    second = next((t for t in ahead if low2 <= abs(t - entry) <= 5 * risk), None)
    tp2 = second if second is not None else entry + sign * max(3 * risk, abs(tp1 - entry) + risk)
    return {"side": side, "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2, "risk": risk, "area": area,
            "tp1_src": "level chart" if first is not None else "proyeksi",
            "tp2_src": "level chart" if second is not None else "proyeksi", "narrow": narrow}


def flip_setup(area, levels, areas, a5):
    """Banting setir: area jebol, masuk berlawanan saat harga kembali mengetes."""
    other = "SELL" if area["side"] == "BUY" else "BUY"
    edge = area["lo"] if other == "SELL" else area["hi"]
    flipped = dict(area, side=other, level=edge)
    return make_setup(flipped, edge, levels, [a for a in areas if a is not area], a5)


def confirm(candle, area):
    """M5 menyentuh area lalu tutup memantul dengan ekor penolakan."""
    o, h, lw, c = (float(candle[k]) for k in ("Open", "High", "Low", "Close"))
    rng = max(h - lw, 0.01)
    if area["side"] == "BUY":
        return lw <= area["hi"] and c > o and c >= area["level"] and (min(o, c) - lw) >= 0.25 * rng
    return h >= area["lo"] and c < o and c <= area["level"] and (h - max(o, c)) >= 0.25 * rng


def levels_of(h4, m30):
    out = []
    for st in (h4, m30):
        out += [l["price"] for l in st["lines"]] + st["swing_high"] + st["swing_low"]
    return out


def daily_pattern(daily):
    done = daily.iloc[:-1]
    closed = done["Close"]
    return pattern(done), "NAIK" if closed.iloc[-1] > closed.tail(20).mean() else "TURUN"


MIN_SCORE = 3          # hanya area dengan skor tumpukan unsur >= ini yang dikirim sebagai sinyal


def entry_setup(area, candle, levels, areas, a5):
    """Entry setelah M5 tutup menolak area. SL di balik ekor candle dan sisi jauh area."""
    side = area["side"]
    sign = 1 if side == "BUY" else -1
    price = float(candle["Close"])
    tip = float(candle["Low"] if side == "BUY" else candle["High"])
    distal = area["lo"] if side == "BUY" else area["hi"]
    sl = (min(tip, distal) if side == "BUY" else max(tip, distal)) - sign * BUF
    if (price - sl) * sign < MIN_SL:
        sl = price - sign * MIN_SL
    return make_setup(area, price, levels, areas, a5, sl)


def analyze(data):
    m5, price = data["5m"], data["price"]
    st = {"H4": study(resample(data["1h"], "4h").tail(200), "H4"),
          "M30": study(data["30m"].tail(300), "M30"),
          "M5": study(m5.tail(300), "M5")}
    a5 = atr(m5)
    last = m5.iloc[-1]
    recent = pd.concat([m5.tail(2), data["live"].tail(1)])
    areas = build_areas(st["H4"], st["M30"], st["M5"]["zones"], float(m5["Close"].iloc[-6]))
    levels = levels_of(st["H4"], st["M30"])
    daily = daily_bars(data["1h"])
    levels += [float(daily.iloc[-2]["High"]), float(daily.iloc[-2]["Low"])]
    main_trend = st["H4"]["trend"] if st["H4"]["trend"] != "DATAR" else st["M30"]["trend"]
    info = {"st": st, "a5": a5, "areas": areas, "levels": levels, "plans": {}, "status": [],
            "daily": daily, "trend": main_trend, "sideways": is_dead_sideways(m5)}

    for area in sorted(areas, key=lambda a: (abs(a["level"] - price), -a["score"])):
        side = area["side"]
        sign = 1 if side == "BUY" else -1
        distance = (price - area["level"]) * sign
        if abs(distance) > 15 * ZONE_WIDTH:
            continue
        plan = make_setup(area, area["level"], levels, areas, a5)
        if not plan:
            continue
        tag_structure(plan, info)
        distal = area["lo"] if side == "BUY" else area["hi"]
        touched = bool(recent["Low"].min() <= area["hi"] and recent["High"].max() >= area["lo"])
        touched_last = bool(last["Low"] <= area["hi"] and last["High"] >= area["lo"])
        confirmed = touched_last and confirm(last, area)
        broke = (price - distal) * sign < -BUF
        run = (price - float(m5["Close"].iloc[-7])) * (1 if side == "SELL" else -1)
        flip = flip_setup(area, levels, areas, a5) if broke else None
        info["status"].append({
            "area": area, "key": f"{side}{round(area['level'] / (2 * MERGE))}", "distance": distance,
            "plan": plan, "touched": touched, "broke": broke, "confirmed": confirmed,
            "entry": entry_setup(area, last, levels, areas, a5) if confirmed else None,
            "flip": flip if flip and not flip["narrow"] else None,
            "momentum": bool(run > 3 * a5), "candle_ts": float(last.name.timestamp())})
        if side not in info["plans"] and distance >= 0:
            info["plans"][side] = plan
    return info


def decide(info, state, now):
    """Ubah keadaan harga menjadi sinyal. Tiap area punya fase sendiri."""
    boxes = state.setdefault("areas", {})
    stamp = now.timestamp()
    out = []
    for st in info["status"]:
        if st["area"]["score"] < MIN_SCORE:
            continue
        box = boxes.setdefault(st["key"], {"phase": "idle", "ts": 0, "conf": 0})
        if abs(st["distance"]) > 2 * NEAR_DIST and not st["touched"]:
            box["phase"] = "idle"
        kind = setup = None
        if st["broke"] and st["flip"] and box["phase"] != "broke":
            kind, setup, box["phase"] = "TEMBUS", st["flip"], "broke"
        elif st["confirmed"] and st["entry"] and box["conf"] != st["candle_ts"]:
            kind, setup, box["phase"], box["conf"] = "KONFIRMASI", st["entry"], "touched", st["candle_ts"]
        elif st["touched"] and not st["broke"] and box["phase"] in ("idle", "near")                 and stamp - box["ts"] >= 300:
            kind, setup, box["phase"] = "SENTUH", st["plan"], "touched"
        elif 0 < st["distance"] <= max(NEAR_DIST, 1.5 * info["a5"]) and box["phase"] == "idle"                 and stamp - box["ts"] >= 300:
            kind, setup, box["phase"] = "DEKAT", st["plan"], "near"
        if kind:
            box["ts"] = stamp
            setup["momentum"] = st["momentum"]
            setup["candle_ts"] = st["candle_ts"]
            out.append((kind, setup))
    order = {"TEMBUS": 0, "KONFIRMASI": 1, "SENTUH": 2, "DEKAT": 3}
    return sorted(out, key=lambda e: (order[e[0]], -e[1]["area"]["score"]))


def tag_structure(setup, info):
    """Tandai jika SL scalping berada di dalam zona SnD."""
    side, sign = setup["side"], 1 if setup["side"] == "BUY" else -1
    area = setup["area"]
    far = [z["lo" if side == "BUY" else "hi"] for k in ("M30", "H4") for z in info["st"][k]["zones"]
           if z["side"] == side and z["lo"] <= area["hi"] and z["hi"] >= area["lo"]]
    if far:
        edge = min(far) if side == "BUY" else max(far)
        if (setup["sl"] - edge) * sign > 0:
            setup["sl_inside"] = edge
    return setup


def counter_trend(info, side):
    return (info["trend"] == "NAIK" and side == "SELL") or (info["trend"] == "TURUN" and side == "BUY")


# ============================ UJI RIWAYAT ===========================
def replay(data):
    """Putar ulang aturan entry (M5 tutup memantul di area) tanpa melihat masa depan."""
    m5, m30, h1 = data["5m"], data["30m"], data["1h"]
    highs, lows = m5["High"].to_numpy(), m5["Low"].to_numpy()
    end30 = m30.index + pd.Timedelta(minutes=30)
    end1h = h1.index + pd.Timedelta(minutes=60)
    cache, box = -1, None
    stats = {"all": [0, 0, 0.0], "trend": [0, 0, 0.0]}
    busy = 0
    start = max(20, len(m5) - 2500)
    for i in range(start, len(m5) - 1):
        if i < busy:
            continue
        now = m5.index[i] + pd.Timedelta(minutes=5)
        n30, n1h = end30.searchsorted(now, "right"), end1h.searchsorted(now, "right")
        if n30 < 200 or n1h < 200:
            continue
        a5 = atr(m5.iloc[i - 19:i + 1])
        if n30 != cache:
            h4 = study(resample(h1.iloc[:n1h], "4h").tail(200), "H4")
            s30 = study(m30.iloc[:n30].tail(300), "M30")
            ref = float(s30["df"]["Close"].iloc[-1])
            areas = build_areas(h4, s30, snd_zones(m5.iloc[max(0, i - 299):i + 1], "M5"), ref)
            box = (areas, levels_of(h4, s30), h4["trend"] if h4["trend"] != "DATAR" else s30["trend"])
            cache = n30
        areas, levels, trend = box
        candle = m5.iloc[i]
        price = float(candle["Close"])
        for area in sorted(areas, key=lambda a: abs(a["level"] - price)):
            side = area["side"]
            sign = 1 if side == "BUY" else -1
            if area["score"] < MIN_SCORE or abs(price - area["level"]) > NEAR_DIST or not confirm(candle, area):
                continue
            s = entry_setup(area, candle, levels, areas, a5)
            if not s or s["narrow"]:
                continue
            for j in range(i + 1, min(i + 73, len(m5))):
                sl_hit = lows[j] <= s["sl"] if side == "BUY" else highs[j] >= s["sl"]
                tp_hit = highs[j] >= s["tp1"] if side == "BUY" else lows[j] <= s["tp1"]
                if sl_hit or tp_hit:
                    cost = SPREAD / s["risk"]
                    gain = -1 - cost if sl_hit else abs(s["tp1"] - price) / s["risk"] - cost
                    with_trend = (trend == "NAIK" and side == "BUY") or (trend == "TURUN" and side == "SELL")
                    for name in ["all"] + (["trend"] if with_trend else []):
                        stats[name][1 if sl_hit else 0] += 1
                        stats[name][2] += gain
                    busy = j + 1
                    break
            break
    stats["days"] = max((m5.index[-1] - m5.index[start]).days, 1)
    return stats


# ============================ GRAFIK ================================
BG, BULL, BEAR = "#000000", "#00f5e0", "#ff1fb4"
RED, TEAL, GOLD = "#ff5a5a", "#2fe6c0", "#ffd000"
BARS = {"H4": 110, "M30": 120, "M5": 100}


def draw_chart(data, info, setup, title, name):
    st = info["st"][name]
    full = st["df"]
    if name == "M5":
        full = pd.concat([full, data["live"].tail(1)])
    df = full.tail(BARS[name])
    n, a, price = len(df), st["a"], data["price"]
    offset = len(st["df"]) - (n - (1 if name == "M5" and len(data["live"]) else 0))
    fig, ax = plt.subplots(figsize=(14, 8))
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)
    lo, hi = float(df["Low"].min()), float(df["High"].max())
    if setup and name != "H4":
        lo, hi = min(lo, setup["sl"], setup["tp1"]), max(hi, setup["sl"], setup["tp1"])
        if name == "M5":
            lo, hi = min(lo, setup["tp2"]), max(hi, setup["tp2"])
    pad = (hi - lo) * 0.07
    lo, hi = lo - pad, hi + pad
    gap = (hi - lo) / 34
    right = n + int(n * 0.46)
    used = {"left": [], "mid": [], "right": []}

    def text(column, x, y, s, color, **kw):
        if lo < y < hi and all(abs(y - u) > gap for u in used[column]):
            used[column].append(y)
            ax.text(x, y, s, color=color, va="center", fontsize=9, zorder=6,
                    bbox={"facecolor": BG, "edgecolor": "none", "alpha": 0.8, "pad": 1}, **kw)

    for i, (o, h, lw, c) in enumerate(df[["Open", "High", "Low", "Close"]].to_numpy()):
        color = BULL if c >= o else BEAR
        ax.vlines(i, lw, h, color=color, linewidth=1.1, zorder=3)
        ax.add_patch(Rectangle((i - 0.34, min(o, c)), 0.68, max(abs(c - o), (hi - lo) / 900),
                               color=color, zorder=3))

    zones = st["zones"] + (info["st"]["M30"]["zones"] if name == "M5" else [])
    for z in zones:
        if z["hi"] > lo and z["lo"] < hi:
            color = TEAL if z["side"] == "BUY" else RED
            y0, y1 = max(z["lo"], lo), min(z["hi"], hi)
            ax.add_patch(Rectangle((n * 0.3, y0), right - n * 0.3, y1 - y0, facecolor=color,
                                   alpha=0.16, edgecolor=color, linewidth=1.2, zorder=1))
            text("mid", n * 0.32, (y0 + y1) / 2,
                 f"{z['kind'].title()} Zone {z['tf']} ({z['lo']:.2f} - {z['hi']:.2f}) - {z['status']}", color)

    lines = st["lines"] + (info["st"]["M30"]["lines"] + info["st"]["H4"]["lines"] if name == "M5" else [])
    for l in sorted(lines, key=lambda x: ("KUAT", "SEDANG", "LEMAH").index(x["power"])):
        if lo < l["price"] < hi:
            color = {"KUAT": GOLD, "SEDANG": "#ff8c1a", "LEMAH": "#8f8f8f"}[l["power"]]
            ax.axhline(l["price"], color=color, linewidth=1.6 if l["power"] == "KUAT" else 0.9,
                       linestyle="--", zorder=2)
            text("left", 0, l["price"], f"Garis Sakti {l['tf']} {l['power']} ({l['price']:.2f})", color)

    ch = st["channel"]
    cx = np.arange(len(ch["upper"])) + len(st["df"]) - len(ch["upper"]) - offset
    for part_name, style, width in (("upper", "-", 1.0), ("mid", ":", 1.0), ("lower", "-", 1.0)):
        ax.plot(cx[cx >= 0], ch[part_name][cx >= 0], color="#4d9fff", linestyle=style, linewidth=width,
                alpha=0.85, zorder=2)
    for part_name, label in (("upper", "Channel atas"), ("mid", "Channel 50%"), ("lower", "Channel bawah")):
        text("mid", n + 1, float(ch[part_name][-1]), label, "#4d9fff")

    for key, color, label in (("res_line", "#ffffff", "Tren Atas"), ("sup_line", "#fff35c", "Tren Bawah")):
        t = st[key]
        if t:
            x0 = max(t["i"] - offset, 0)
            y0 = t["yi"] + t["slope"] * (x0 + offset - t["i"])
            y1 = y0 + t["slope"] * (n + 4 - x0)
            ax.plot([x0, n + 4], [y0, y1], color=color, linewidth=1.5, zorder=4)
            text("mid", n + 5, y1, label, color)
    if lo < st["fibo"] < hi:
        ax.axhline(st["fibo"], color="#b77bff", linewidth=1, linestyle=":")
        text("right", right - 1, st["fibo"], f"Fibo 161.8 ({st['fibo']:.2f})", "#b77bff", ha="right")

    if setup and name != "H4":
        area, sign = setup["area"], 1 if setup["side"] == "BUY" else -1
        ax.add_patch(Rectangle((n - 14, area["lo"]), right - n + 14, area["hi"] - area["lo"],
                               facecolor=GOLD, alpha=0.6, edgecolor="#ffffff", linewidth=2, zorder=2))
        used["right"].append(setup["entry"])
        ax.text(right - 1, setup["entry"], f"◆ AREA {setup['side']} {area['lo']:.2f}-{area['hi']:.2f}",
                color="#000000", ha="right", va="center", fontsize=9, fontweight="bold", zorder=7,
                bbox={"facecolor": GOLD, "edgecolor": "#ffffff", "pad": 3})
        for value, label, color in ((setup["sl"], "SL", "#ff2d55"), (setup["tp1"], "TP1", "#39ff14"),
                                    (setup["tp2"], "TP2", "#39ff14")):
            if lo < value < hi:
                ax.hlines(value, n - 14, right, color=color, linewidth=2, zorder=5)
        spot_sl = setup["entry"] - sign * max(setup["risk"], gap)
        spot1 = setup["entry"] + sign * max(abs(setup["tp1"] - setup["entry"]), gap)
        spot2 = spot1 + sign * max(abs(setup["tp2"] - setup["tp1"]), gap)
        for spot, value, label, color in ((spot_sl, setup["sl"], "SL", "#ff2d55"),
                                          (spot1, setup["tp1"], "TP1", "#39ff14"),
                                          (spot2, setup["tp2"], "TP2", "#39ff14")):
            used["right"].append(spot)
            ax.text(right - 1, spot, f"{label} {value:.2f}", color=color, ha="right", va="center",
                    fontsize=9, fontweight="bold", zorder=7, clip_on=True,
                    bbox={"facecolor": BG, "edgecolor": color, "pad": 1.5})
        if name == "M5":
            def arrow(x0, y0, x1, y1, color, style, bend):
                ax.annotate("", xy=(x1, y1), xytext=(x0, y0), zorder=8,
                            arrowprops={"arrowstyle": "-|>", "color": color, "lw": 2.2, "linestyle": style,
                                        "connectionstyle": f"arc3,rad={bend}"})
            step = n * 0.085
            arrow(n - 1, price, n + step, setup["entry"], "#ffffff", "-", -0.25 * sign)
            arrow(n + step, setup["entry"], n + 2 * step, setup["tp1"], "#39ff14", "-", 0.2 * sign)
            arrow(n + step, setup["entry"], n + 2 * step, setup["sl"] - sign * setup["risk"] * 0.4,
                  BEAR, "--", -0.2 * sign)

    ax.axhline(price, color="#26a69a", linewidth=1)
    ax.text(right + 0.5, price, f" {price:.2f} ", color="#ffffff", va="center", fontsize=10,
            fontweight="bold", clip_on=False, bbox={"facecolor": "#26a69a", "edgecolor": "none"})
    ax.text(0.01, 0.985, f"BTCUSD, {name}\nTren {name}: {st['trend']}", transform=ax.transAxes,
            color="#ffffff", fontsize=13, fontweight="bold", va="top",
            bbox={"facecolor": BG, "edgecolor": "none", "alpha": 0.8})
    ax.set_title(f"◆ {title} | {datetime.now(WIB):%d/%m %H:%M} WIB ◆", color=GOLD, fontsize=13,
                 fontweight="bold")
    step = max(n // 7, 1)
    ax.set_xticks(range(0, n, step))
    stamp = "%d/%m %H:%M" if name != "M5" else "%H:%M"
    ax.set_xticklabels([t.astimezone(WIB).strftime(stamp) for t in df.index[::step]])
    ax.set_xlim(-1, right)
    ax.set_ylim(lo, hi)
    ax.yaxis.tick_right()
    ax.tick_params(colors="#e8e8e8", labelsize=9)
    ax.grid(color="#3a3f4b", linewidth=0.6, linestyle="--", alpha=0.7)
    for spine in ax.spines.values():
        spine.set_color("#5a6070")
    path = os.path.join(BASE_DIR, f"chart_{name}.png")
    fig.savefig(path, dpi=150, bbox_inches="tight", facecolor=BG)
    plt.close(fig)
    return path


# ============================ PESAN =================================
LESSON = {
    "H4": "H4 adalah arah besar. Melawannya seperti berenang melawan arus: boleh, tapi target pendek.",
    "M30": "M30 tempat mencari area. Makin banyak unsur bertumpuk di satu harga, makin layak diperhatikan.",
    "M5": "M5 hanya untuk pemicu. Cari ekor penolakan atau candle engulfing tepat di area, bukan di tengah jalan.",
    "DEKAT": "Menunggu di area membuat SL bisa kecil. Mengejar harga di tengah jalan membuat SL jauh.",
    "SENTUH": "Sentuhan belum berarti pantulan. Tunggu M5 tutup: ekor panjang menolak area adalah tanda awal.",
    "TEMBUS": "Area yang jebol sering berganti peran: support jadi resisten. Tunggu harga kembali mengetesnya.",
    "KONFIRMASI": "Entry valid = harga menyentuh area LALU candle M5 tutup menolak (ekor panjang). SL di balik ekor, bukan di tengah zona.",
    "BRIEFING": "Buat rencana sebelum harga sampai. Kalau harga tidak datang ke area, tidak trading juga keputusan.",
}


def tf_caption(data, info, name):
    st, price = info["st"][name], data["price"]
    df = st["df"]
    last = df.iloc[-1]
    out = [f"💠 <b>TIMEFRAME {name}</b> | Harga <b>{fmt(price)}</b>",
           f"🕯 O {fmt(last['Open'])} H {fmt(last['High'])} L {fmt(last['Low'])} C <b>{fmt(last['Close'])}</b>",
           f"📈 Tren: <b>{st['trend']}</b> | Pola: <b>{pattern(df)}</b>"]
    above = sorted((l for l in st["lines"] if l["price"] > price), key=lambda l: l["price"])[:2]
    below = sorted((l for l in st["lines"] if l["price"] <= price), key=lambda l: -l["price"])[:2]
    out += [f"🔴 Garis Sakti atas {fmt(l['price'])} ({l['power']})" for l in reversed(above)]
    out += [f"🟢 Garis Sakti bawah {fmt(l['price'])} ({l['power']})" for l in below]
    for z in sorted(st["zones"], key=lambda z: abs((z["lo"] + z["hi"]) / 2 - price))[:2]:
        out.append(f"{'🟩' if z['side'] == 'BUY' else '🟥'} {z['kind']} {fmt(z['lo'])}-{fmt(z['hi'])} "
                   f"<b>{z['status']}</b>")
    for key, label in (("res_line", "Tren atas"), ("sup_line", "Tren bawah")):
        if st[key]:
            out.append(f"📐 {label}: {fmt(st[key]['now'])}")
    ch = st["channel"]
    out.append(f"🔷 Channel 80 candle ({ch['trend']}): atas {fmt(ch['upper'][-1])} | 50% {fmt(ch['mid'][-1])} | "
               f"bawah {fmt(ch['lower'][-1])}")
    out.append(f"🔮 Fibo 161.8 ({st['fibo_dir']}): {fmt(st['fibo'])}")
    out.append(f"🎓 <i>{LESSON[name]}</i>")
    return "\n".join(out)


def lot_line(dr, d1, d2):
    return "💰 Hitung lot dari jarak SL di atas. Cek nilai rugi SL di MT5 sebelum entry (kontrak BTC tiap broker berbeda)."


def setup_block(s, title, info):
    area, side = s["area"], s["side"]
    d1, d2, dr = abs(s["tp1"] - s["entry"]), abs(s["tp2"] - s["entry"]), s["risk"]
    out = [f"<b>{title}</b>"]
    if counter_trend(info, side):
        out += ["🔴🔴🔴 <b>PERINGATAN: MELAWAN TREN BESAR</b> 🔴🔴🔴",
                f"Tren utama {info['trend']}. Target pendek saja, keluar penuh di TP1."]
    if s["narrow"]:
        out.append("⚠️ Ada area lawan sangat dekat: ruang profit sempit, sebaiknya LEWATI")
    out += ["🟨🟨🟨🟨🟨🟨🟨🟨🟨🟨",
            f"<blockquote>💎 <b>AREA FINAL ENTRY {side}</b> {'🟢' if side == 'BUY' else '🔴'}\n"
            f"💎 <b>{fmt(area['lo'])} — {fmt(area['hi'])}</b></blockquote>",
            "🟦🟦🟦🟦🟦🟦🟦🟦🟦🟦",
            f"🛑 SL: <code>{fmt(s['sl'])}</code> (${dr:,.0f})",
            f"✅ TP1: <code>{fmt(s['tp1'])}</code> (+${d1:,.0f}, RR 1:{d1 / dr:.1f}, {s['tp1_src']}) → SL ke BEP",
            f"🚀 TP2: <code>{fmt(s['tp2'])}</code> (+${d2:,.0f}, RR 1:{d2 / dr:.1f}, {s['tp2_src']})",
            f"🧱 Alasan area: {esc(', '.join(area['labels']))}",
            lot_line(dr, d1, d2)]
    if s.get("sl_inside"):
        out.append(f"⚠️ SL ${dr:.2f} lebih ketat dari ujung zona ({fmt(s['sl_inside'])}). Ekor candle bisa "
                   "menyentuh SL lalu berbalik. Masuk hanya jika M5 tutup menolak area.")
    return out


def history_block(h):
    out = [f"📊 <b>UJI RIWAYAT {h['days']} HARI</b> (entry M5 konfirmasi, TP1 vs SL, spread ${SPREAD:,.0f})"]
    for key, label in (("all", "Semua sinyal"), ("trend", "Searah tren")):
        win, loss, r = h[key]
        total = win + loss
        if not total:
            out.append(f"{label}: belum ada contoh")
            continue
        out.append(f"{label}: {total}x | TP1 {win} | SL {loss} | {100 * win / total:.0f}% | "
                   f"{r:+.1f}R {'✅' if r > 0 else '⚠️ NEGATIF'}")
    if h["all"][2] <= 0:
        out.append("⚠️ Belakangan aturan ini merugi. Latihan demo dulu.")
    elif h["all"][0] + h["all"][1] < 30:
        out.append("⚠️ Sampel kecil, belum bisa jadi patokan")
    return out


def outlook(info, setup):
    buy, up = setup["side"] == "BUY", "naik" if setup["side"] == "BUY" else "turun"
    return ["🔮 <b>PERKIRAAN GERAK</b> (skenario, bukan kepastian)",
            f"1️⃣ Harga mengetes {fmt(setup['entry'])}, M5 menolak → {up} ke {fmt(setup['tp1'])} "
            f"lalu {fmt(setup['tp2'])}",
            f"2️⃣ M5 tembus {fmt(setup['area']['lo' if buy else 'hi'])} → area gagal, "
            f"jangan tahan posisi, tunggu retest untuk {'SELL' if buy else 'BUY'}"]


def ohlc_lines(data, count=5):
    out = ["🧾 <b>5 candle M5 tutup terakhir (jam UTC)</b>"]
    for stamp, row in data["5m"].tail(count).iterrows():
        out.append(f"<code>{stamp:%H:%M} O{row['Open']:.2f} H{row['High']:.2f} "
                   f"L{row['Low']:.2f} C{row['Close']:.2f}</code>")
    return out


def register_signal(state, setup, kind):
    state.setdefault("open", []).append({
        "side": setup["side"], "entry": setup["entry"], "sl": setup["sl"], "tp1": setup["tp1"],
        "tp2": setup["tp2"], "risk": setup["risk"], "ts": setup["candle_ts"] + 300,
        "seen": 0, "stage": 0})
    state["open"] = state["open"][-30:]


def _book(state, day, result, r):
    stats = state.setdefault("stats", {})
    for box in (stats.setdefault("days", {}).setdefault(day, {}), stats.setdefault("total", {})):
        box["n"] = box.get("n", 0) + (result != "EXP")
        box["exp"] = box.get("exp", 0) + (result == "EXP")
        box["sl"] = box.get("sl", 0) + (result == "SL")
        box["tp1"] = box.get("tp1", 0) + (result in ("TP1", "TP2"))
        box["tp2"] = box.get("tp2", 0) + (result == "TP2")
        box["r"] = round(box.get("r", 0.0) + r, 2)
    for old in sorted(stats["days"])[:-30]:
        del stats["days"][old]


def result_text(t, result, r):
    d1, d2 = abs(t["tp1"] - t["entry"]), abs(t["tp2"] - t["entry"])
    head = {"SL": f"❌ SL kena: rugi ${t['risk']:,.2f}",
            "TP1": f"✅ TP1 tercapai: +${d1:,.2f} (keluar penuh di TP1)",
            "TP2": f"🏆 TP2 tercapai: +${d2:,.2f} (TP1 +${d1:,.2f})",
            "EXP": "⚪ Kedaluwarsa 6 jam, tidak kena TP maupun SL (tidak dihitung)"}[result]
    return (f"📒 <b>HASIL SINYAL {t['side']}</b> entry {fmt(t['entry'])} | SL {fmt(t['sl'])} | "
            f"TP1 {fmt(t['tp1'])}\n{head}\nHasil: {r:+.2f}R")


def settle(state, data, now):
    keep, notes = [], []
    m5 = data["5m"]
    for t in state.get("open", []):
        sign = 1 if t["side"] == "BUY" else -1
        result = None
        for idx, row in m5[m5.index >= pd.Timestamp(t["ts"], unit="s", tz="UTC")].iterrows():
            stamp = idx.timestamp()
            if stamp <= t["seen"]:
                continue
            hi, lo = float(row["High"]), float(row["Low"])
            sl = t["sl"] if t["stage"] == 0 else t["entry"]
            hit_sl = lo <= sl if sign > 0 else hi >= sl
            hit1 = hi >= t["tp1"] if sign > 0 else lo <= t["tp1"]
            hit2 = hi >= t["tp2"] if sign > 0 else lo <= t["tp2"]
            if t["stage"] == 0:
                if hit_sl:
                    result = "SL"
                elif hit1:
                    t["stage"] = 1
                    result = "TP2" if hit2 else None
            elif hit_sl:
                result = "TP1"
            elif hit2:
                result = "TP2"
            t["seen"] = stamp
            if result:
                break
        if result is None and now.timestamp() - t["ts"] > 6 * 3600:
            result = "TP1" if t["stage"] else "EXP"
        if result is None:
            keep.append(t)
            continue
        cost = SPREAD / t["risk"]
        d1 = abs(t["tp1"] - t["entry"])
        r = 0.0 if result == "EXP" else (-1 - cost if result == "SL" else d1 / t["risk"] - cost)
        _book(state, f"{now.astimezone(WIB):%Y-%m-%d}", result, r)
        notes.append(result_text(t, result, r))
    state["open"] = keep
    return notes


def recap_text(state, day):
    stats = state.get("stats", {})
    today, total = stats.get("days", {}).get(day, {}), stats.get("total", {})

    def line(label, box):
        n = box.get("n", 0)
        if not n:
            return f"{label}: belum ada sinyal yang selesai"
        return (f"{label}: {n} sinyal | TP1 {box.get('tp1', 0)} (TP2 {box.get('tp2', 0)}) | "
                f"SL {box.get('sl', 0)} | {100 * box.get('tp1', 0) / n:.0f}% | {box.get('r', 0):+.1f}R")

    out = [f"📊 <b>REKAP HARIAN {BOT_NAME}</b> ({day})", line("Hari ini", today),
           line("Sejak bot jalan", total)]
    if today.get("exp"):
        out.append(f"⚪ {today['exp']} sinyal kedaluwarsa (tidak dihitung)")
    if state.get("open"):
        out.append(f"⏳ Masih terbuka: {len(state['open'])} sinyal")
    out.append("R = hasil jika keluar penuh di TP1, sudah dipotong spread.")
    if total.get("n", 0) and total.get("r", 0) < 0:
        out.append("⚠️ Total masih negatif. Lanjutkan di akun demo.")
    return "\n".join(out)


def build_message(kind, data, info, setup, events_news, history, ai, session):
    titles = {"DEKAT": "⏳ BERSIAP: HARGA MENDEKATI AREA",
              "SENTUH": "⚡ HARGA MENYENTUH AREA (M5 belum tutup)",
              "KONFIRMASI": "✅ M5 TUTUP MENOLAK AREA: ENTRY VALID SEKARANG",
              "TEMBUS": "🚨 BANTING SETIR: AREA DITEMBUS",
              "BRIEFING": f"📋 BRIEFING {session or 'MANUAL'}"}
    day, day_trend = daily_pattern(info["daily"])
    vol_status = "⚠️ SEPI / SIDEWAYS" if info.get("sideways") else "🟢 NORMAL"
    out = [f"💎 <b>{BOT_NAME} | {MARKET_TITLE}</b>",
           f"🕒 {datetime.now(WIB):%d-%m-%Y %H:%M} WIB | Harga <b>{fmt(data['price'])}</b>",
           f"<b>{titles[kind]}</b>",
           f"📅 Daily kemarin: <b>{day}</b> | Tren Daily {day_trend} | Volatilitas: <b>{vol_status}</b>",
           "📈 " + " | ".join(f"{k} <b>{v['trend']}</b>" for k, v in info["st"].items()),
           f"📡 {DATA_SOURCE}" + (" ✅ cocok pembanding" if data["verified"] else " ⚠️ belum diverifikasi")]
    if BROKER_OFFSET:
        out.append(f"🔧 Selisih broker {BROKER_OFFSET:+.2f} sudah dihitung")
    out += ohlc_lines(data)
    out.append("")
    if kind == "BRIEFING":
        if not info["plans"]:
            out.append("▫️ Belum ada area scalping dekat harga. Tunggu, jangan dipaksakan.")
        for side in ("BUY", "SELL"):
            if side in info["plans"]:
                out += setup_block(info["plans"][side], f"RENCANA {side}", info) + [""]
        if info["plans"]:
            near = min(info["plans"].values(), key=lambda s: abs(s["entry"] - data["price"]))
            out += outlook(info, near)
    else:
        label = {"TEMBUS": "ENTRY SAAT RETEST", "KONFIRMASI": "ENTRY SEKARANG"}.get(kind, "RENCANA (belum entry)")
        out += setup_block(setup, label, info)
        if setup.get("momentum") and kind in ("DEKAT", "SENTUH"):
            out.append("⚠️ Harga datang dengan dorongan kuat. Jangan entry sebelum M5 tutup menolak.")
        if kind == "SENTUH":
            out.append("⏳ Tunggu M5 tutup. Jika menolak area, pesan ✅ KONFIRMASI menyusul.")
        if kind == "KONFIRMASI":
            out.append(f"📍 Entry = harga tutup M5 {fmt(setup['entry'])}. SL di balik ekor candle.")
        out += [f"⏱ Cek harga broker sekarang. Jika sudah lari lebih dari ${ZONE_WIDTH:,.0f} dari entry, LEWATI.", ""]
        out += outlook(info, setup)
    out += [""] + history_block(history)
    out += ["", f"🎓 <b>PELAJARAN</b>: {LESSON[kind]}"]
    if ai:
        out.append(f"🤖 {esc(ai, 500)}")
    today = datetime.now(WIB).date()
    red = [e for e in events_news[0] if e["time"].date() == today]
    out += ["", "🗞 <b>Berita merah USD hari ini</b>"]
    if not events_news[1]:
        out.append("⚠️ Jadwal gagal diambil, cek manual")
    else:
        out += [f"🔴 {e['time']:%H:%M} {esc(e['title'], 60)}" for e in red] or ["✅ Tidak ada"]
    out += ["", "🛑 1 posisi saja. Tanpa averaging. Risiko 1-2%. Sinyal bukan jaminan profit."]
    return "\n".join(out)


def ask_gemini(data, info, kind, setup):
    facts = {"jenis": kind, "harga": round(data["price"], 2),
             "tren": {k: v["trend"] for k, v in info["st"].items()},
             "pola_m5": pattern(info["st"]["M5"]["df"]), "pola_m30": pattern(info["st"]["M30"]["df"])}
    if setup:
        facts["setup"] = {"arah": setup["side"], "alasan_area": setup["area"]["labels"],
                          "melawan_tren": counter_trend(info, setup["side"])}
    prompt = ("Kamu mentor scalping BTC/USD untuk trader yang sedang belajar. Dalam maksimal 3 kalimat "
              "bahasa Indonesia sederhana, jelaskan apa yang sedang dilakukan pasar dan apa yang perlu "
              "dilihat di candle M5 berikutnya. Jangan sebut angka harga dan jangan janjikan profit. "
              f"DATA: {json.dumps(facts, default=str)}")
    body = {"contents": [{"parts": [{"text": prompt}]}]}
    for model in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for n, key in enumerate(reversed(GEMINI_KEYS), 1):
            try:
                res = requests.post(url, json=body, headers={"x-goog-api-key": key}, timeout=30)
                if res.status_code == 200:
                    parts = res.json()["candidates"][0]["content"]["parts"]
                    out = "".join(p.get("text", "") for p in parts).strip()
                    if out:
                        log("INFO", f"Gemini OK: {model} key {n}")
                        return out.replace("*", "")
                log("WARN", f"Gemini {model} key {n}: HTTP {res.status_code}")
            except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
                log("WARN", f"Gemini {model} key {n}: {exc}")
    return None


def chartimg(setup, key):
    """Gambar TradingView BINANCE:BTCUSDT M5. Paket gratis: maks 3 garis."""
    body = {"symbol": "BINANCE:BTCUSDT", "interval": "5m", "theme": "dark",
            "timezone": "Asia/Jakarta", "width": 800, "height": 600}
    if setup:
        body["drawings"] = [
            {"name": "Horizontal Line", "input": {"price": round(setup[k] - BROKER_OFFSET, 2)},
             "override": {"lineColor": color, "lineWidth": 2}}
            for k, color in (("entry", "rgb(255,196,0)"), ("sl", "rgb(255,61,95)"),
                             ("tp1", "rgb(0,230,140)"))]
    res = requests.post("https://api.chart-img.com/v2/tradingview/advanced-chart",
                        json=body, headers={"x-api-key": key}, timeout=60)
    if res.status_code == 200 and res.headers.get("content-type", "").startswith("image"):
        return res.content
    raise ValueError(f"HTTP {res.status_code} {res.text[:150]}")


def tradingview_image(setup, path=os.path.join(BASE_DIR, "tradingview.png")):
    for n, key in enumerate(CHARTIMG_KEYS, 1):
        try:
            content = chartimg(setup, key)
            with open(path, "wb") as fh:
                fh.write(content)
            log("INFO", f"Chart-IMG OK key {n}")
            return path
        except (requests.RequestException, ValueError, OSError) as exc:
            log("WARN", f"Chart-IMG key {n}: {exc}")
        time.sleep(1.2)
    return None


def telegram(method, data, photo=None):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    for attempt in range(1, 4):
        try:
            if photo:
                with open(photo, "rb") as fh:
                    res = requests.post(url, data=data, files={"photo": fh}, timeout=60)
            else:
                res = requests.post(url, data=data, timeout=30)
            if res.status_code == 200:
                log("INFO", f"Telegram {method} OK")
                return True
            log("WARN", f"Telegram {method} HTTP {res.status_code}: {res.text[:200]}")
            if res.status_code == 400 and "parse_mode" in data:
                data = {k: v for k, v in data.items() if k != "parse_mode"}
                for field in ("text", "caption"):
                    if field in data:
                        data[field] = html.unescape(re.sub(r"<[^>]+>", "", data[field]))
                continue
            time.sleep(5)
        except (requests.RequestException, OSError) as exc:
            log("WARN", f"Telegram percobaan {attempt}: {exc}")
            time.sleep(3)
    return False


def get_news():
    try:
        res = requests.get(NEWS_URL, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        res.raise_for_status()
        out = [{"time": datetime.fromisoformat(i["date"]).astimezone(WIB), "title": i.get("title", "-")}
               for i in res.json() if i.get("country") == "USD" and i.get("impact") == "High"]
        log("INFO", f"Berita OK: {len(out)} berita merah minggu ini")
        return sorted(out, key=lambda e: e["time"]), True
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as exc:
        log("WARN", f"Berita gagal: {exc}")
        return [], False


# ============================ UTAMA ==================================
def send_text(text):
    chunk, ok = "", True
    for line in text.split("\n") + [None]:
        if line is None or (len(chunk) + len(line) > 3900 and "<blockquote>" not in chunk.split("</blockquote>")[-1]):
            ok = telegram("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": chunk, "parse_mode": "HTML"}) and ok
            chunk = ""
        if line is not None:
            chunk += line + "\n"
    return ok


def tv_allowed(kind):
    """Sabtu-Minggu khusus BTC, tidak bentrok dengan XAU/USD."""
    return kind in ("BRIEFING", "KONFIRMASI")


def send_alert(kind, data, info, setup, news, history, session):
    chart_setup = setup or min(info["plans"].values(), default=None,
                               key=lambda s: abs(s["entry"] - data["price"]))
    title = {"BRIEFING": "BRIEFING", "DEKAT": "BERSIAP", "SENTUH": "SENTUH AREA",
             "KONFIRMASI": "ENTRY VALID", "TEMBUS": "BANTING SETIR"}[kind]
    names = ("H4", "M30", "M5") if kind == "BRIEFING" else ("M30", "M5")
    for name in names:
        caption = tf_caption(data, info, name)
        try:
            path = draw_chart(data, info, chart_setup, title, name)
            sent = telegram("sendPhoto", {"chat_id": TELEGRAM_CHAT_ID, "caption": caption,
                                          "parse_mode": "HTML"}, path)
        except Exception as exc:
            log("ERROR", f"Gambar {name} gagal: {exc}")
            traceback.print_exc()
            sent = False
        if not sent:
            send_text(caption)
        time.sleep(1)
    tv = tradingview_image(chart_setup) if tv_allowed(kind) else None
    if tv:
        note = f"📺 TradingView {TV_SYMBOL} (pembanding harga)"
        if chart_setup:
            note += f" | garis Entry, SL, TP1 {chart_setup['side']}"
        telegram("sendPhoto", {"chat_id": TELEGRAM_CHAT_ID, "caption": note}, tv)
    ai = ask_gemini(data, info, kind, chart_setup) if kind != "DEKAT" else None
    return send_text(build_message(kind, data, info, setup, news, history, ai, session))


def filter_events(events, data):
    if is_dead_sideways(data["5m"]):
        return [e for e in events if e[0] == "TEMBUS"]
    return events


def cached_news(state, now):
    box = state.get("news") or {}
    if now.timestamp() - box.get("ts", 0) < 3600:
        return ([{"time": datetime.fromisoformat(t).astimezone(WIB), "title": n}
                 for t, n in box.get("items", [])], True)
    events, ok = get_news()
    if ok:
        state["news"] = {"ts": now.timestamp(),
                         "items": [[e["time"].isoformat(), e["title"]] for e in events]}
        save_state(state)
    return events, ok


def cycle(state, now, manual=False):
    news = cached_news(state, now)
    data = load_market(now)
    info = analyze(data)
    news_now = any(abs(e["time"] - now) <= timedelta(minutes=NEWS_WINDOW_MIN) for e in news[0])

    for note in settle(state, data, now):
        send_text(note)
    day = f"{now.astimezone(WIB):%Y-%m-%d}"
    if now.astimezone(WIB).hour >= 23 and state.get("recap") != day:
        if send_text(recap_text(state, day)):
            state["recap"] = day
    queue = []
    key, session = session_now(now)
    stamp = f"{now.astimezone(WIB):%Y-%m-%d}-{key}"
    if manual or (key and state.get("briefing") != stamp):
        queue.append(("BRIEFING", None))
    if news_now:
        log("SKIP", "Dekat berita merah: sinyal entry ditahan")
    elif not data["verified"]:
        log("SKIP", "Sinyal ditahan: harga belum bisa diverifikasi")
    else:
        queue += filter_events(decide(info, state, now), data)[:2]
    if not queue:
        save_state(state)
        return 0

    if HIST["val"] is None or time.time() - HIST["ts"] > 3600:
        HIST.update(val=replay(data), ts=time.time())
        log("INFO", f"Uji riwayat: {HIST['val']}")
    ok = True
    for kind, setup in queue:
        if not send_alert(kind, data, info, setup, news, HIST["val"], session):
            ok = False
            continue
        if kind == "BRIEFING":
            if key:
                state["briefing"] = stamp
        else:
            if kind == "KONFIRMASI":
                register_signal(state, setup, kind)
            state.setdefault("sent", []).append({"kind": kind, "side": setup["side"], "ts": now.timestamp(),
                                                 "level": setup["area"]["level"]})
    state["sent"] = state.get("sent", [])[-60:]
    save_state(state)
    return 0 if ok else 1


def run_cycle(manual):
    now = datetime.now(timezone.utc)
    log("INFO", f"{BOT_NAME} cek pasar ({'manual' if manual else 'otomatis'})")
    if not manual and not is_active(now):
        log("SKIP", "Di luar jadwal Sabtu-Minggu (WIB)")
        return 0
    return cycle(load_state(), now, manual)


def soon_active(now):
    return any(is_active(now + timedelta(minutes=30 * k)) for k in range(7))


def run_loop():
    end = time.time() + LOOP_MIN * 60
    flag = os.path.join(os.path.dirname(STATE_FILE), "continue")
    try:
        os.remove(flag)
    except OSError:
        pass
    state = load_state()
    start = datetime.now(timezone.utc)
    if not soon_active(start):
        log("SKIP", "Di luar jadwal Sabtu-Minggu, tidak perlu memantau")
        return 0
    log("INFO", f"Mode pantau: cek tiap {poll_interval():.0f} detik selama {LOOP_MIN:.0f} menit")
    if start.timestamp() - state.get("alive", 0) > 3 * 3600 and is_active(start):
        if telegram("sendMessage", {"chat_id": TELEGRAM_CHAT_ID,
                                    "text": f"🟢 {BOT_NAME} aktif memantau {MARKET_TITLE.split()[0]} (Sabtu-Minggu)."}):
            state["alive"] = start.timestamp()
            save_state(state)
    while time.time() < end - 30:
        began, now = time.time(), datetime.now(timezone.utc)
        if is_active(now):
            try:
                cycle(state, now)
            except Exception as err:
                report_error(err, state)
                traceback.print_exc()
        elif not soon_active(now):
            log("SKIP", "Jadwal Sabtu-Minggu selesai, pemantauan berhenti")
            return 0
        time.sleep(max(5.0, poll_interval() - (time.time() - began)))
    if soon_active(datetime.now(timezone.utc)):
        os.makedirs(os.path.dirname(flag), exist_ok=True)
        with open(flag, "w", encoding="utf-8") as fh:
            fh.write("lanjut")
    return 0


def check():
    results = []
    for name, value in (("TELEGRAM_BOT_TOKEN", TELEGRAM_TOKEN), ("TELEGRAM_CHAT_ID", TELEGRAM_CHAT_ID),
                        ("GEMINI_KEY_1", GEMINI_KEYS[:1]), ("CHARTIMG_KEY_1", CHARTIMG_KEYS[:1])):
        if not value:
            results.append(f"❌ Secret {name} belum diisi di GitHub (Settings > Secrets)")
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("\n".join(results), flush=True)
        return 1

    def test(name, action):
        try:
            results.append(f"✅ {name}: {action()}")
        except Exception as exc:
            results.append(f"❌ {name}: {mask(exc)[:160]}")
        print(results[-1], flush=True)

    def candle():
        df = fetch_candles("5m", 300)
        return f"close {df['Close'].iloc[-1]:.2f} pukul {df.index[-1].tz_convert(WIB):%d/%m %H:%M} WIB"

    def reference():
        price = get_reference()
        if not price:
            raise ValueError("tidak ada harga")
        return f"{price:.2f}"

    def gemini(key):
        last = "gagal"
        for model in GEMINI_MODELS:
            res = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                json={"contents": [{"parts": [{"text": "Balas: OK"}]}]},
                headers={"x-goog-api-key": key}, timeout=30)
            if res.status_code == 200:
                return model
            last = f"HTTP {res.status_code}"
        raise ValueError(last)

    test("Binance BTC/USDT", candle)
    test("Harga pembanding", reference)
    for n, key in enumerate(CHARTIMG_KEYS, 1):
        test(f"Chart-IMG key {n}", lambda: f"gambar {len(chartimg(None, key)) // 1024} KB")
        time.sleep(1.2)
    for n, key in enumerate(GEMINI_KEYS, 1):
        test(f"Gemini key {n}", lambda: gemini(key))
    text = "🔧 HASIL CEK " + BOT_NAME + "\n" + "\n".join(results)
    sent = telegram("sendMessage", {"chat_id": TELEGRAM_CHAT_ID, "text": text})
    print("✅ Telegram terkirim" if sent else "❌ Telegram gagal", flush=True)
    return 0 if sent and results[0].startswith("✅") else 1


def report_error(err, state=None):
    log("ERROR", f"{type(err).__name__}: {err}")
    state = load_state() if state is None else state
    if time.time() - state.get("error_ts", 0) < 3600:
        return
    if telegram("sendMessage", {"chat_id": TELEGRAM_CHAT_ID,
                                "text": f"🛑 {BOT_NAME}: TIDAK ADA SINYAL. {mask(err)[:400]}"}):
        state["error_ts"] = time.time()
        save_state(state)


def main():
    mode = os.getenv("BOT_MODE", "")
    if mode == "cek" or "--cek" in sys.argv:
        return check()
    if mode == "tes" or "--once" in sys.argv:
        return run_cycle(True)
    if mode == "otomatis" or os.getenv("GITHUB_EVENT_NAME") == "schedule" or "--loop" in sys.argv:
        return run_loop()
    return run_cycle(True)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
    except Exception as err:
        report_error(err)
        print(mask(traceback.format_exc()), flush=True)
        sys.exit(1)
