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
    # vrijednost i kvaliteta
    "price_sales_current": "ps",
    "enterprise_value_ebitda_ttm": "ev_ebitda",
    "earnings_per_share_diluted_ttm": "eps_razrijedjeni",
    "earnings_per_share_forecast_next_fy": "eps_prognoza",
    "total_revenue_ttm": "prihodi",
    "revenue_forecast_next_fy": "prihodi_prognoza",
    "total_revenue_yoy_growth_ttm": "rast_prihoda",
    "earnings_per_share_diluted_yoy_growth_ttm": "rast_eps",
    "net_margin_ttm": "neto_marza",
    "return_on_equity_fq": "roe",
    "free_cash_flow_margin_ttm": "fcf_marza",
    "debt_to_equity_fq": "dug_kapital",
    "current_ratio_fq": "tekuca_likvidnost",
    "price_target_1y": "ciljna_cijena",
    "price_target_1y_delta": "potencijal",
    "recommendation_mark": "preporuka_analiticara",
    "recommendation_total": "broj_analiticara",
    # kvaliteta
    "gross_margin_ttm": "bruto_marza",
    "return_on_assets_fq": "roa",
    "return_on_invested_capital_fq": "roic",
    # dividenda (neispravna polja se automatski preskaču)
    "dividend_amount_recent": "div_zadnja_iznos",
    "dividend_ex_date_recent": "div_zadnja_datum",
    "dividend_payment_date_recent": "div_zadnja_isplata",
    "dividends_per_share_fq": "div_po_dionici_kv",
    "dps_common_stock_prim_issue_fy": "div_po_dionici_god",
}

# Ocjena kvalitete: profitabilnost, marže, novčani tok i zaduženost (+1 više je bolje, -1 manje je bolje)
KVALITETA = [("roe", 1, 0.20), ("roic_eff", 1, 0.15), ("roa", 1, 0.10), ("bruto_marza", 1, 0.15),
             ("neto_marza", 1, 0.15), ("fcf_marza", 1, 0.15), ("dug_kapital", -1, 0.10)]

# Ocjena vrijednosti: skupine pokazatelja, težine i smjer (+1 = više je bolje, -1 = manje je bolje)
VRIJEDNOST = {
    "vrednovanje": (0.35, [("pe_eff", -1), ("fwd_pe_eff", -1), ("ps", -1), ("pb_eff", -1), ("ev_ebitda_eff", -1)]),
    "rast": (0.25, [("rast_prihoda", 1), ("rast_eps", 1), ("rast_prihoda_prognoza", 1), ("rast_eps_prognoza", 1)]),
    "profitabilnost": (0.20, [("neto_marza", 1), ("roe", 1), ("fcf_marza", 1)]),
    "fin_snaga": (0.10, [("dug_kapital", -1), ("tekuca_likvidnost", 1)]),
    "analiticari": (0.10, [("potencijal", 1), ("preporuka_eff", -1)]),
}
LOSE = 1e9  # vrijednost za "najgore moguće" (npr. negativna zarada kod P/E)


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


def yahoo_last_dividend(symbol):
    """Zadnja isplaćena dividenda s Yahooa: (datum, iznos po dionici, broj isplata u zadnjih 12 mj.)."""
    import yfinance as yf

    d = yf.Ticker(symbol).dividends
    if d is None or d.empty:
        return None
    zadnja = d.index[-1]
    god = d[d.index > zadnja - __import__("pandas").Timedelta(days=365)]
    return zadnja.strftime("%Y-%m-%d"), round(float(d.iloc[-1]), 4), int(len(god)), round(float(god.sum()), 4)


def tv_date(v):
    """TradingView datume vraća kao Unix vrijeme u sekundama."""
    try:
        return datetime.fromtimestamp(float(v), tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


_FX_HIST = None


def fx_history():
    """Povijesni dnevni tečajevi ECB-a {datum: {valuta: tečaj}} (učitava se samo jednom)."""
    global _FX_HIST
    if _FX_HIST is None:
        import csv
        import io
        import zipfile

        _FX_HIST = {}
        try:
            r = requests.get("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip", headers=HEADERS, timeout=60)
            r.raise_for_status()
            z = zipfile.ZipFile(io.BytesIO(r.content))
            rows = csv.DictReader(io.StringIO(z.read(z.namelist()[0]).decode("utf-8")))
            for row in rows:
                d = row.pop("Date")
                if d >= "2024-01-01":
                    _FX_HIST[d] = {k.strip(): float(v) for k, v in row.items() if k and k.strip() and v and v.strip() not in ("N/A", "")}
        except Exception as e:
            print(f"Povijesni tečajevi ECB-a nisu dostupni: {e}", file=sys.stderr)
    return _FX_HIST


def fx_on(date, cur):
    """Tečaj ECB-a (jedinica valute za 1 EUR) na dan ili zadnji radni dan prije njega."""
    if cur == "EUR":
        return 1.0
    hist = fx_history()
    for d in sorted((d for d in hist if d <= date), reverse=True)[:10]:
        if cur in hist[d]:
            return hist[d][cur]
    return None


def dividend_info(r, yahoo=None, tecaji=None):
    """Ima li dionica dividendu i kolika je zadnja isplata (u valuti trgovanja).

    TradingView iznose dividende daje u valuti izvještaja (često USD), preračunate po tečaju
    na dan dividende, pa ih vraćamo u valutu trgovanja po tečaju ECB-a s istog dana."""
    val = r.get("valuta")
    fval = r.get("valuta_fundamenta_izvorna") or val
    if not yahoo and r.get("div_zadnja_iznos") and fval and val and fval != val:
        datumi = {"dan bez dividende": tv_date(r.get("div_zadnja_datum")), "isplata": tv_date(r.get("div_zadnja_isplata"))}
        opcije = {}
        for opis, d in datumi.items():
            if d and fx_on(d, fval) and fx_on(d, val):
                opcije[opis] = r["div_zadnja_iznos"] / fx_on(d, fval) * fx_on(d, val)
        print(f"  dividenda {r['oznaka']}: {r['div_zadnja_iznos']:.4f} {fval} -> "
              + ", ".join(f"{k} {v:.4f} {val}" for k, v in opcije.items())
              + (f"; iz prinosa {r['div_prinos'] * r['cijena'] / 100:.4f}" if r.get("div_prinos") and r.get("cijena") else ""))
        izracun = opcije.get("dan bez dividende") or opcije.get("isplata")
        if izracun is None:  # rezerva: današnji tečaj
            t = dict(tecaji or {}, EUR=1.0)
            izracun = r["div_zadnja_iznos"] / t[fval] * t[val] if fval in t and val in t else None
        # TradingView prinos računa iz godišnje dividende u valuti trgovanja, pa za dionice s jednom
        # isplatom godišnje (većina ZSE-a) daje točan iznos bez tečajnih razlika.
        if izracun and r.get("div_prinos") and r.get("cijena"):
            iz_prinosa = r["div_prinos"] * r["cijena"] / 100
            if abs(iz_prinosa / izracun - 1) < 0.05:
                izracun = iz_prinosa
        faktor = izracun / r["div_zadnja_iznos"] if izracun is not None else None
        r["div_zadnja_iznos"] = round(izracun, 2) if izracun is not None else None
        if r.get("div_po_dionici_god"):
            r["div_po_dionici_god"] = r["div_po_dionici_god"] * faktor if faktor else None
    if yahoo:
        datum, iznos, n, god = yahoo
        r.update(div_zadnja=iznos, div_zadnja_datum=datum, div_isplata_godisnje=n, div_godisnje=god,
                 div_izvor="Yahoo Finance")
    elif r.get("div_zadnja_iznos"):
        r.update(div_zadnja=r["div_zadnja_iznos"], div_zadnja_datum=tv_date(r.get("div_zadnja_datum")),
                 div_izvor="TradingView")
    else:
        r["div_zadnja_datum"] = None
    if r.get("div_zadnja") is None and r.get("div_po_dionici_god"):
        r.update(div_zadnja=r["div_po_dionici_god"], div_izvor="TradingView (godišnje)")
    if r.get("div_zadnja") is not None and r.get("cijena") and r.get("cijena_eur"):
        r["div_zadnja_eur"] = r["div_zadnja"] * r["cijena_eur"] / r["cijena"]
    r["ima_dividendu"] = bool(r.get("div_zadnja") or (r.get("div_prinos") or 0) > 0)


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


def value_inputs(r, tec):
    """Pripremi izvedene pokazatelje za ocjenu vrijednosti."""
    eps = r.get("eps_razrijedjeni") if r.get("eps_razrijedjeni") is not None else r.get("eps")
    neg_earn = eps is not None and eps < 0
    pe = r.get("pe")
    r["pe_eff"] = pe if pe and pe > 0 else (LOSE if neg_earn else None)
    # P/E prema prognozi dobiti za iduću poslovnu godinu (EPS prognoza je u valuti izvještaja)
    fwd, fval, val = r.get("eps_prognoza"), r.get("valuta_fundamenta_izvorna") or r.get("valuta"), r.get("valuta")
    fwd_local = fwd / tec[fval] * tec[val] if fwd is not None and fval in tec and val in tec else None
    r["eps_prognoza_lokalno"] = fwd_local
    if fwd_local is not None and r.get("cijena"):
        r["fwd_pe"] = r["cijena"] / fwd_local if fwd_local > 0 else None
        r["fwd_pe_eff"] = r["fwd_pe"] if fwd_local > 0 else LOSE
    pb = r.get("pb")
    r["pb_eff"] = pb if pb is not None and pb > 0 else (LOSE if pb is not None else None)
    ev = r.get("ev_ebitda")
    r["ev_ebitda_eff"] = ev if ev is not None and ev > 0 else (LOSE if ev is not None else None)
    if r.get("prihodi_prognoza") and r.get("prihodi"):
        r["rast_prihoda_prognoza"] = (r["prihodi_prognoza"] / r["prihodi"] - 1) * 100
    if fwd_local is not None and eps not in (None, 0):
        r["rast_eps_prognoza"] = (fwd_local - eps) / abs(eps) * 100
    # PEG (Peter Lynch): P/E / rast dobiti; koristi prognozu rasta za iduću godinu, inače ostvareni rast
    rasti = [x for x in (r.get("rast_eps"), r.get("rast_eps_prognoza")) if x is not None]
    g = min(50.0, sum(rasti) / len(rasti)) if rasti else None  # Lynch: rast iznad ~50 % nije održiv
    r["rast_za_peg"] = g
    pe_for_peg = r.get("pe")
    r["peg"] = pe_for_peg / g if pe_for_peg and pe_for_peg > 0 and g and g > 0 else None
    r["roic_eff"] = r.get("roic") if r.get("roic") is not None else r.get("roe")
    # preporuka analitičara: 1 = jaka kupnja ... 5 = jaka prodaja; manje od 3 analitičara = premalo pouzdano
    n = r.get("broj_analiticara") or 0
    r["preporuka_eff"] = r.get("preporuka_analiticara") if n >= 3 else None
    if n < 3:
        r["potencijal_eff_napomena"] = "premalo analitičara" if n else None


def rank_value(records):
    total_w = sum(w for w, _ in VRIJEDNOST.values())
    for grupa, (w, metrike) in VRIJEDNOST.items():
        for key, smjer in metrike:
            vals = [(r.get(key) * smjer) if r.get(key) is not None else None for r in records]
            pct = percentile_ranks(vals)
            for r, p in zip(records, pct):
                r.setdefault("_pv", {}).setdefault(grupa, []).append(p)
    for r in records:
        skupine, num, den = {}, 0.0, 0.0
        for grupa, (w, _) in VRIJEDNOST.items():
            ps = [p for p in r["_pv"][grupa] if p is not None]
            if ps:
                skupine[grupa] = round(sum(ps) / len(ps), 1)
                num += w * skupine[grupa]
                den += w
        r["vrijednost_skupine"] = skupine
        # ocjena se daje samo ako postoje barem 3 od 5 skupina i vrednovanje
        r["ocjena_vrijednosti"] = round(num / den, 1) if len(skupine) >= 3 and "vrednovanje" in skupine else None
        del r["_pv"]
    order = sorted([r for r in records if r["ocjena_vrijednosti"] is not None], key=lambda r: -r["ocjena_vrijednosti"])
    for i, r in enumerate(order, 1):
        r["rang_vrijednosti"] = i


def rank_quality(records):
    pct = {k: percentile_ranks([(r.get(k) * d) if r.get(k) is not None else None for r in records])
           for k, d, _ in KVALITETA}
    for i, r in enumerate(records):
        num = den = 0.0
        n = 0
        for k, _, w in KVALITETA:
            p = pct[k][i]
            if p is not None:
                num += w * p
                den += w
                n += 1
        r["ocjena_kvalitete"] = round(num / den, 1) if n >= 4 else None
    order = sorted([r for r in records if r["ocjena_kvalitete"] is not None], key=lambda r: -r["ocjena_kvalitete"])
    for i, r in enumerate(order, 1):
        r["rang_kvalitete"] = i


def _uvjet(opis, vrijednost, ok):
    return {"opis": opis, "vrijednost": vrijednost, "ok": ok}


def _f(v, d=1, suf=""):
    return "–" if v is None else f"{v:,.{d}f}{suf}".replace(",", " ").replace(".", ",")


def investor_filters(records):
    """Pojednostavljeni kriteriji poznatih investitora. ok: True/False, None = nema podataka."""
    # Greenblatt: gornja trećina po povratu na kapital i po prinosu zarade (1 / EV/EBITDA)
    def top_third(key, sign):
        vals = sorted([r[key] * sign for r in records if r.get(key) is not None], reverse=True)
        return vals[max(0, len(vals) // 3 - 1)] if vals else None
    for r in records:
        ev = r.get("ev_ebitda")
        r["prinos_zarade"] = 100 / ev if ev and ev > 0 else (-1.0 if ev is not None else None)
    prag_roc, prag_ey = top_third("roic_eff", 1), top_third("prinos_zarade", 1)

    for r in records:
        pe, pb, de = r.get("pe"), r.get("pb"), r.get("dug_kapital")
        eps_neg = (r.get("eps") or 0) < 0
        pe_ok = None if pe is None and not eps_neg else (pe is not None and 0 < pe)
        c, f = r.get("cijena"), {}

        def ok(cond, *vals):
            return None if any(v is None for v in vals) else bool(cond)

        f["graham"] = [
            _uvjet("P/E pozitivan i ispod 15", _f(pe), False if eps_neg else ok(pe is not None and 0 < pe < 15, pe)),
            _uvjet("P/E × P/B ispod 22,5", _f(pe * pb if pe and pb else None), False if eps_neg else ok(pe and pb and 0 < pe * pb <= 22.5, pe, pb)),
            _uvjet("Isplaćuje dividendu", _f(r.get("div_prinos"), 2, " %"), ok((r.get("div_prinos") or 0) > 0, r.get("div_prinos"))),
        ]
        f["buffett"] = [
            _uvjet("ROE iznad 15 %", _f(r.get("roe"), 1, " %"), ok((r.get("roe") or 0) > 15, r.get("roe"))),
            _uvjet("Neto marža iznad 10 %", _f(r.get("neto_marza"), 1, " %"), ok((r.get("neto_marza") or 0) > 10, r.get("neto_marza"))),
            _uvjet("Dug / kapital ispod 0,5", _f(de, 2), ok(de is not None and de < 0.5, de)),
            _uvjet("Pozitivan slobodni novčani tok", _f(r.get("fcf_marza"), 1, " %"), ok((r.get("fcf_marza") or 0) > 0, r.get("fcf_marza"))),
        ]
        peg = r.get("peg")
        f["lynch"] = [
            _uvjet("PEG između 0 i 1", _f(peg, 2), False if eps_neg else ok(peg is not None and 0 < peg < 1, peg)),
            _uvjet("Dug / kapital ispod 1", _f(de, 2), ok(de is not None and de < 1, de)),
        ]
        f["greenblatt"] = [
            _uvjet("Gornja trećina po povratu na kapital", _f(r.get("roic_eff"), 1, " %"), ok(r.get("roic_eff") is not None and prag_roc is not None and r["roic_eff"] >= prag_roc, r.get("roic_eff"))),
            _uvjet("Gornja trećina po prinosu zarade", _f(r.get("prinos_zarade"), 1, " %"), ok(r.get("prinos_zarade") is not None and prag_ey is not None and r["prinos_zarade"] >= prag_ey, r.get("prinos_zarade"))),
        ]
        mx = r.get("max_52t")
        od_vrha = (c / mx - 1) * 100 if c and mx else None
        r["od_vrha_52t"] = od_vrha
        f["oneil"] = [
            _uvjet("Cijena iznad prosjeka 200 dana", f"{_f(c, 2)} / {_f(r.get('sma200'), 2)}", ok(c and r.get("sma200") and c > r["sma200"], c, r.get("sma200"))),
            _uvjet("Rast dobiti iznad 25 %", _f(r.get("rast_eps"), 1, " %"), ok((r.get("rast_eps") or 0) > 25, r.get("rast_eps"))),
            _uvjet("Najviše 15 % ispod godišnjeg vrha", _f(od_vrha, 1, " %"), ok(od_vrha is not None and od_vrha >= -15, od_vrha)),
        ]
        kv = r.get("ocjena_kvalitete")
        f["templeton"] = [
            _uvjet("Barem 30 % ispod godišnjeg vrha", _f(od_vrha, 1, " %"), ok(od_vrha is not None and od_vrha <= -30, od_vrha)),
            _uvjet("Kvalitetna tvrtka (kvaliteta 60+)", _f(kv, 0), ok(kv is not None and kv >= 60, kv)),
            _uvjet("Jeftina (P/E ispod 20)", _f(pe), False if eps_neg else ok(pe is not None and 0 < pe < 20, pe)),
        ]
        out = {}
        for k, uvjeti in f.items():
            vals = [u["ok"] for u in uvjeti]
            out[k] = {"uvjeti": uvjeti,
                      "prolazi": False if False in vals else (None if None in vals else True)}
        r["filtri"] = out
        r["broj_filtara"] = sum(1 for v in out.values() if v["prolazi"])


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
                    "opis": s.get("opis"), "razlog_odabira": s.get("razlog_odabira"),
                    "vrsta_odabira": s.get("vrsta_odabira")})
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
        r["valuta_fundamenta_izvorna"] = fval
        tec = dict(tecaji, EUR=1.0)
        if fval and val and fval != val and fval in tec and val in tec:
            for key in ("trzisna_kap", "eps", "eps_razrijedjeni"):
                if r.get(key) is not None:
                    r[key] = r[key] / tec[fval] * tec[val]
            r["valuta_fundamenta"] = val
        r["trzisna_kap_eur"] = r["trzisna_kap"] * k if k and r.get("trzisna_kap") is not None else None
        value_inputs(r, tec)
    rank_value(records)
    rank_quality(records)
    investor_filters(records)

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
        div = None
        if s.get("yahoo"):
            try:
                div = yahoo_last_dividend(s["yahoo"])
            except Exception as e:
                print(f"Dividende s Yahooa nisu dostupne za {s['yahoo']}: {e}", file=sys.stderr)
        for r in records:
            if r["oznaka"] == s["oznaka"]:
                dividend_info(r, div, tecaji)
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
