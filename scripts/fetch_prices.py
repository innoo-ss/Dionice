"""Dnevno prikupljanje cijena i pokazatelja za dionice iz config.json.

Glavni izvor: TradingView screener (pokriva i Zagrebačku burzu i strane burze).
Rezervni izvor za strane dionice: Yahoo Finance (yfinance).
Rezultat se sprema u SQLite bazu data/dionice.db i u docs/data/latest.json za web stranicu.
"""
import json
import math
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
DB_PATH = ROOT / "data" / "dionice.db"
OUT_PATH = ROOT / "docs" / "data" / "latest.json"
HIST_DIR = ROOT / "docs" / "data" / "povijest"

TV_URL = "https://scanner.tradingview.com/global/scan"
HEADERS = {"User-Agent": "Mozilla/5.0 (dionice-agent)", "Content-Type": "application/json"}

# TradingView polje -> naše polje
TV_FIELDS = {
    "close": "cijena",
    "currency": "valuta",
    "change": "promjena_1d",
    "volume": "volumen",
    "average_volume_30d_calc": "prosj_volumen_30d",
    "market_cap_basic": "trzisna_kap",
    "price_earnings_ttm": "pe",
    "price_book_ratio": "pb",
    "earnings_per_share_basic_ttm": "eps",
    "dividends_yield_current": "div_prinos",
    "Perf.W": "perf_1t",
    "Perf.1M": "perf_1m",
    "Perf.3M": "perf_3m",
    "Perf.6M": "perf_6m",
    "Perf.YTD": "perf_ytd",
    "Perf.Y": "perf_1g",
    "price_52_week_high": "max_52t",
    "price_52_week_low": "min_52t",
    "SMA50": "sma50",
    "SMA200": "sma200",
    "RSI": "rsi",
    "Volatility.M": "volatilnost_m",
    "beta_1_year": "beta",
    "Recommend.All": "tehnicka_preporuka",
    "sector": "sektor",
    "fundamental_currency_code": "valuta_fundamenta",
}


def clean(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def tv_scan(tickers, fields):
    body = {"symbols": {"tickers": tickers, "query": {"types": []}}, "columns": fields}
    r = requests.post(TV_URL, json=body, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.json().get("data", [])


def fetch_tradingview(stocks):
    tickers = [s["tv"] for s in stocks]
    fields = list(TV_FIELDS)
    try:
        rows = tv_scan(tickers, fields)
    except requests.HTTPError as e:
        # Ako neko polje ne postoji, pokušaj polje po polje pa izbaci neispravna.
        print(f"TradingView greška s punim popisom polja: {e}; provjeravam polja pojedinačno", file=sys.stderr)
        ok = []
        for f in fields:
            try:
                tv_scan(tickers[:1], [f])
                ok.append(f)
            except requests.HTTPError:
                print(f"  polje '{f}' nije dostupno, preskačem", file=sys.stderr)
        fields = ok
        rows = tv_scan(tickers, fields)
    result = {}
    for row in rows:
        rec = {TV_FIELDS[f]: clean(v) for f, v in zip(fields, row["d"])}
        result[row["s"]] = rec
    return result


def fetch_yahoo(symbol):
    import yfinance as yf

    t = yf.Ticker(symbol)
    hist = t.history(period="1y", interval="1d", auto_adjust=False)
    if hist.empty:
        return None
    close = hist["Close"]
    last = float(close.iloc[-1])

    def perf(days):
        if len(close) <= days:
            return None
        return (last / float(close.iloc[-1 - days]) - 1) * 100

    ytd = close[close.index.year == close.index[-1].year]
    info = {}
    try:
        info = t.info or {}
    except Exception:
        pass
    return {
        "cijena": last,
        "valuta": info.get("currency"),
        "promjena_1d": perf(1),
        "volumen": float(hist["Volume"].iloc[-1]),
        "prosj_volumen_30d": float(hist["Volume"].tail(30).mean()),
        "trzisna_kap": info.get("marketCap"),
        "pe": info.get("trailingPE"),
        "pb": info.get("priceToBook"),
        "eps": info.get("trailingEps"),
        "div_prinos": (info.get("dividendYield") or 0) or None,
        "perf_1t": perf(5),
        "perf_1m": perf(21),
        "perf_3m": perf(63),
        "perf_6m": perf(126),
        "perf_ytd": (last / float(ytd.iloc[0]) - 1) * 100 if len(ytd) else None,
        "perf_1g": perf(len(close) - 1) if len(close) > 200 else None,
        "max_52t": float(hist["High"].max()),
        "min_52t": float(hist["Low"].min()),
        "sma50": float(close.tail(50).mean()) if len(close) >= 50 else None,
        "sma200": float(close.tail(200).mean()) if len(close) >= 200 else None,
        "rsi": rsi14(close),
        "beta": info.get("beta"),
        "sektor": info.get("sector"),
        "izvor": "Yahoo Finance",
    }


def yahoo_history(symbol):
    import yfinance as yf

    hist = yf.Ticker(symbol).history(period="1y", interval="1d", auto_adjust=False)
    if hist.empty:
        return None
    return [[i.strftime("%Y-%m-%d"), round(float(c), 4), int(v) if v == v else None]
            for i, c, v in zip(hist.index, hist["Close"], hist["Volume"]) if c == c]


def fx_rates():
    """Tečajevi ECB-a: koliko jedinica strane valute vrijedi 1 EUR."""
    import xml.etree.ElementTree as ET

    try:
        r = requests.get("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml", headers=HEADERS, timeout=30)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        return {c.get("currency"): float(c.get("rate")) for c in root.iter() if c.get("currency")}
    except Exception as e:
        print(f"Tečajevi ECB-a nisu dostupni: {e}", file=sys.stderr)
        return {}


def trading_date(now):
    """Datum zadnjeg trgovinskog dana na koji se odnose cijene (jutarnje pokretanje = prethodni dan)."""
    d = now - timedelta(days=1) if now.hour < 12 else now
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def rsi14(close):
    if len(close) < 15:
        return None
    d = close.diff().dropna()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    down = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
    if down == 0:
        return 100.0
    return float(100 - 100 / (1 + up / down))


def percentile_ranks(values):
    """Vrati percentil (0-100) za svaku vrijednost; None ostaje None."""
    present = sorted(v for v in values if v is not None)
    n = len(present)
    out = []
    for v in values:
        if v is None or n == 0:
            out.append(None)
        elif n == 1:
            out.append(50.0)
        else:
            below = sum(1 for p in present if p < v)
            equal = sum(1 for p in present if p == v)
            out.append((below + (equal - 1) / 2) / (n - 1) * 100)
    return out


def trend_score(rec):
    """0-100: je li cijena iznad SMA50 i SMA200 te je li SMA50 iznad SMA200."""
    c, s50, s200 = rec.get("cijena"), rec.get("sma50"), rec.get("sma200")
    if c is None or (s50 is None and s200 is None):
        return None
    pts, total = 0, 0
    for cond in (
        (s50 is not None, c > (s50 or 0)),
        (s200 is not None, c > (s200 or 0)),
        (s50 is not None and s200 is not None, (s50 or 0) > (s200 or 0)),
    ):
        if cond[0]:
            total += 1
            pts += 1 if cond[1] else 0
    return pts / total * 100 if total else None


def rank(records):
    weights = CONFIG["rangiranje"]["tezine"]
    for r in records:
        r["trend"] = trend_score(r)
    pct = {k: percentile_ranks([r.get(k) for r in records]) for k in weights}
    for i, r in enumerate(records):
        num = den = 0.0
        for k, w in weights.items():
            p = pct[k][i]
            if p is not None:
                num += w * p
                den += w
        r["ocjena"] = round(num / den, 1) if den else None
    records.sort(key=lambda r: (r["ocjena"] is None, -(r["ocjena"] or 0)))
    for i, r in enumerate(records, 1):
        r["rang"] = i if r["ocjena"] is not None else None
    return records


def init_db(con):
    con.execute(
        """CREATE TABLE IF NOT EXISTS cijene (
            datum TEXT NOT NULL,
            oznaka TEXT NOT NULL,
            podaci TEXT NOT NULL,
            cijena REAL,
            promjena_1d REAL,
            ocjena REAL,
            rang INTEGER,
            PRIMARY KEY (datum, oznaka)
        )"""
    )


def main():
    stocks = CONFIG["dionice"]
    now = datetime.now(timezone.utc)
    try:
        tv = fetch_tradingview(stocks)
    except Exception as e:
        print(f"TradingView nedostupan: {e}", file=sys.stderr)
        tv = {}

    records = []
    for s in stocks:
        rec = tv.get(s["tv"])
        if rec and rec.get("cijena") is not None:
            rec["izvor"] = "TradingView"
        elif s.get("yahoo"):
            try:
                rec = fetch_yahoo(s["yahoo"])
            except Exception as e:
                print(f"Yahoo greška za {s['yahoo']}: {e}", file=sys.stderr)
                rec = None
        if not rec:
            print(f"Nema podataka za {s['naziv']} ({s['tv']})", file=sys.stderr)
            rec = {"greska": "Podaci trenutno nisu dostupni"}
        rec.update({"naziv": s["naziv"], "oznaka": s["oznaka"], "burza": s["burza"],
                    "odabrao_agent": bool(s.get("odabrao_agent")),
                    "opis": s.get("opis"), "razlog_odabira": s.get("razlog_odabira")})
        records.append(rec)

    records = rank(records)

    # Preračun u eure po dnevnom referentnom tečaju ECB-a
    tecaji = fx_rates()
    for r in records:
        val = r.get("valuta")
        k = 1.0 if val == "EUR" else (1 / tecaji[val] if val in tecaji else None)
        r["eur_tecaj"] = k
        r["cijena_eur"] = r["cijena"] * k if k and r.get("cijena") is not None else None
        # Fundamentalni podaci (tržišna kap., EPS) na TradingViewu mogu biti u valuti izvještaja (npr. USD),
        # pa ih preračunavamo u valutu trgovanja i u eure.
        fval = r.get("valuta_fundamenta") or val
        tec = dict(tecaji, EUR=1.0)
        if fval and val and fval != val and fval in tec and val in tec:
            for key in ("trzisna_kap", "eps"):
                if r.get(key) is not None:
                    r[key] = r[key] / tec[fval] * tec[val]
            r["valuta_fundamenta"] = val
        r["trzisna_kap_eur"] = r["trzisna_kap"] * k if k and r.get("trzisna_kap") is not None else None

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    init_db(con)
    datum = trading_date(now).strftime("%Y-%m-%d")
    for r in records:
        if r.get("cijena") is None:
            continue
        con.execute(
            "INSERT OR REPLACE INTO cijene VALUES (?,?,?,?,?,?,?)",
            (datum, r["oznaka"], json.dumps(r, ensure_ascii=False), r.get("cijena"),
             r.get("promjena_1d"), r.get("ocjena"), r.get("rang")),
        )
    con.commit()

    # Vlastita povijest dnevnih zapisa iz baze
    vlastita = {}
    for oznaka, d, c in con.execute("SELECT oznaka, datum, cijena FROM cijene ORDER BY datum"):
        vlastita.setdefault(oznaka, []).append([d, c, None])
    con.close()

    # Povijest za grafove: godina dnevnih cijena s Yahooa gdje postoji, inače vlastiti zapisi
    HIST_DIR.mkdir(parents=True, exist_ok=True)
    povijest = {}
    for s in stocks:
        rows, izvor = None, "vlastiti dnevni zapisi"
        if s.get("yahoo"):
            try:
                rows = yahoo_history(s["yahoo"])
                izvor = "Yahoo Finance"
            except Exception as e:
                print(f"Povijest s Yahooa nije dostupna za {s['yahoo']}: {e}", file=sys.stderr)
        if not rows:
            rows, izvor = vlastita.get(s["oznaka"], []), "vlastiti dnevni zapisi"
        (HIST_DIR / f"{s['oznaka']}.json").write_text(
            json.dumps({"izvor": izvor, "podaci": rows}, ensure_ascii=False), encoding="utf-8")
        povijest[s["oznaka"]] = [[d, c] for d, c, _ in rows[-90:]]

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(
            {"azurirano": now.isoformat(timespec="minutes"), "dionice": records, "povijest": povijest,
             "tecaji_ecb": tecaji},
            ensure_ascii=False, indent=1,
        ),
        encoding="utf-8",
    )
    ok = sum(1 for r in records if r.get("cijena") is not None)
    print(f"Spremljeno {ok}/{len(records)} dionica u {OUT_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
