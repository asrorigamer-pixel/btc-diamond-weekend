#!/usr/bin/env python3
"""
XAU Sniper Compass v2.0 - Full Upgrade
- 4 Metode Utama: Garis Sakti H4 Carry-Over, SnD Fresh+BOS & Diskon/Premium, Volume Profile POC, Sniper Momentum M5
- Sinkronisasi Exness MT5 (/offset, validasi silang api.gold-api.com, wick spike filter)
- 3 Chart (H4, M30, M5) Latar Hitam + Anti-Label Bertumpuk (place()) + POC + Channel + Trendline + Proyeksi Banting Setir
- 3 Sesi Wajib Harian WIB + Pagar Pengaman Psikologi (2x SL beruntun, News Filter, Quiet Market)
- 4 Tombol Interaktif + Alur Reply Catatan Manual + Rekap Harian (23:35) & Audit Mingguan (Sabtu 09:00)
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
BOT_NAME = "✦ 𝗫𝗔𝗨 𝗦𝗡𝗜𝗣𝗘𝗥 𝗖𝗢𝗠𝗣𝗔𝗦𝗦 ✦"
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
    raw = os.getenv("TWELVEDATA_API_KEY") or ""
    if not raw:
        try:
            with open(os.path.join(BASE_DIR, "twelvedata.txt"), encoding="utf-8") as fh:
                raw = fh.read()
        except OSError:
            raw = ""
    return [k for k in re.split(r"[\s,;]+", raw) if k]

TWELVEDATA_KEYS = read_twelvedata_keys()
MAX_DIFF_USD = float(os.getenv("MAX_DIFF_USD") or 3.0)
MAX_AGE_MIN = float(os.getenv("MAX_AGE_MIN") or 8)

GEMINI_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash"]
DEFAULT_BROKER_OFFSET = float(os.getenv("BROKER_OFFSET") or os.getenv("BROKER_PRICE_OFFSET") or 0.0)
SPREAD = float(os.getenv("SPREAD") or 0.3)
LOOP_MIN = float(os.getenv("LOOP_MINUTES") or 340)
MARKET_TITLE = "XAU/USD SNIPER"
DATA_SOURCE = "Twelve Data XAU/USD"
TV_SYMBOL = "OANDA:XAUUSD"
STATE_FILE = os.path.join(BASE_DIR, "state", "state.json")
NEWS_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

MIN_SL, MAX_SL = 3.0, 8.0
ZONE_WIDTH = 2.0
ZONE_WIDTH_POC = 1.25  # Dipersempit $1.0 - $1.5 saat konfluensi dengan POC
MERGE = 2.0
NEAR_DIST = 4.0
MAX_PLAN_DIST = 12.0
MINUTES = {"5m": 5, "30m": 30, "1h": 60}
BUF = 0.3
TF_PLAN = {"5m": (3000, 0), "30m": (1500, 300), "1h": (1500, 300)}
FRAMES, FRAME_TS = {}, {}
KEYPOS = 0
REF = {"ts": 0.0, "val": None}

MAX_SIGNALS_PER_DAY = 13
MIN_SCORE = 4
CENT_BALANCE_USC = float(os.getenv("CENT_BALANCE_USC") or 1250.0)  # Akun Exness Cent ±1.250 USC
RISK_PCT_MIN, RISK_PCT_MAX = 0.01, 0.02  # 1% - 2%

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

def esc(text, limit=300):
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
        json.dump(state, fh, indent=2, ensure_ascii=False)

def get_broker_offset(state):
    return float(state.get("broker_offset", DEFAULT_BROKER_OFFSET))

def market_open(now):
    t = now.astimezone(NY)
    if t.weekday() == 5 or (t.weekday() == 4 and t.hour >= 17):
        return False
    if t.weekday() == 6 and t.hour < 18:
        return False
    return t.hour != 17

def poll_interval():
    keys = max(len(TWELVEDATA_KEYS), 1)
    return max(30.0, 82800 * 1.4 / (0.85 * 800 * keys))

def trading_window_wib(now):
    wib = now.astimezone(WIB)
    if wib.weekday() in (5, 6):
        return None, None
    hm = wib.hour * 60 + wib.minute
    if 8 * 60 + 30 <= hm <= 9 * 60 + 30:
        return "PAGI", "🌅 𝗦𝗘𝗦𝗜 𝗣𝗔𝗚𝗜 (𝗔𝗦𝗜𝗔)"
    if 14 * 60 + 20 <= hm <= 15 * 60 + 25:
        return "SIANG", "☀️ 𝗦𝗘𝗦𝗜 𝗘𝗥𝗢𝗣𝗔"
    if 20 * 60 + 30 <= hm <= 23 * 60 + 30:
        return "MALAM", "🌙 𝗦𝗘𝗦𝗜 𝗡𝗘𝗪 𝗬𝗢𝗥𝗞"
    return None, None

def calc_cent_lot(risk_usd, balance_usc=CENT_BALANCE_USC):
    """
    Hitung lot aman akun Exness Cent (1 lot cent = 1 oz = $0.01/pip atau $1 per $1 gerak harga).
    Risiko 1% - 2% dari saldo USC (100 USC = $1).
    """
    risk_usc_min = balance_usc * RISK_PCT_MIN  # e.g., 12.5 USC
    risk_usc_max = balance_usc * RISK_PCT_MAX  # e.g., 25.0 USC
    if risk_usd <= 0:
        return 0.01, 0.01
    # 1.00 lot cent bergerak $1 = 100 USC
    lot_min = max(0.01, round(risk_usc_min / (risk_usd * 100.0), 2))
    lot_max = max(lot_min, round(risk_usc_max / (risk_usd * 100.0), 2))
    return lot_min, lot_max

# ============================ DATA & SINKRONISASI ============================
def make_frame(rows):
    df = pd.DataFrame(rows, columns=["ts", "Open", "High", "Low", "Close"]).dropna()
    df.index = pd.to_datetime(df.pop("ts"), unit="s", utc=True)
    df = df[~df.index.duplicated()].sort_index()
    return df[[market_open(t.to_pydatetime()) for t in df.index]]

def filter_wick_spikes(df, mult=3.5):
    """
    Wick Spike Filter: meredam lonjakan sumbu ekstrem sesaat yang jauh melampaui
    rata-rata ATR agar tidak merusak pembacaan Garis Sakti maupun memicu sinyal palsu.
    """
    if len(df) < 20:
        return df
    out = df.copy()
    prev = out["Close"].shift(1)
    tr = pd.concat([out["High"] - out["Low"], (out["High"] - prev).abs(),
                    (out["Low"] - prev).abs()], axis=1).max(axis=1)
    med_tr = tr.rolling(20, min_periods=5).median().bfill()
    cap = med_tr * mult
    body_top = out[["Open", "Close"]].max(axis=1)
    body_bot = out[["Open", "Close"]].min(axis=1)
    out["High"] = np.minimum(out["High"], body_top + cap)
    out["Low"] = np.maximum(out["Low"], body_bot - cap)
    return out

def fetch_candles(interval, total):
    global KEYPOS
    if not TWELVEDATA_KEYS:
        raise RuntimeError("API key Twelve Data belum diisi (secret TWELVEDATA_API_KEY)")
    name = {"5m": "5min", "30m": "30min", "1h": "1h"}[interval]
    error = "tidak diketahui"
    count = len(TWELVEDATA_KEYS)
    for step in range(count):
        idx = (KEYPOS + step) % count
        try:
            res = requests.get(
                "https://api.twelvedata.com/time_series",
                timeout=30,
                params={
                    "symbol": "XAU/USD",
                    "interval": name,
                    "outputsize": total,
                    "timezone": "UTC",
                    "apikey": TWELVEDATA_KEYS[idx],
                },
            )
            body = res.json()
            if body.get("status") != "ok":
                error = f"{body.get('code', res.status_code)} {body.get('message', '')}"[:200]
                continue
            rows = [
                [datetime.fromisoformat(v["datetime"]).replace(tzinfo=timezone.utc).timestamp()]
                + [num(v[k]) for k in ("open", "high", "low", "close")]
                for v in body["values"]
            ]
            KEYPOS = (idx + 1) % count
            return make_frame(rows)
        except Exception as exc:
            error = mask(exc)
    raise RuntimeError(f"Harga XAU/USD gagal diambil: {error}")

def get_reference():
    if REF["val"] and time.time() - REF["ts"] < 240:
        return REF["val"]
    try:
        res = requests.get("https://api.gold-api.com/price/XAU", timeout=15)
        res.raise_for_status()
        price = num(res.json()["price"])
        if price > 500:
            REF.update(ts=time.time(), val=price)
            return price
    except Exception:
        pass
    return REF["val"] if time.time() - REF["ts"] < 900 else None

def resample(df, rule):
    out = df.resample(rule).agg({"Open": "first", "High": "max", "Low": "min", "Close": "last"})
    return out.dropna()

def get_frames():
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

def load_market(now, broker_offset=0.0):
    raw = get_frames()
    if min(len(v) for v in raw.values()) < 250:
        raise RuntimeError("Data candle kurang")
    age = (now - raw["5m"].index[-1].to_pydatetime()).total_seconds() / 60
    if market_open(now) and age > MAX_AGE_MIN:
        raise RuntimeError(f"Data basi {age:.0f} menit")
    price_raw = float(raw["5m"]["Close"].iloc[-1])
    reference = get_reference()
    if reference and market_open(now) and abs(price_raw - reference) > MAX_DIFF_USD:
        raise RuntimeError(f"Harga tidak cocok: Twelve Data {price_raw:.2f} vs pembanding {reference:.2f}")
    data = {}
    for tf, df in raw.items():
        df_adj = filter_wick_spikes(df + broker_offset)
        closed = df_adj.index + pd.Timedelta(minutes=MINUTES[tf]) <= pd.Timestamp(now)
        data[tf] = df_adj[closed]
        if tf == "5m":
            data["live"] = df_adj[~closed]
    data["price"] = price_raw + broker_offset
    data["price_raw"] = price_raw
    data["offset"] = broker_offset
    data["asof"] = now
    data["verified"] = bool(reference) and market_open(now)
    return data

def daily_bars(h1):
    shifted = h1.copy()
    shifted.index = h1.index.tz_convert(NY).tz_localize(None) + pd.Timedelta(hours=7)
    return resample(shifted, "1D")

# ============================ ANALISIS 4 METODE UTAMA ==============================
def atr(df, period=14):
    prev = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - prev).abs(),
                    (df["Low"] - prev).abs()], axis=1).max(axis=1)
    value = num(tr.tail(period).mean(), 0.0)
    return value if value > 0 else 1.0

def is_quiet_market(m5, h4):
    """Blokir otomatis saat pasar terlalu sepi (volatilitas ekstrem rendah)."""
    a5 = atr(m5)
    a4 = atr(h4)
    return a5 < 0.45 or a4 < 3.0

def volume_profile_poc(df, bins=24):
    """
    Metode 3: Point of Control (POC) dari Swing Low ke Swing High (tren naik)
    atau Swing High ke Swing Low (tren turun) untuk mencari harga dengan
    akumulasi transaksi/candle terpadat.
    """
    if len(df) < 30:
        return None
    part = df.tail(120)
    i_low = int(part["Low"].to_numpy().argmin())
    i_high = int(part["High"].to_numpy().argmax())
    start_i, end_i = sorted((i_low, i_high))
    if end_i - start_i < 5:
        seg = part
    else:
        seg = part.iloc[start_i:end_i + 1]

    p_min = float(seg["Low"].min())
    p_max = float(seg["High"].max())
    if p_max - p_min <= 0.1:
        return None

    edges = np.linspace(p_min, p_max, bins + 1)
    hist = np.zeros(bins, dtype=float)
    lows = seg["Low"].to_numpy()
    highs = seg["High"].to_numpy()
    for lo, hi in zip(lows, highs):
        if hi <= lo:
            idx = min(bins - 1, max(0, int((lo - p_min) / (p_max - p_min) * bins)))
            hist[idx] += 1.0
        else:
            b0 = max(0, int((lo - p_min) / (p_max - p_min) * bins))
            b1 = min(bins - 1, int((hi - p_min) / (p_max - p_min) * bins))
            for b in range(b0, b1 + 1):
                hist[b] += 1.0 / max(1, (b1 - b0 + 1))

    poc_idx = int(np.argmax(hist))
    return float((edges[poc_idx] + edges[poc_idx + 1]) / 2.0)

def zone_premium_discount(df, price, lookback=100):
    """
    Filter Zona Diskon (< 50% rentang ayunan utama -> hanya valid BUY)
    dan Zona Premium (> 50% atas -> hanya valid SELL).
    """
    part = df.tail(lookback)
    lo = float(part["Low"].min())
    hi = float(part["High"].max())
    if hi <= lo:
        return "EQUILIBRIUM", (lo + hi) / 2.0
    mid = (lo + hi) / 2.0
    if price < mid:
        return "DISCOUNT", mid
    if price > mid:
        return "PREMIUM", mid
    return "EQUILIBRIUM", mid

def sacred_lines(df, tf, max_lines=6):
    """Metode 1: Garis Sakti Bang RAN."""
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
    """Metode 2: Zona SnD Fresh + BOS Bang Arist."""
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
        zones.append({
            "kind": kind, "side": side, "lo": lo, "hi": hi, "tf": tf,
            "status": status, "fresh": not touched, "bos": bool(bos), "start": i
        })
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
    part = df.tail(length)
    x = np.arange(len(part))
    slope, icpt = np.polyfit(x, part["Close"].to_numpy(), 1)
    base = slope * x + icpt
    upper = base + (part["High"].to_numpy() - base).max()
    lower = base + (part["Low"].to_numpy() - base).min()
    drift = slope * len(part) / atr(df)
    trend = "NAIK" if drift > 2 else "TURUN" if drift < -2 else "DATAR"
    return {"upper": upper, "lower": lower, "mid": (upper + lower) / 2, "trend": trend, "start_idx": len(df) - len(part)}

FIB_RATIOS = (0.618, 0.786, 0.886)

def rsi_series(close, period=14):
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    out = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    out = out.where(loss > 0, 100.0)
    out = out.where((loss > 0) | (gain > 0), 50.0)
    return out.fillna(50.0)

def _merge_ties(idx, k):
    out = []
    for i in idx:
        if out and i - out[-1] <= k:
            out[-1] = i
        else:
            out.append(i)
    return out

def divergence(df, k=3, lookback=70, fresh=15):
    n = len(df)
    if n < 40:
        return None
    r = rsi_series(df["Close"]).to_numpy()
    h, lw = df["High"].to_numpy(), df["Low"].to_numpy()
    base = max(n - lookback, k)
    highs = _merge_ties([i for i in range(base, n - k) if h[i] == h[i - k:i + k + 1].max()], k)
    lows = _merge_ties([i for i in range(base, n - k) if lw[i] == lw[i - k:i + k + 1].min()], k)
    found = []
    if len(highs) >= 2:
        i, j = highs[-2], highs[-1]
        if j - i >= 5 and n - 1 - j <= fresh and h[j] > h[i] and r[j] < r[i] - 2 and r[i] >= 55:
            found.append({"type": "BEARISH", "ago": n - 1 - j})
    if len(lows) >= 2:
        i, j = lows[-2], lows[-1]
        if j - i >= 5 and n - 1 - j <= fresh and lw[j] < lw[i] and r[j] > r[i] + 2 and r[i] <= 45:
            found.append({"type": "BULLISH", "ago": n - 1 - j})
    return min(found, key=lambda d: d["ago"]) if found else None

def overextended(df):
    close = df["Close"]
    rsi_now = float(rsi_series(close).iloc[-1])
    stretch = (float(close.iloc[-1]) - float(close.ewm(span=20, adjust=False).mean().iloc[-1])) / atr(df)
    if rsi_now >= 70 or stretch >= 3:
        return "NAIK"
    if rsi_now <= 30 or stretch <= -3:
        return "TURUN"
    return None

def fib_levels(top, bottom, up):
    span = top - bottom
    if span <= 0:
        return []
    if up:
        return [{"r": r, "price": top - r * span, "side": "BUY"} for r in FIB_RATIOS]
    return [{"r": r, "price": bottom + r * span, "side": "SELL"} for r in FIB_RATIOS]

def fib_hit(side, lo, hi, studies):
    best = None
    for st in studies:
        for f in st["fibs"]:
            if f["side"] == side and lo - MERGE * 0.5 <= f["price"] <= hi + MERGE * 0.5:
                if best is None or (best[0] >= 0.9 and f["r"] < 0.9):
                    best = (f["r"], st["tf"])
    return best

def study(df, tf):
    highs, lows = swings(df)
    h, lw, n = df["High"].to_numpy(), df["Low"].to_numpy(), len(df)

    def trendline(idx, series):
        if len(idx) < 2:
            return None
        i, j = idx[-2], idx[-1]
        slope = (series[j] - series[i]) / (j - i)
        return {"i": i, "j": j, "yi": float(series[i]), "yj": float(series[j]),
                "slope": float(slope), "now": float(series[j] + slope * (n - j))}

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
    if trend == "DATAR" and len(df) > 100:
        net = float(df["Close"].iloc[-1] - df["Close"].iloc[-100])
        trend = "NAIK" if net > 4 * atr(df) else "TURUN" if net < -4 * atr(df) else "DATAR"
    part = df.tail(100)
    top, bottom = float(part["High"].max()), float(part["Low"].min())
    up = int(part["Low"].to_numpy().argmin()) < int(part["High"].to_numpy().argmax())
    poc = volume_profile_poc(df)
    return {
        "df": df, "channel": channel(df), "tf": tf, "a": atr(df), "trend": trend,
        "lines": sacred_lines(df, tf), "zones": snd_zones(df, tf),
        "res_line": trendline(highs, h), "sup_line": trendline(lows, lw),
        "swing_high": [float(h[i]) for i in highs[-6:]], "swing_low": [float(lw[i]) for i in lows[-6:]],
        "fibo": (bottom + 1.618 * (top - bottom)) if up else (top - 1.618 * (top - bottom)),
        "fibo_dir": "NAIK" if up else "TURUN",
        "fibs": fib_levels(top, bottom, up), "rsi": float(rsi_series(df["Close"]).iloc[-1]),
        "div": divergence(df), "over": overextended(df), "poc": poc
    }

def build_areas(h4, m30, m5_zones, ref):
    items = []
    poc_m30 = m30.get("poc")
    poc_h4 = h4.get("poc")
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
            names = list(labels)

            # Metode 3: Cek konfluensi POC (±1.5 USD) -> persempit zona & tambah skor +2
            near_poc = None
            for p_val, p_tf in ((poc_m30, "M30"), (poc_h4, "H4")):
                if p_val is not None and abs(level - p_val) <= 1.5:
                    near_poc = (p_val, p_tf)
                    break

            if near_poc:
                p_val, p_tf = near_poc
                half = ZONE_WIDTH_POC / 2.0
                lo, hi = p_val - half, p_val + half
                near_edge = hi if side == "BUY" else lo
                total += 2
                names.append(f"POC {p_tf} ({p_val:.2f})")
            else:
                near_edge = level + sign * 0.3
                far_edge = near_edge - sign * ZONE_WIDTH
                lo, hi = sorted((near_edge, far_edge))

            fib = fib_hit(side, lo, hi, (m30, h4))
            if fib:
                total += 2 if fib[0] < 0.9 else 1
                names.append(f"Fibo {fib[0]} {fib[1]}")
            if any(z["side"] == side and z["lo"] <= hi and z["hi"] >= lo for z in m5_zones):
                names.append("SnD M5")
                total += 1
            areas.append({
                "side": side, "lo": lo, "hi": hi, "level": near_edge,
                "score": total, "labels": names, "fibo": fib,
                "poc_confluence": near_poc is not None,
                "golden": bool(fib and any(l.startswith("Garis Sakti") for l in labels))
            })
    return areas

def make_setup(area, entry, levels, areas, a5, sl=None):
    side = area["side"]
    sign = 1 if side == "BUY" else -1
    if sl is None:
        risk = min(MAX_SL, max(MIN_SL, ZONE_WIDTH + 0.5, 1.2 * a5))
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

    # Skenario Banting Setir / Plan B (jika area jebol & retest)
    bs_side = "SELL" if side == "BUY" else "BUY"
    bs_sign = -sign
    bs_entry = area["lo"] - 0.5 if side == "BUY" else area["hi"] + 0.5
    bs_sl = area["hi"] + 1.0 if side == "BUY" else area["lo"] - 1.0
    bs_risk = max(MIN_SL, abs(bs_entry - bs_sl))
    bs_tp = bs_entry + bs_sign * (1.8 * bs_risk)

    return {
        "side": side, "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2, "risk": risk, "area": area,
        "tp1_src": "level chart" if first is not None else "proyeksi",
        "tp2_src": "level chart" if second is not None else "proyeksi",
        "narrow": narrow,
        "banting_setir": {"side": bs_side, "entry": bs_entry, "sl": bs_sl, "tp": bs_tp}
    }

def confirm(candle, area):
    """Metode 4: Sniper Momentum Bang Ray - ekor minimal 30% dari rentang candle."""
    o, h, lw, c = (float(candle[k]) for k in ("Open", "High", "Low", "Close"))
    rng = max(h - lw, 0.01)
    if area["side"] == "BUY":
        return lw <= area["hi"] and c > o and c >= area["level"] and (min(o, c) - lw) >= 0.30 * rng
    return h >= area["lo"] and c < o and c <= area["level"] and (h - max(o, c)) >= 0.30 * rng

def levels_of(h4, m30):
    out = []
    for st in (h4, m30):
        out += [l["price"] for l in st["lines"]] + st["swing_high"] + st["swing_low"]
    return out

def entry_setup(area, candle, levels, areas, a5):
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
    h4_df = resample(data["1h"], "4h").tail(200)
    m30_df = data["30m"].tail(300)
    m5_df = m5.tail(300)

    st = {"H4": study(h4_df, "H4"), "M30": study(m30_df, "M30"), "M5": study(m5_df, "M5")}
    a5 = atr(m5)
    last = m5.iloc[-1]
    areas = build_areas(st["H4"], st["M30"], st["M5"]["zones"], float(m5["Close"].iloc[-6]))
    levels = levels_of(st["H4"], st["M30"])
    daily = daily_bars(data["1h"])
    levels += [float(daily.iloc[-2]["High"]), float(daily.iloc[-2]["Low"])]
    h4_trend = st["H4"]["trend"]
    main_trend = h4_trend if h4_trend != "DATAR" else st["M30"]["trend"]

    zone_type_h4, eq_h4 = zone_premium_discount(h4_df, price, 100)
    zone_type_m30, eq_m30 = zone_premium_discount(m30_df, price, 100)
    zone_type = zone_type_h4 if zone_type_h4 != "EQUILIBRIUM" else zone_type_m30

    info = {
        "st": st, "a5": a5, "areas": areas, "levels": levels, "plans": {}, "status": [],
        "daily": daily, "trend": main_trend, "h4_trend": h4_trend, "price": price,
        "asof": data.get("asof"), "zone_type": zone_type, "eq_price": eq_h4,
        "poc_m30": st["M30"]["poc"], "poc_h4": st["H4"]["poc"],
        "quiet": is_quiet_market(m5, h4_df)
    }

    for area in sorted(areas, key=lambda a: (abs(a["level"] - price), -a["score"])):
        side = area["side"]
        sign = 1 if side == "BUY" else -1
        distance = (price - area["level"]) * sign
        if abs(distance) > 15 * ZONE_WIDTH:
            continue
        plan = make_setup(area, area["level"], levels, areas, a5)
        if not plan:
            continue
        touched_last = bool(last["Low"] <= area["hi"] and last["High"] >= area["lo"])
        confirmed = touched_last and confirm(last, area)
        info["status"].append({
            "area": area, "key": f"{side}{round(area['level'] / (2 * MERGE))}", "distance": distance,
            "plan": plan, "confirmed": confirmed,
            "entry": entry_setup(area, last, levels, areas, a5) if confirmed else None,
            "candle_ts": float(last.name.timestamp())
        })
        if side not in info["plans"] and 0 <= distance <= MAX_PLAN_DIST:
            info["plans"][side] = plan

    for s in info["status"]:
        want = "BULLISH" if s["area"]["side"] == "BUY" else "BEARISH"
        aligned = any((st[tf]["div"] or {}).get("type") == want for tf in ("M5", "M30"))
        s["score"] = s["area"]["score"] + (1 if aligned else 0)
    return info

def counter_h4(info, side):
    h4 = info["h4_trend"]
    return (h4 == "NAIK" and side == "SELL") or (h4 == "TURUN" and side == "BUY")

def zone_mismatch(info, side):
    """Diskon hanya valid BUY, Premium hanya valid SELL."""
    zt = info.get("zone_type", "EQUILIBRIUM")
    if side == "BUY" and zt == "PREMIUM":
        return True
    if side == "SELL" and zt == "DISCOUNT":
        return True
    return False

def decide_strict(info, state, now):
    boxes = state.setdefault("areas", {})
    out = []
    for st in info["status"]:
        side = st["area"]["side"]
        if counter_h4(info, side):
            continue
        if zone_mismatch(info, side):
            continue
        if st.get("score", st["area"]["score"]) < MIN_SCORE:
            continue
        box = boxes.setdefault(st["key"], {"conf": 0})
        if st["confirmed"] and st["entry"] and not st["entry"]["narrow"] and box["conf"] != st["candle_ts"]:
            box["conf"] = st["candle_ts"]
            setup = st["entry"]
            setup["candle_ts"] = st["candle_ts"]
            setup["final_score"] = st["score"]
            out.append(("KONFIRMASI", setup))
    return sorted(out, key=lambda e: -e[1]["final_score"])

# ============================ GRAFIK ANTI-TABRAKAN ============================
BG, BULL, BEAR = "#000000", "#00f5e0", "#ff1fb4"
RED, TEAL, GOLD = "#ff5a5a", "#2fe6c0", "#ffd000"
ORANGE = "#ff9f1c"
CYAN_CH = "#4cc9f0"
BARS = {"H4": 90, "M30": 90, "M5": 90}
RIGHT_MARGIN = 0.25
LINE_COLOR = {"KUAT": GOLD, "SEDANG": "#ff8c1a", "LEMAH": "#8f8f8f"}

def place(ax, y_target, text, x_anchor, x_text, color, lo, hi, used_ys, min_gap_frac=0.042, fontsize=8.5, ha="left", bg=None):
    """
    Algoritma penempatan label anti-tabrakan:
    Menggeser posisi y teks jika bertabrakan dengan label lain di used_ys,
    lalu menggambar garis penghubung tipis jika label digeser.
    """
    span = max(hi - lo, 0.1)
    min_gap = span * min_gap_frac
    y_pos = float(y_target)
    for _ in range(30):
        if all(abs(y_pos - uy) >= min_gap for uy in used_ys):
            break
        # Cari arah geser yang paling aman dalam batas chart
        if y_pos + min_gap < hi - span * 0.03:
            y_pos += min_gap
        else:
            y_pos -= min_gap
    y_pos = max(lo + span * 0.025, min(hi - span * 0.025, y_pos))
    used_ys.append(y_pos)

    if abs(y_pos - y_target) > span * 0.008:
        ax.plot([x_anchor, x_text - 0.3], [y_target, y_pos], color=color, linewidth=0.7, linestyle=":", alpha=0.8, zorder=6)

    bbox_cfg = {"facecolor": bg, "edgecolor": color, "pad": 1.6, "linewidth": 0.6} if bg else None
    ax.text(x_text, y_pos, text, color="#ffffff" if bg else color, va="center", ha=ha,
            fontsize=fontsize, fontweight="bold", clip_on=False, bbox=bbox_cfg, zorder=7)

def draw_chart(data, info, setup, title, name):
    st = info["st"][name]
    full = st["df"]
    if name == "M5":
        full = pd.concat([full, data["live"].tail(1)])
    df = full.tail(BARS[name])
    n, price = len(df), data["price"]
    right = n / (1 - RIGHT_MARGIN)
    fig, ax = plt.subplots(figsize=(14.5, 8.2))
    fig.patch.set_facecolor(BG)
    ax.set_facecolor(BG)

    lo, hi = float(df["Low"].min()), float(df["High"].max())
    if setup and name != "H4":
        lo = min(lo, setup["sl"], setup["tp1"])
        hi = max(hi, setup["sl"], setup["tp1"])
        if name == "M5":
            lo = min(lo, setup["tp2"], setup["banting_setir"]["tp"])
            hi = max(hi, setup["tp2"], setup["banting_setir"]["tp"])
    pad = (hi - lo) * 0.08
    lo, hi = lo - pad, hi + pad

    # 1. Candles
    for i, (o, h, lw, c) in enumerate(df[["Open", "High", "Low", "Close"]].to_numpy()):
        color = BULL if c >= o else BEAR
        ax.vlines(i, lw, h, color=color, linewidth=1.4, zorder=4)
        ax.add_patch(Rectangle((i - 0.30, min(o, c)), 0.60, max(abs(c - o), (hi - lo) / 900),
                               facecolor=color, edgecolor="none", zorder=3))

    # 2. Channel tren miring
    ch = st.get("channel")
    if ch is not None and len(ch["upper"]) > 1:
        ch_len = len(ch["upper"])
        x_start = max(0, n - ch_len)
        take = n - x_start
        xs = np.arange(x_start, n)
        ax.plot(xs, ch["upper"][-take:], color=CYAN_CH, linewidth=0.9, linestyle="-.", alpha=0.55, zorder=2)
        ax.plot(xs, ch["lower"][-take:], color=CYAN_CH, linewidth=0.9, linestyle="-.", alpha=0.55, zorder=2)

    # 3. Trendline Support / Resistance
    total_len = len(st["df"])
    offset_idx = total_len - min(total_len, BARS[name])
    for key, col in (("res_line", "#ff6b6b"), ("sup_line", "#51cf66")):
        tl = st.get(key)
        if tl:
            x1 = tl["i"] - offset_idx
            x2 = n - 1
            if x2 > x1 and x1 >= -40:
                y1 = tl["yi"]
                y2 = tl["yi"] + tl["slope"] * ((total_len - 1) - tl["i"])
                ax.plot([max(0, x1), x2], [tl["yi"] + tl["slope"] * (max(0, x1) - x1), y2],
                        color=col, linewidth=1.0, linestyle=":", alpha=0.75, zorder=2)

    used_ys = []
    x_label = right - (right - n) * 0.92

    # 4. Garis Sakti carry-over & Zona SnD Fresh
    tfs = {"H4": ("H4",), "M30": ("M30", "H4"), "M5": ("M5", "M30", "H4")}[name]
    for tf in tfs:
        for l in info["st"][tf]["lines"]:
            if (tf == name or l["power"] != "LEMAH") and lo < l["price"] < hi:
                col = LINE_COLOR[l["power"]]
                ax.axhline(l["price"], color=col, linewidth=1.25 if l["power"] == "KUAT" else 0.75,
                           linestyle="--", alpha=0.78, zorder=2)
                if tf == name or l["power"] == "KUAT":
                    place(ax, l["price"], f"GS {tf} {l['power'][0]} {l['price']:.2f}",
                          n + 0.5, x_label, col, lo, hi, used_ys, fontsize=7.5)
        for z in info["st"][tf]["zones"]:
            if z["hi"] > lo and z["lo"] < hi:
                color = TEAL if z["side"] == "BUY" else RED
                y0, y1 = max(z["lo"], lo), min(z["hi"], hi)
                ax.add_patch(Rectangle((n * 0.30, y0), right - n * 0.30, y1 - y0,
                                       facecolor=color, alpha=0.14, edgecolor=color, linewidth=0.9, zorder=1))

    # 5. Garis POC (Point of Control) kuning emas/oranye putus-putus
    poc_val = st.get("poc") or info.get("poc_m30")
    if poc_val is not None and lo < poc_val < hi:
        ax.axhline(poc_val, color=ORANGE, linewidth=1.6, linestyle="--", alpha=0.9, zorder=3)
        place(ax, poc_val, f"POC {poc_val:.2f}", n + 0.5, x_label, ORANGE, lo, hi, used_ys, fontsize=8.0, bg="#3b2600")

    # 6. Kotak AREA FINAL ENTRY, SL, TP1, TP2 & Proyeksi Banting Setir
    if setup and name != "H4":
        area = setup["area"]
        ax.add_patch(Rectangle((n - 14, area["lo"]), right - n + 14, area["hi"] - area["lo"],
                               facecolor=GOLD, alpha=0.38, edgecolor="#ffffff", linewidth=1.6, zorder=2))
        ax.text(n - 13.5, area["hi"], " AREA ENTRY ", color="#000000", fontsize=7.5, fontweight="bold",
                va="bottom", bbox={"facecolor": GOLD, "edgecolor": "none", "pad": 1.2}, zorder=6)

        for value, color, lbl in (
            (setup["sl"], "#ff2d55", "SL"),
            (setup["tp1"], "#39ff14", "TP1"),
            (setup["tp2"], "#00e676", "TP2"),
        ):
            if lo < value < hi:
                ax.hlines(value, n - 14, right, color=color, linewidth=1.8, zorder=5)
                place(ax, value, f"{lbl} {value:.2f}", n + 1.0, x_label, color, lo, hi, used_ys, fontsize=8.5, bg="#111111")

        # Proyeksi Banting Setir pada M5
        if name == "M5" and setup.get("banting_setir"):
            bs = setup["banting_setir"]
            if lo < bs["tp"] < hi:
                ax.plot([n - 1, n + 10], [bs["entry"], bs["tp"]], color="#ff9f1c", linewidth=1.5, linestyle="--", zorder=5)
                place(ax, bs["tp"], f"PlanB {bs['side']} {bs['tp']:.2f}", n + 10, x_label, "#ff9f1c", lo, hi, used_ys, fontsize=8.0)

    # 7. Harga saat ini
    ax.axhline(price, color="#26a69a", linewidth=1.0, zorder=5)
    place(ax, price, f" NOW {price:.2f} ", n + 0.2, right - 0.5, "#26a69a", lo, hi, used_ys, fontsize=8.5, ha="right", bg="#26a69a")

    ax.set_title(
        f"◆ {title} ({name} | Tren {st['trend']} | {info.get('zone_type', '-')}) | {datetime.now(WIB):%d/%m %H:%M} WIB ◆",
        color=GOLD, fontsize=11.5, fontweight="bold"
    )
    ax.set_xlim(-1, right)
    ax.set_ylim(lo, hi)
    ax.yaxis.tick_right()
    ax.tick_params(colors="#e8e8e8", labelsize=9)
    ax.grid(color="#3a3f4b", linewidth=0.45, linestyle="--", alpha=0.55)
    path = os.path.join(BASE_DIR, f"chart_{name}.png")
    fig.savefig(path, dpi=140, bbox_inches="tight", facecolor=BG)
    plt.close(fig)
    return path

# ============================ TELEGRAM & INTERAKSI ============================
def tg_api(method, data=None, photo=None):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/{method}"
    try:
        if photo:
            with open(photo, "rb") as fh:
                res = requests.post(url, data=data, files={"photo": fh}, timeout=60)
        else:
            res = requests.post(url, json=data, timeout=25)
        return res.json() if res.status_code == 200 else None
    except Exception as exc:
        log("WARN", f"Telegram {method} gagal: {exc}")
        return None

def send_msg(text, reply_markup=None):
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    res = tg_api("sendMessage", payload)
    return res.get("result", {}).get("message_id") if res and res.get("ok") else None

def process_telegram_feedback(state, now):
    res = tg_api("getUpdates", {"offset": state.get("tg_offset", 0), "timeout": 1})
    if not res or not res.get("ok"):
        return False
    changed = False
    wib = now.astimezone(WIB)
    signals_log = state.setdefault("signals_log", {})

    for upd in res.get("result", []):
        state["tg_offset"] = upd["update_id"] + 1
        changed = True

        if "callback_query" in upd:
            cb = upd["callback_query"]
            cb_id = cb["id"]
            data = cb.get("data", "")
            msg_id = cb.get("message", {}).get("message_id")
            parts = data.split("|")
            if len(parts) == 3 and parts[0] == "xau":
                _, sig_id, status = parts
                sig = signals_log.get(sig_id)
                if sig:
                    sig["user_status"] = status
                    sig["clicked_at"] = wib.strftime("%Y-%m-%d %H:%M")
                    state["awaiting_note_sig"] = sig_id
                    lbl_map = {
                        "TP": "✅ KENA TP",
                        "SL": "❌ KENA SL",
                        "VALID_SKIP": "🎯 CHART VALID (SKIP)",
                        "INVALID": "⚠️ SINYAL INVALID / FAKEOUT"
                    }
                    lbl = lbl_map.get(status, status)
                    tg_api("answerCallbackQuery", {"callback_query_id": cb_id, "text": f"Tercatat: {lbl}"})
                    if msg_id:
                        tg_api("editMessageText", {
                            "chat_id": TELEGRAM_CHAT_ID,
                            "message_id": msg_id,
                            "parse_mode": "HTML",
                            "text": (
                                f"{BOT_NAME}\n━━━━━━━━━━━━━━━━━━━━\n"
                                f"📌 <b>Sinyal {sig['side']} @ {fmt(sig['entry'])}</b> ({sig['session']})\n"
                                f"🏷 Status Hasil Anda: <b>{lbl}</b>\n\n"
                                f"✍️ <i>Silakan <b>Reply (Balas)</b> pesan ini untuk menuliskan catatan penjelasan manual "
                                f"(titik kesalahan pembacaan chart, kevalidan candle, atau alasan skip).</i>"
                            )
                        })

        elif "message" in upd and "text" in upd["message"]:
            msg = upd["message"]
            txt = msg["text"].strip()
            low = txt.lower()

            if low.startswith("/rekap"):
                send_msg(build_daily_audit(state, wib))
            elif low.startswith("/mingguan"):
                send_msg(build_weekly_audit(state, wib))
            elif low.startswith("/tes") or low.startswith("/cek"):
                send_status_ping(now, state, is_test=True)
            elif low.startswith("/offset"):
                m = re.match(r"^/offset\s+([+-]?\d+(?:\.\d+)?)$", txt, re.IGNORECASE)
                if m:
                    new_off = float(m.group(1))
                    state["broker_offset"] = new_off
                    changed = True
                    send_msg(
                        f"{BOT_NAME}\n━━━━━━━━━━━━━━━━━━━━\n"
                        f"⚙️ <b>Kalibrasi Harga MT5 Exness Diperbarui!</b>\n"
                        f"🔧 Offset Baru: <code>{new_off:+.2f}</code> USD\n"
                        f"<i>Seluruh angka Harga, Garis Sakti, POC, SnD, Entry, SL, TP1, & TP2 "
                        f"otomatis bergeser mengikuti feed Exness MT5 Anda.</i>"
                    )
                else:
                    cur = get_broker_offset(state)
                    send_msg(
                        f"ℹ️ Offset aktif saat ini: <code>{cur:+.2f}</code> USD\n"
                        f"Cara ubah: <code>/offset 1.5</code> atau <code>/offset -0.8</code>"
                    )
            elif "reply_to_message" in msg or state.get("awaiting_note_sig"):
                sig_id = state.get("awaiting_note_sig")
                if sig_id and sig_id in signals_log:
                    signals_log[sig_id]["user_note"] = txt
                    state["awaiting_note_sig"] = None
                    send_msg(
                        f"📝 <b>Catatan Audit Tersimpan!</b>\n"
                        f"Untuk sinyal <b>{signals_log[sig_id]['side']} @ {fmt(signals_log[sig_id]['entry'])}</b>:\n"
                        f"<blockquote><i>\"{esc(txt, 450)}\"</i></blockquote>"
                    )

    return changed

# ============================ EVALUASI & AUDIT AI ============================
def ask_gemini_audit(prompt):
    body = {"contents": [{"parts": [{"text": prompt}]}]}
    for model in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for key in GEMINI_KEYS:
            try:
                res = requests.post(url, json=body, headers={"x-goog-api-key": key}, timeout=30)
                if res.status_code == 200:
                    parts = res.json()["candidates"][0]["content"]["parts"]
                    out = "".join(p.get("text", "") for p in parts).strip()
                    if out:
                        return out.replace("*", "")
            except Exception:
                continue
    return "Evaluasi AI sementara tidak tersedia. Silakan tinjau rasio TP/SL dan catatan manual Anda di atas."

def build_daily_audit(state, wib):
    day_str = wib.strftime("%Y-%m-%d")
    logs = [s for s in state.get("signals_log", {}).values() if s.get("date") == day_str]
    total = len(logs)
    tp = sum(1 for s in logs if s.get("user_status") == "TP" or s.get("auto_result") in ("TP1", "TP2"))
    sl = sum(1 for s in logs if s.get("user_status") == "SL" or s.get("auto_result") == "SL")
    inv = sum(1 for s in logs if s.get("user_status") == "INVALID")
    skip = sum(1 for s in logs if s.get("user_status") == "VALID_SKIP")
    notes = [
        f"- {s['side']} @{fmt(s['entry'])} [{s.get('user_status') or s.get('auto_result', 'OPEN')}] "
        f"(H4:{s.get('h4_trend','-')}, Zone:{s.get('zone_type','-')}, POC:{s.get('poc_price','-')}): {s['user_note']}"
        for s in logs if s.get("user_note")
    ]

    lines = [
        f"{BOT_NAME}",
        f"📊 <b>REKAP & PENILAIAN CHART HARIAN ({day_str})</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• Total Sinyal Terkirim: <b>{total}/{MAX_SIGNALS_PER_DAY}</b>",
        f"• ✅ Kena TP: <b>{tp}</b> | ❌ Kena SL: <b>{sl}</b> | 🎯 Skip: <b>{skip}</b> | ⚠️ Invalid: <b>{inv}</b>"
    ]
    if notes:
        lines.append("\n📝 <b>Catatan Observasi Anda Hari Ini:</b>\n" + "\n".join(notes))

    ai_prompt = (
        "Kamu adalah analis kuantitatif XAU/USD yang mengevaluasi akurasi bot scalping 4 metode "
        "(Garis Sakti H4, SnD Fresh+BOS/Premium-Discount, Volume Profile POC, Sniper Momentum M5). "
        "Berdasarkan data harian dan catatan manual user berikut, berikan evaluasi dalam 2 paragraf singkat: "
        "1) Kepatuhan jadwal harian & titik kesalahan/kelemahan eksekusi bot, "
        "2) Pengingat disiplin lot & perbaikan konkret. Bahasa Indonesia lugas dan tajam.\n"
        f"DATA: Total {total}, TP {tp}, SL {sl}, Skip {skip}, Invalid {inv}. Catatan user: {notes}"
    )
    lines.append("\n🧠 <b>Analisa Akurasi Hari Ini:</b>\n<i>" + esc(ask_gemini_audit(ai_prompt), 950) + "</i>")
    return "\n".join(lines)

def build_weekly_audit(state, wib):
    cutoff = (wib - timedelta(days=7)).strftime("%Y-%m-%d")
    logs = [s for s in state.get("signals_log", {}).values() if s.get("date", "") >= cutoff]
    total = len(logs)
    tp = sum(1 for s in logs if s.get("user_status") == "TP" or s.get("auto_result") in ("TP1", "TP2"))
    sl = sum(1 for s in logs if s.get("user_status") == "SL" or s.get("auto_result") == "SL")
    inv = sum(1 for s in logs if s.get("user_status") == "INVALID")
    by_sess = {}
    for s in logs:
        sess = s.get("session", "LAINNYA")
        by_sess.setdefault(sess, {"tp": 0, "sl": 0, "inv": 0})
        if s.get("user_status") == "TP" or s.get("auto_result") in ("TP1", "TP2"):
            by_sess[sess]["tp"] += 1
        elif s.get("user_status") == "SL" or s.get("auto_result") == "SL":
            by_sess[sess]["sl"] += 1
        elif s.get("user_status") == "INVALID":
            by_sess[sess]["inv"] += 1

    notes = [
        f"[{s['date']} {s['session']} {s['side']}] H4:{s.get('h4_trend','-')} Zone:{s.get('zone_type','-')} "
        f"POC:{s.get('poc_price','-')} Status:{s.get('user_status')} | Note: {s.get('user_note', '-')}"
        for s in logs
    ]

    lines = [
        f"{BOT_NAME}",
        "🏆 <b>AUDIT KELEMAHAN & AKURASI MINGGUAN (SABTU)</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• Total Sinyal Sepekan: <b>{total}</b> setup",
        f"• ✅ TP: <b>{tp}</b> | ❌ SL: <b>{sl}</b> | ⚠️ Invalid: <b>{inv}</b>",
        "• Rincian Per Sesi: " + ", ".join(f"{k} (TP:{v['tp']} SL:{v['sl']} Inv:{v['inv']})" for k, v in by_sess.items())
    ]

    ai_prompt = (
        "Kamu adalah arsitek sistem trading XAU/USD (Garis Sakti Bang RAN, Fresh SnD/Premium-Discount, POC Volume Profile, M5 Sniper). "
        "Hari ini Sabtu, waktunya audit mingguan untuk menemukan TITIK KEKURANGAN, KELEMAHAN, dan KESALAHAN kode bot berdasarkan "
        "hasil TP/SL dan catatan evaluasi langsung trader selama sepekan. Berikan kesimpulan jujur: "
        "1) Sesi mana yang paling lemah & kepatuhan jadwal, "
        "2) Pola kesalahan sinyal invalid/SL (apakah terkait POC/Premium-Discount/H4), "
        "3) Rekomendasi konkret perbaikan parameter kode untuk menambal kekurangan minggu depan.\n"
        f"DATA MINGGUAN:\n" + "\n".join(notes[-30:])
    )
    lines.append("\n🔬 <b>Kesimpulan Audit & Rekomendasi Parameter Kode:</b>\n<i>" + esc(ask_gemini_audit(ai_prompt), 1500) + "</i>")
    return "\n".join(lines)

# ============================ NEWS & PAGAR PSIKOLOGI ============================
def get_news():
    try:
        res = requests.get(NEWS_URL, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
        res.raise_for_status()
        out = [
            {"time": datetime.fromisoformat(i["date"]).astimezone(WIB), "title": i.get("title", "-")}
            for i in res.json()
            if i.get("country") == "USD" and i.get("impact") == "High"
        ]
        return sorted(out, key=lambda e: e["time"]), True
    except Exception:
        return [], False

def cached_news(state, now):
    box = state.get("news") or {}
    if now.timestamp() - box.get("ts", 0) < 3600:
        return ([{"time": datetime.fromisoformat(t).astimezone(WIB), "title": n} for t, n in box.get("items", [])], True)
    events, ok = get_news()
    if ok:
        state["news"] = {"ts": now.timestamp(), "items": [[e["time"].isoformat(), e["title"]] for e in events]}
    return events, ok

def news_blocked(news, now):
    for e in news[0]:
        mins = (e["time"] - now).total_seconds() / 60
        if -20 <= mins <= 30:
            return True, f"Berita merah USD: {e['title']} ({e['time']:%H:%M} WIB)"
    return False, ""

def consecutive_sl_blocked(state, now):
    """Pagar pengaman psikologi: blokir sinyal jika terkena 2x SL beruntun dalam 3 jam terakhir."""
    cutoff_ts = now.timestamp() - 3 * 3600
    recent = []
    for sig in state.get("signals_log", {}).values():
        ts = sig.get("ts", 0)
        if ts >= cutoff_ts:
            res = sig.get("user_status") or sig.get("auto_result")
            if res in ("SL", "TP", "TP1", "TP2"):
                recent.append((ts, res))
    recent.sort(key=lambda x: x[0])
    if len(recent) >= 2 and recent[-1][1] == "SL" and recent[-2][1] == "SL":
        return True, "Terkena 2x SL beruntun dalam 3 jam terakhir (Cooling-down aktif)"
    return False, ""

# ============================ STATUS PING & SINYAL ============================
def send_status_ping(now, state=None, is_test=False):
    wib = now.astimezone(WIB)
    state = state if state is not None else load_state()
    offset = get_broker_offset(state)
    sess_key, sess_label = trading_window_wib(now)
    try:
        data = load_market(now, broker_offset=offset)
        info = analyze(data)
        price_str = f"<b>{fmt(data['price'])}</b> (Offset MT5: <code>{offset:+.2f}</code>)"
        poc_val = info.get("poc_m30")
        poc_str = f"<code>{fmt(poc_val)}</code>" if poc_val else "-"
        trend_str = f"H4: <b>{info['h4_trend']}</b> | M30: <b>{info['st']['M30']['trend']}</b> | M5: <b>{info['st']['M5']['trend']}</b>"
        if is_test:
            for tf_name in ("H4", "M30", "M5"):
                path = draw_chart(data, info, None, f"CEK CHART {tf_name}", tf_name)
                tg_api("sendPhoto", {
                    "chat_id": TELEGRAM_CHAT_ID,
                    "caption": f"📊 <b>{tf_name}</b> | Tren: <b>{info['st'][tf_name]['trend']}</b> | Zona: <b>{info['zone_type']}</b>",
                    "parse_mode": "HTML"
                }, path)
                time.sleep(0.7)
    except Exception as e:
        price_str = f"<i>(Pasar tutup / info: {esc(e, 100)})</i>"
        trend_str = "-"
        poc_str = "-"

    window_info = f"🟢 Sedang aktif di <b>{sess_label}</b>" if sess_key else "⏸ Di luar 3 jendela wajib WIB (Mode Standby)"
    title = "🧪 <b>HASIL TES & KONEKSI BOT</b>" if is_test else "🟢 <b>BOT SNIPER AKTIF MEMANTAU</b>"
    msg = (
        f"{BOT_NAME}\n"
        f"{title}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🕒 Waktu: <b>{wib:%d/%m/%Y %H:%M} WIB</b>\n"
        f"💰 Harga XAU/USD: {price_str}\n"
        f"📈 Struktur Tren: {trend_str}\n"
        f"🎯 POC M30: {poc_str}\n"
        f"🧭 Status Jadwal: {window_info}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<i>Perintah cepat: /tes • /rekap • /mingguan • /offset &lt;angka&gt;</i>"
    )
    return send_msg(msg)

def format_last5_m5(m5_df):
    rows = []
    tail = m5_df.tail(5)
    for ts, row in tail.iterrows():
        t_wib = ts.tz_convert(WIB).strftime("%H:%M")
        icon = "🟢" if row["Close"] >= row["Open"] else "🔴"
        rows.append(
            f"{icon} <code>{t_wib}</code> O:{row['Open']:.2f} H:{row['High']:.2f} L:{row['Low']:.2f} C:{row['Close']:.2f}"
        )
    return "\n".join(rows)

def send_signal_card(data, info, setup, sess_key, sess_label, state, now):
    wib = now.astimezone(WIB)
    day_str = wib.strftime("%Y-%m-%d")
    sig_id = f"{wib:%Y%m%d%H%M%S}"
    area = setup["area"]
    dr = setup["risk"]
    d1, d2 = abs(setup["tp1"] - setup["entry"]), abs(setup["tp2"] - setup["entry"])
    lot_min, lot_max = calc_cent_lot(dr, CENT_BALANCE_USC)
    poc_val = info.get("poc_m30") or info.get("poc_h4")
    bs = setup["banting_setir"]
    side_badge = "🟢🐂 <b>SINYAL VALID BUY</b>" if setup["side"] == "BUY" else "🔴🐻 <b>SINYAL VALID SELL</b>"

    for tf_name in ("H4", "M30", "M5"):
        try:
            path = draw_chart(data, info, setup, f"SNIPER {setup['side']}", tf_name)
            cap = f"📊 <b>{tf_name}</b> | Tren: <b>{info['st'][tf_name]['trend']}</b> | Harga: <b>{fmt(data['price'])}</b> | Zona: <b>{info['zone_type']}</b>"
            tg_api("sendPhoto", {"chat_id": TELEGRAM_CHAT_ID, "caption": cap, "parse_mode": "HTML"}, path)
            time.sleep(0.8)
        except Exception as e:
            log("ERROR", f"Gagal gambar {tf_name}: {e}")

    m5_ohlc = format_last5_m5(data["5m"])
    msg = (
        f"{BOT_NAME}\n"
        f"{sess_label} | 🕒 <b>{wib:%H:%M} WIB</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"<blockquote>{side_badge}\n"
        f"🎯 AREA ENTRY SEMPIT: <code>{fmt(area['lo'])} - {fmt(area['hi'])}</code>\n"
        f"📍 Entry Close M5: <code>{fmt(setup['entry'])}</code>\n"
        f"🛑 SL: <code>{fmt(setup['sl'])}</code> (${dr:.2f})\n"
        f"✅ TP1: <code>{fmt(setup['tp1'])}</code> (+${d1:.2f}, RR 1:{d1/dr:.1f})\n"
        f"🚀 TP2: <code>{fmt(setup['tp2'])}</code> (+${d2:.2f}, RR 1:{d2/dr:.1f})</blockquote>\n"
        f"🧭 Kiblat H4: <b>{info['h4_trend']}</b> | Zona: <b>{info['zone_type']}</b> | Skor: <b>{setup.get('final_score', area['score'])}</b>\n"
        f"🎯 POC M30: <code>{fmt(poc_val) if poc_val else '-'}</code> | Offset MT5: <code>{data.get('offset', 0.0):+.2f}</code>\n"
        f"🧱 Konfluensi: <i>{esc(', '.join(area['labels']), 300)}</i>\n"
        f"🧮 Lot Exness Cent (±{CENT_BALANCE_USC:.0f} USC): <b>{lot_min:.2f} - {lot_max:.2f} lot</b> (1 layer saja | geser SL ke BEP di TP1)\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📌 <b>Skenario Utama (Pantulan Valid):</b> Eksekusi <b>{setup['side']}</b> sesuai harga di atas saat pantulan terkonfirmasi.\n"
        f"🔄 <b>Skenario Banting Setir / Plan B:</b> Jika area jebol &amp; retest, pertimbangkan <b>{bs['side']}</b> @ <code>{fmt(bs['entry'])}</code> | SL <code>{fmt(bs['sl'])}</code> | TP <code>{fmt(bs['tp'])}</code>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"🕯 <b>5 Candle M5 Tutup Terakhir (OHLC):</b>\n{m5_ohlc}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ <i>Wajib disiplin 1 layer. Klik hasil realisasi / validitas chart di bawah ini:</i>"
    )

    kb = {"inline_keyboard": [
        [
            {"text": "✅ Kena TP", "callback_data": f"xau|{sig_id}|TP"},
            {"text": "❌ Kena SL", "callback_data": f"xau|{sig_id}|SL"}
        ],
        [
            {"text": "🎯 Chart Valid (Skip)", "callback_data": f"xau|{sig_id}|VALID_SKIP"},
            {"text": "⚠️ Invalid / Fakeout", "callback_data": f"xau|{sig_id}|INVALID"}
        ]
    ]}

    msg_id = send_msg(msg, kb)
    if msg_id:
        state.setdefault("signals_log", {})[sig_id] = {
            "id": sig_id,
            "ts": now.timestamp(),
            "date": day_str,
            "time": wib.strftime("%H:%M"),
            "session": sess_key,
            "side": setup["side"],
            "entry": setup["entry"],
            "sl": setup["sl"],
            "tp1": setup["tp1"],
            "tp2": setup["tp2"],
            "h4_trend": info["h4_trend"],
            "zone_type": info["zone_type"],
            "poc_price": round(poc_val, 2) if poc_val else None,
            "score": setup.get("final_score", area["score"]),
            "labels": area["labels"],
            "user_status": None,
            "user_note": "",
            "auto_result": "OPEN"
        }
        for old_k in sorted(state["signals_log"].keys())[:-150]:
            del state["signals_log"][old_k]
        return True
    return False

def auto_check_open_signals(state, data):
    m5 = data["5m"]
    last_hi = float(m5["High"].iloc[-1])
    last_lo = float(m5["Low"].iloc[-1])
    for sig in state.get("signals_log", {}).values():
        if sig.get("auto_result") != "OPEN":
            continue
        if sig["side"] == "BUY":
            if last_lo <= sig["sl"]:
                sig["auto_result"] = "SL"
            elif last_hi >= sig["tp2"]:
                sig["auto_result"] = "TP2"
            elif last_hi >= sig["tp1"]:
                sig["auto_result"] = "TP1"
        else:
            if last_hi >= sig["sl"]:
                sig["auto_result"] = "SL"
            elif last_lo <= sig["tp2"]:
                sig["auto_result"] = "TP2"
            elif last_lo <= sig["tp1"]:
                sig["auto_result"] = "TP1"

# ============================ SIKLUS UTAMA ============================
def cycle(state, now):
    wib = now.astimezone(WIB)
    day_str = wib.strftime("%Y-%m-%d")

    changed = process_telegram_feedback(state, now)

    if wib.weekday() == 5 and wib.hour >= 9 and state.get("weekly_audit_sent") != day_str:
        if send_msg(build_weekly_audit(state, wib)):
            state["weekly_audit_sent"] = day_str
            changed = True

    if wib.weekday() < 5 and (wib.hour * 60 + wib.minute) >= (23 * 60 + 35) and state.get("daily_audit_sent") != day_str:
        if send_msg(build_daily_audit(state, wib)):
            state["daily_audit_sent"] = day_str
            changed = True

    if not market_open(now):
        if changed:
            save_state(state)
        return

    offset = get_broker_offset(state)
    data = load_market(now, broker_offset=offset)
    auto_check_open_signals(state, data)

    sess_key, sess_label = trading_window_wib(now)
    if not sess_key:
        save_state(state)
        return

    today_sigs = [s for s in state.get("signals_log", {}).values() if s.get("date") == day_str]
    if len(today_sigs) >= MAX_SIGNALS_PER_DAY:
        save_state(state)
        return

    sl_blocked, sl_reason = consecutive_sl_blocked(state, now)
    if sl_blocked:
        log("SKIP", sl_reason)
        save_state(state)
        return

    news = cached_news(state, now)
    blocked, reason = news_blocked(news, now)
    if blocked:
        log("SKIP", f"Ditahan karena {reason}")
        save_state(state)
        return

    info = analyze(data)
    if info.get("quiet"):
        log("SKIP", "Pasar terlalu sepi (quiet market filter)")
        save_state(state)
        return

    events = decide_strict(info, state, now)
    for _, setup in events[:1]:
        send_signal_card(data, info, setup, sess_key, sess_label, state, now)

    save_state(state)

def run_loop():
    end = time.time() + LOOP_MIN * 60
    flag = os.path.join(os.path.dirname(STATE_FILE), "continue")
    try:
        os.remove(flag)
    except OSError:
        pass
    state = load_state()
    start = datetime.now(timezone.utc)
    log("INFO", f"{BOT_NAME} aktif memantau 3 sesi wajib trading...")
    if start.timestamp() - state.get("alive_ping", 0) > 1800:
        if send_status_ping(start, state, is_test=False):
            state["alive_ping"] = start.timestamp()
            save_state(state)

    while time.time() < end - 30:
        began, now = time.time(), datetime.now(timezone.utc)
        try:
            cycle(state, now)
        except Exception as err:
            log("ERROR", f"Cycle error: {err}")
            traceback.print_exc()
        time.sleep(max(5.0, poll_interval() - (time.time() - began)))
    os.makedirs(os.path.dirname(flag), exist_ok=True)
    with open(flag, "w", encoding="utf-8") as fh:
        fh.write("lanjut")
    return 0

def main():
    mode = os.getenv("BOT_MODE", "")
    now = datetime.now(timezone.utc)
    state = load_state()
    if mode in ("cek", "tes") or "--cek" in sys.argv or "--once" in sys.argv:
        send_status_ping(now, state, is_test=True)
        return 0
    return run_loop()

if __name__ == "__main__":
    sys.exit(main())
