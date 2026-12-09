#!/usr/bin/env python3
"""SMA-Wächter: S&P 500 und PHLX Semiconductor (SOX), jeweils vs. 160d SMA.

Läuft jeden US-Börsentag 2 Stunden nach Handelsstart (11:30 Uhr New York,
= 17:30 Uhr deutscher Zeit) als GitHub Action. Vergleicht den aktuellen Kurs mit
dem 160d SMA, schickt eine Push-Nachricht über ntfy und schreibt docs/status.json
für die Status-Webseite.

SMA-Berechnung: die letzten n-1 Schlusskurse plus der aktuelle Kurs, also so,
wie ein Live-Chart (z. B. TradingView) den SMA im laufenden Handel zeigt.
Strategie "Trend + SOX (1x), sonst Geldmarkt" mit Volatility Targeting:
  SOX > SMA160  -> SOX-Quote = min(1x, 30 % / realisierte 20-Tage-Vola), Rest Geldmarkt
  SOX < SMA160  -> 100 % Geldmarkt
  Der S&P 500 wird nur informativ angezeigt.
"Trend gedreht" heißt: SOX heute auf der anderen Seite des SMA160 als beim
gestrigen Schlusskurs -> Push mit höchster Priorität.

Umgebungsvariablen:
  NTFY_TOPIC    ntfy-Topic (Pflicht für Push; ohne Topic wird nur status.json geschrieben)
  NTFY_SERVER   optional, Standard https://ntfy.sh
  FORCE_NOTIFY  "true" = Zeitfenster und Tagessperre ignorieren (manueller Test)
  PAGES_URL     optional, Link der beim Antippen der Nachricht geöffnet wird
  ONLY_ON_CROSS "true" = nur pushen, wenn der SOX-Trend dreht (Standard: täglich)
  CHECK_AFTER   optional, frühester Prüfzeitpunkt New Yorker Zeit, Standard "11:15"
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import math
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

HISTORY_DAYS = 260  # ca. 1 Jahr für den Chart auf der Webseite
VOL_LEN = 20       # Fenster für die realisierte Volatilität (Handelstage)
VOL_TARGET = 0.30  # Zielvolatilität der SOX-Position (30 % p. a.)
MAX_LEV = 1.0      # höchstens 1x investiert
STATUS_FILE = Path(__file__).parent / "docs" / "status.json"
NY = ZoneInfo("America/New_York")
BERLIN = ZoneInfo("Europe/Berlin")

INDICES = [
    {"key": "spx", "name": "S&P 500", "short": "S&P 500", "yahoo": "^GSPC", "stooq": "^spx", "sma": 160},
    {"key": "sox", "name": "PHLX SOX (Halbleiter)", "short": "SOX", "yahoo": "^SOX", "stooq": "^sox", "sma": 160},
]

MAX_SMA = max(i["sma"] for i in INDICES)  # längster SMA, bestimmt die benötigte Historie

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


# ---------------------------------------------------------------- Daten holen
def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def from_yahoo(symbol: str) -> tuple[list[tuple[str, float]], int | None]:
    """Tageskurse inkl. heutigem Live-Kurs. Gibt (rows, kurszeit_epoch) zurück."""
    last_err: Exception | None = None
    for host in ("query1", "query2"):
        url = (f"https://{host}.finance.yahoo.com/v8/finance/chart/"
               f"{urllib.parse.quote(symbol)}?range=2y&interval=1d&includePrePost=false")
        try:
            res = json.loads(http_get(url))["chart"]["result"][0]
            meta = res["meta"]
            off = int(meta.get("gmtoffset", 0))
            rows = []
            for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
                if c is not None:
                    d = dt.datetime.fromtimestamp(t + off, dt.timezone.utc).date().isoformat()
                    rows.append((d, float(c)))
            price, qt = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
            if price and qt:
                d = dt.datetime.fromtimestamp(qt + off, dt.timezone.utc).date().isoformat()
                if rows and rows[-1][0] == d:
                    rows[-1] = (d, float(price))
                elif not rows or d > rows[-1][0]:
                    rows.append((d, float(price)))
            return rows, qt
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise RuntimeError(f"Yahoo {symbol}: {last_err}")


def from_stooq(symbol: str) -> tuple[list[tuple[str, float]], int | None]:
    url = f"https://stooq.com/q/d/l/?s={urllib.parse.quote(symbol)}&i=d"
    text = http_get(url).decode("utf-8", "replace")
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        try:
            rows.append((r["Date"], float(r["Close"])))
        except (KeyError, ValueError):
            continue
    if not rows:
        raise RuntimeError(f"Stooq {symbol}: keine Daten")
    return rows, None


def load_series(idx: dict):
    errors = []
    for name, fn, sym in (("Yahoo", from_yahoo, idx["yahoo"]), ("Stooq", from_stooq, idx["stooq"])):
        try:
            rows, qt = fn(sym)
            rows = sorted(dict(rows).items())  # deduplizieren + sortieren
            if len(rows) >= MAX_SMA + 1:
                return rows, name, qt
            errors.append(f"{name}: nur {len(rows)} Tage")
        except Exception as e:  # noqa: BLE001
            errors.append(str(e))
    raise RuntimeError(f"{idx['short']}: " + " | ".join(errors))


# ---------------------------------------------------------------- Rechnen
def analyse(rows: list[tuple[str, float]], n: int) -> dict:
    dates = [d for d, _ in rows]
    px = [c for _, c in rows]
    sma: list[float | None] = [None] * len(px)
    s = sum(px[:n])
    sma[n - 1] = s / n
    for i in range(n, len(px)):
        s += px[i] - px[i - n]
        sma[i] = s / n

    # Realisierte Volatilität: Standardabweichung der letzten VOL_LEN
    # Log-Renditen, annualisiert mit Wurzel(252)
    rets = [math.log(px[k] / px[k - 1]) for k in range(1, len(px))]
    vol: list[float | None] = [None] * len(px)
    for k in range(VOL_LEN, len(px)):
        w = rets[k - VOL_LEN:k]  # Renditen bis einschließlich Tag k
        m = sum(w) / VOL_LEN
        vol[k] = math.sqrt(sum((x - m) ** 2 for x in w) / (VOL_LEN - 1)) * math.sqrt(252)

    i = len(px) - 1
    above = px[i] > sma[i]
    prev_above = px[i - 1] > sma[i - 1]  # gestriger Schlusskurs vs. gestriger SMA
    j = i
    while j - 1 >= n - 1 and (px[j - 1] > sma[j - 1]) == above:
        j -= 1

    start = max(n - 1, len(px) - HISTORY_DAYS)
    return {
        "date": dates[i],
        "price": round(px[i], 2),
        "sma_len": n,
        "sma": round(sma[i], 2),
        "diff_pct": round((px[i] / sma[i] - 1) * 100, 2),
        "above": above,
        "prev_above": prev_above,
        "crossed": above != prev_above,
        "since": dates[j],
        "streak_days": i - j + 1,
        "vol": round(vol[i], 4),
        "history": {
            "dates": dates[start:],
            "close": [round(c, 2) for c in px[start:]],
            "sma": [round(x, 2) for x in sma[start:]],
            "vol": [round(x, 4) for x in vol[start:]],
        },
    }


# ---------------------------------------------------------------- Formatieren
def de_num(x: float, dec: int = 0) -> str:
    s = f"{x:,.{dec}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def de_date(iso: str) -> str:
    return dt.date.fromisoformat(iso).strftime("%d.%m.%Y")


def weight(above: bool, vol: float) -> float:
    """Trend + SOX (1x), sonst Geldmarkt, mit Volatility Targeting:
    SOX über SMA160 -> SOX-Quote = min(1x, 30 % / realisierte 20-Tage-Vola), Rest Geldmarkt.
    SOX unter SMA160 -> 100 % Geldmarkt."""
    if not above or not vol:
        return 0.0
    return min(MAX_LEV, VOL_TARGET / vol)


def strategy(sox: dict) -> dict:
    h = sox["history"]
    w_hist = [round(weight(c > m, v), 4) for c, m, v in zip(h["close"], h["sma"], h["vol"])]
    w = weight(sox["above"], sox["vol"])
    return {
        "weight": round(w, 4),
        "cash": round(1 - w, 4),
        "trend": sox["above"],
        "trend_changed": sox["crossed"],
        "vol": sox["vol"],
        "vol_len": VOL_LEN,
        "target": VOL_TARGET,
        "max_lev": MAX_LEV,
        "prev_weight": w_hist[-2] if len(w_hist) > 1 else None,
        "history": {"dates": h["dates"], "weight": w_hist},
    }


def pct(x: float, dec: int = 0) -> str:
    return de_num(x * 100, dec) + " %"


def strategy_lines(st: dict) -> str:
    trend = "▲ über" if st["trend"] else "▼ unter"
    out = [f"Strategie: SOX {pct(st['weight'])} · Geldmarkt {pct(st['cash'])}",
           f"  Trend: SOX {trend} SMA160" + (" (heute gedreht!)" if st["trend_changed"] else "")]
    if st["trend"]:
        capped = " (Deckel 1x)" if st["weight"] >= st["max_lev"] else ""
        out.append(f"  Vola {st['vol_len']}T: {pct(st['vol'], 1)} → 30 % / {pct(st['vol'], 1)} = {pct(st['weight'])}{capped}")
    else:
        out.append(f"  Vola {st['vol_len']}T: {pct(st['vol'], 1)} (ohne Trend nicht investiert)")
    if st["prev_weight"] is not None:
        out.append(f"  Gestern (Schluss): SOX {pct(st['prev_weight'])}")
    return "\n".join(out)


def line_for(idx: dict, r: dict) -> str:
    arrow = "▲ über" if r["above"] else "▼ unter"
    sign = "+" if r["diff_pct"] >= 0 else ""
    days = r["streak_days"]
    cross = " (seit gestern gekreuzt!)" if r["crossed"] else ""
    return (f"{idx['short']} {arrow} SMA{r['sma_len']}{cross}\n"
            f"  {de_num(r['price'])} vs. {de_num(r['sma'])} ({sign}{de_num(r['diff_pct'], 1)} %)\n"
            f"  seit {de_date(r['since'])} · {days} Handelstag{'e' if days != 1 else ''}")


# ---------------------------------------------------------------- ntfy
def ntfy(title: str, message: str, priority: int, tags: list[str]) -> None:
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if not topic:
        print("NTFY_TOPIC fehlt – keine Push-Nachricht gesendet.")
        return
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    body = {"topic": topic, "title": title, "message": message,
            "priority": priority, "tags": tags}
    if os.environ.get("PAGES_URL"):
        body["click"] = os.environ["PAGES_URL"]
    req = urllib.request.Request(server + "/", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        print("ntfy:", r.status)


# ---------------------------------------------------------------- Ablauf
def main() -> int:
    force = os.environ.get("FORCE_NOTIFY", "").lower() == "true"
    only_cross = os.environ.get("ONLY_ON_CROSS", "").lower() == "true"
    after = dt.time.fromisoformat(os.environ.get("CHECK_AFTER") or "11:15")

    now_ny = dt.datetime.now(NY)
    today = now_ny.date().isoformat()

    old = {}
    if STATUS_FILE.exists():
        try:
            old = json.loads(STATUS_FILE.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            old = {}

    # Zwei Cron-Zeiten (wegen Sommer-/Winterzeit) – nur die passende arbeitet.
    if not force:
        if now_ny.weekday() >= 5:
            print("Wochenende – nichts zu tun."); return 0
        if now_ny.time() < after:
            print(f"Erst {now_ny:%H:%M} Uhr in New York – zu früh, warte auf den nächsten Lauf."); return 0
        if old.get("sent_date") == today:
            print("Heute schon gemeldet – nichts zu tun."); return 0

    results, errors, quote_times = {}, [], []
    for idx in INDICES:
        try:
            rows, src, qt = load_series(idx)
            r = analyse(rows, idx["sma"])
            r["source"] = src
            r["live"] = r["date"] == today
            results[idx["key"]] = r
            if qt:
                quote_times.append(qt)
        except Exception as e:  # noqa: BLE001
            errors.append(str(e))

    if errors and not results:
        ntfy("SMA-Wächter: Datenabruf fehlgeschlagen", "\n".join(errors), 2, ["warning"])
        print("\n".join(errors), file=sys.stderr)
        return 1

    if not force and not any(r["live"] for r in results.values()):
        print("Kein Kurs von heute – US-Börse vermutlich geschlossen (Feiertag)."); return 0

    st = strategy(results["sox"]) if "sox" in results else None

    qt = max(quote_times) if quote_times else None
    kurszeit = (dt.datetime.fromtimestamp(qt, BERLIN).strftime("%H:%M Uhr") if qt else "")

    lines = [strategy_lines(st), ""] if st else ["⚠ Keine SOX-Daten – Strategie nicht berechenbar", ""]
    for idx in INDICES:
        r = results.get(idx["key"])
        if r:
            lines.append(line_for(idx, r))
    if errors:
        lines.append("⚠ " + " | ".join(errors))
    stale = [i["short"] for i in INDICES if i["key"] in results and not results[i["key"]]["live"]]
    if stale:
        lines.append("Hinweis: kein Live-Kurs für " + ", ".join(stale) + " (letzter Schlusskurs)")
    msg = "\n".join(lines)
    print(msg)

    sent = False
    if st and st["trend_changed"]:
        if st["trend"]:
            title = f"🚨 Trend gedreht: SOX über SMA160 → SOX {pct(st['weight'])}"
        else:
            title = "🚨 Trend gedreht: SOX unter SMA160 → 100 % Geldmarkt"
        ntfy(title, msg, 5, ["rotating_light", "chart_with_upwards_trend" if st["trend"] else "chart_with_downwards_trend"])
        sent = True
    elif not only_cross or force:
        title = (f"SOX {pct(st['weight'])} · Geldmarkt {pct(st['cash'])}" if st else "SMAwatch: SOX-Daten fehlen")
        ntfy(f"{title} ({kurszeit})".replace(" ()", ""), msg, 3, ["bar_chart"])
        sent = True

    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATUS_FILE.write_text(json.dumps({
        "updated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "quote_utc": (dt.datetime.fromtimestamp(qt, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                      if qt else None),
        # Tagessperre nur, wenn regulär gemeldet wurde (ein Test blockiert den Tag nicht)
        "sent_date": today if (not force and (sent or only_cross)) else old.get("sent_date"),
        "names": {i["key"]: i["name"] for i in INDICES},
        "errors": errors,
        "strategy": st,
        "indices": results,
    }, ensure_ascii=False, indent=1), "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
