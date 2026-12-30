"""Dnevno prikupljanje cijena i pokazatelja za dionice iz config.json.

Glavni izvor: TradingView screener (pokriva i Zagrebačku burzu i strane burze).
Rezervni izvor za strane dionice: Yahoo Finance (yfinance).
Rezultat se sprema u SQLite bazu data/dionice.db i u docs/data/latest.json za web stranicu.
"""
import json
import math
import sqlite3
import statistics
import sys
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

import requests

import podjele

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
    # usporedba s industrijom, dulja razdoblja, zdravlje, dividenda, kalendar
    "industry": "industrija",
    "Perf.3Y": "perf_3g",
    "Perf.5Y": "perf_5g",
    "piotroski_f_score_ttm": "piotroski",
    "piotroski_f_score_fy": "piotroski_god",
    "altman_z_score_ttm": "altman_z",
    "net_debt_to_ebitda_fq": "neto_dug_ebitda",
    "interst_cover_fy": "pokrivenost_kamata",
    "dividend_payout_ratio_fy": "omjer_isplate",
    "continuous_dividend_payout": "div_godina_zaredom",
    "continuous_dividend_growth": "div_rast_godina_zaredom",
    "dps_common_stock_prim_issue_yoy_growth_fy": "div_rast",
    "earnings_release_next_date": "sljedeci_rezultati",
    "earnings_release_date": "zadnji_rezultati",
    "eps_surprise_percent_fq": "eps_iznenadjenje",
    "price_free_cash_flow_ttm": "p_fcf",
    "float_shares_percent_current": "free_float",
}

# Referentna skupina: sve dionice svijeta s tržišnom kapitalizacijom iznad 1 mlrd. USD.
# Momentum i prognoze analitičara uspoređuju se sa cijelom skupinom, a vrednovanje, rast,
# profitabilnost i zaduženost s tvrtkama iste industrije (ili sektora ako ih je premalo).
UNIVERSE_FIELDS = [
    "close", "currency", "fundamental_currency_code", "industry", "sector", "Perf.W", "Perf.1M", "Perf.3M",
    "Perf.6M", "Perf.Y", "SMA50", "SMA200", "price_earnings_ttm", "price_book_ratio", "price_sales_current",
    "enterprise_value_ebitda_ttm", "earnings_per_share_basic_ttm", "earnings_per_share_diluted_ttm",
    "earnings_per_share_forecast_next_fy", "total_revenue_ttm", "revenue_forecast_next_fy",
    "total_revenue_yoy_growth_ttm", "earnings_per_share_diluted_yoy_growth_ttm", "net_margin_ttm",
    "return_on_equity_fq", "free_cash_flow_margin_ttm", "debt_to_equity_fq", "current_ratio_fq",
    "price_target_1y_delta", "recommendation_mark", "recommendation_total", "gross_margin_ttm",
    "return_on_assets_fq", "return_on_invested_capital_fq", "price_free_cash_flow_ttm",
]
MIN_PEERS = 15

# Momentum: dionica se uspoređuje s dionicama istog tržišta, pa se valute i kretanje cijele burze izjednače.
TRZISTA = {"US": ("američke dionice (NYSE i NASDAQ, iznad 1 mlrd. USD)", {"NYSE", "NASDAQ", "AMEX"}),
           "DE": ("njemačke dionice (iznad 1 mlrd. USD)", {"XETR", "FWB"}),
           "ZSE": ("dionice Zagrebačke burze kojima se redovito trguje", None)}
BURZA_TRZISTE = {"NASDAQ": "US", "NYSE": "US", "XETRA": "DE", "ZSE": "ZSE"}
ZSE_MIN_PROMET = 5000  # EUR dnevno (prosjek 30 dana); rijetko trgovane dionice ne ulaze u usporedbu

# Usporedni indeksi po burzi; za Zagrebačku burzu računamo vlastiti prosjek tržišta (TradingView nema CROBEX).
INDEKSI = {"SP:SPX": "S&P 500", "XETR:DAX": "DAX", "AMEX:URTH": "MSCI World (svjetsko tržište)"}
BURZA_INDEKS = {"ZSE": "ZSE", "NASDAQ": "SP:SPX", "NYSE": "SP:SPX", "XETRA": "XETR:DAX"}
PERF_POLJA = [("change", "promjena_1d"), ("Perf.W", "perf_1t"), ("Perf.1M", "perf_1m"), ("Perf.3M", "perf_3m"),
              ("Perf.6M", "perf_6m"), ("Perf.YTD", "perf_ytd"), ("Perf.Y", "perf_1g"), ("Perf.3Y", "perf_3g"),
              ("Perf.5Y", "perf_5g")]
PERIOD_DANA = {"perf_1t": 7, "perf_1m": 30, "perf_3m": 91, "perf_6m": 182, "perf_1g": 365, "perf_3g": 1095,
               "perf_5g": 1826}

# Ocjena kvalitete: profitabilnost, marže, novčani tok i zaduženost (+1 više je bolje, -1 manje je bolje)
KVALITETA = [("roe", 1, 0.20), ("roic_eff", 1, 0.15), ("roa", 1, 0.10), ("bruto_marza", 1, 0.15),
             ("neto_marza", 1, 0.15), ("fcf_marza", 1, 0.15), ("dug_kapital", -1, 0.10)]

# Ocjena vrijednosti: skupine pokazatelja, težine i smjer (+1 = više je bolje, -1 = manje je bolje)
VRIJEDNOST = {
    "vrednovanje": (0.35, [("pe_eff", -1), ("fwd_pe_eff", -1), ("ps", -1), ("pb_eff", -1), ("ev_ebitda_eff", -1), ("p_fcf_eff", -1)]),
    "rast": (0.25, [("rast_prihoda", 1), ("rast_eps", 1), ("rast_prihoda_prognoza", 1), ("rast_eps_prognoza", 1)]),
    "profitabilnost": (0.20, [("neto_marza", 1), ("roe", 1), ("fcf_marza", 1)]),
    "fin_snaga": (0.10, [("dug_kapital", -1), ("tekuca_likvidnost", 1)]),
    "analiticari": (0.10, [("potencijal", 1), ("preporuka_eff", -1)]),
}
VRIJEDNOST_USPOREDBA = {"vrednovanje": "industrija", "rast": "industrija", "profitabilnost": "industrija",
                        "fin_snaga": "industrija", "analiticari": "svijet"}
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


def _ascii(t):
    import unicodedata
    return unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().upper()


def trazi_simbol(s):
    """Dionica bez podataka: potraži je na TradingViewu po oznaci i nazivu (oznake se znaju promijeniti).
    Ispiše kandidate; vrati novi simbol samo ako je kandidat jednoznačan (dionica iste oznake s cijenom)."""
    burza, kod = s["tv"].split(":")
    stupci = ["name", "description", "type", "close", "currency", "exchange"]
    upiti = [[{"left": "name", "operation": "match", "right": kod}],
             [{"left": "description", "operation": "match", "right": _ascii(s["naziv"].split()[0])}]]
    nadjeno = {}
    for f in upiti:
        try:
            r = requests.post(TV_URL, json={"filter": f, "columns": stupci, "range": [0, 15]},
                              headers=HEADERS, timeout=30)
            r.raise_for_status()
            for x in r.json().get("data", []):
                nadjeno[x["s"]] = dict(zip(stupci, x["d"]))
        except Exception as e:
            print(f"  pretraga {f[0]['right']}: {e}", file=sys.stderr)
    for sym, d in nadjeno.items():
        print(f"  kandidat za {s['tv']}: {sym} · {d.get('description')} · {d.get('type')} · {d.get('close')} {d.get('currency')}",
              file=sys.stderr)
    ok = [sym for sym, d in nadjeno.items() if d.get("type") == "stock" and d.get("close") is not None
          and str(d.get("name") or "").upper().startswith(kod.upper()) and d.get("exchange") in (burza, None)]
    if not nadjeno:
        print(f"  TradingView nema ništa za {kod} ni {s['naziv']}", file=sys.stderr)
    return ok[0] if len(ok) == 1 and ok[0] != s["tv"] else None


# Polja koja TradingView možda nema za sve dionice. Traže se zasebno, da greška ne pokrene provjeru
# svih polja jedno po jedno u glavnom upitu.
TV_EXTRA = {"dividend_ex_date_upcoming": "div_sljedeca_datum", "dividend_amount_upcoming": "div_sljedeca_iznos",
            # kvaliteta zarade: novac iz poslovanja (TTM) i operativna marža
            "cash_f_operating_activities_ttm": "novac_poslovanje", "operating_margin_ttm": "operativna_marza"}


def fetch_tv_extra(stocks):
    tickers = [s["tv"] for s in stocks]
    out = {}
    for f, k in TV_EXTRA.items():
        try:
            rows = tv_scan(tickers, [f])
        except Exception as e:
            print(f"TradingView polje '{f}' nije dostupno: {e}", file=sys.stderr)
            continue
        for row in rows:
            out.setdefault(row["s"], {})[k] = clean(row["d"][0])
    return out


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
                if d >= "2020-06-01":
                    _FX_HIST[d] = {k.strip(): float(v) for k, v in row.items() if k and k.strip() and v and v.strip() not in ("N/A", "")}
        except Exception as e:
            print(f"Povijesni tečajevi ECB-a nisu dostupni: {e}", file=sys.stderr)
    return _FX_HIST


def fx_on(date, cur, strogo_prije=False):
    """Tečaj ECB-a (jedinica valute za 1 EUR) na dan ili zadnji radni dan prije njega."""
    if cur == "EUR":
        return 1.0
    hist = fx_history()
    for d in sorted((d for d in hist if (d < date if strogo_prije else d <= date)), reverse=True)[:10]:
        if cur in hist[d]:
            return hist[d][cur]
    return None


def eur_returns(r, now):
    """Prinosi preračunati u eure (za dionice u stranoj valuti uključuju promjenu tečaja)."""
    val, out = r.get("valuta"), {}
    danas = now.strftime("%Y-%m-%d")
    for key in ["promjena_1d", "perf_1t", "perf_1m", "perf_3m", "perf_6m", "perf_ytd", "perf_1g", "perf_3g", "perf_5g"]:
        p = r.get(key)
        if p is None or not val:
            continue
        if val == "EUR":
            out[key] = p
            continue
        hist = fx_history()
        zadnji = max((d for d in hist if d <= danas), default=None)
        if not zadnji:
            continue
        if key == "promjena_1d":
            prije = fx_on(zadnji, val, strogo_prije=True)
        elif key == "perf_ytd":
            prije = fx_on(f"{now.year - 1}-12-31", val)
        else:
            prije = fx_on((now - timedelta(days=PERIOD_DANA[key])).strftime("%Y-%m-%d"), val)
        sad = fx_on(zadnji, val)
        if prije and sad:
            out[key] = ((1 + p / 100) * prije / sad - 1) * 100
    r["perf_eur"] = out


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


def europa_trguje(now):
    """Jutarnje pokretanje (podaci idu pod datum prethodnog trgovinskog dana), a Zagrebačka burza i Xetra danas
    već trguju (od 8:30 po našem vremenu, s predotvaranjem). Tada bi se njihove današnje cijene upisale kao
    jučerašnje zatvaranje, a pravo zatvaranje bi se izgubilo."""
    lok = now.astimezone(ZoneInfo("Europe/Zagreb"))
    return (trading_date(now).date() < now.date() and now.weekday() < 5
            and lok.hour * 60 + lok.minute >= 8 * 60 + 30)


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


def momentum_inputs(r):
    """Prinos zadnjih 12 i 6 mjeseci bez zadnjeg mjeseca (kratkoročni skokovi i padovi se često
    djelomično vrate). Računa se samo uz barem ~200 dana trgovanja (postoji prosjek 200 dana), jer za
    novije dionice TradingView za sva razdoblja daje prinos od uvrštenja na burzu."""
    r["mom_12_1"] = r["mom_6_1"] = None
    m1, m6, m12 = r.get("perf_1m"), r.get("perf_6m"), r.get("perf_1g")
    if r.get("sma200") is None or m1 is None or m1 <= -100:
        return
    if m6 is not None:
        r["mom_6_1"] = ((1 + m6 / 100) / (1 + m1 / 100) - 1) * 100
    if m12 is not None and m12 != m6:
        r["mom_12_1"] = ((1 + m12 / 100) / (1 + m1 / 100) - 1) * 100


def prepare_fundamentals(r, tec):
    """Fundamenti (tržišna kap., EPS) na TradingViewu mogu biti u valuti izvještaja (npr. USD),
    pa ih preračunavamo u valutu trgovanja."""
    val = r.get("valuta")
    fval = r.get("valuta_fundamenta") or val
    r["valuta_fundamenta_izvorna"] = fval
    if fval and val and fval != val and fval in tec and val in tec:
        for key in ("trzisna_kap", "eps", "eps_razrijedjeni"):
            if r.get(key) is not None:
                r[key] = r[key] / tec[fval] * tec[val]
        r["valuta_fundamenta"] = val


def fetch_universe(tec):
    """Referentna skupina: sve dionice svijeta s tržišnom kapitalizacijom iznad 1 mlrd. USD."""
    body = {"filter": [{"left": "market_cap_basic", "operation": "greater", "right": 1e9},
                       {"left": "type", "operation": "equal", "right": "stock"},
                       {"left": "is_primary", "operation": "equal", "right": True}],
            "columns": UNIVERSE_FIELDS + ["exchange"], "range": [0, 25000]}
    rows = None
    for pokusaj in range(2):
        try:
            r = requests.post(TV_URL, json=body, headers=HEADERS, timeout=180)
            r.raise_for_status()
            rows = r.json().get("data", [])
            break
        except Exception as e:
            print(f"Referentna skupina nije dostupna ({e})", file=sys.stderr)
            body["columns"] = UNIVERSE_FIELDS  # drugi pokušaj bez oznake burze
    if rows is None:
        print("Uspoređujem samo praćene dionice", file=sys.stderr)
        return []
    out = []
    for row in rows:
        rec = {TV_FIELDS.get(f, f): clean(v) for f, v in zip(body["columns"], row["d"])}
        if rec.get("cijena") is None:
            continue
        prepare_fundamentals(rec, tec)
        value_inputs(rec, tec)
        rec["trend"] = trend_score(rec)
        momentum_inputs(rec)
        out.append(rec)
    print(f"Referentna skupina: {len(out)} dionica")
    return out


def build_ref(universe, records, zse=None):
    """Indeksi za brzo traženje usporedivih tvrtki. Bez referentne skupine koriste se praćene dionice."""
    base = universe if len(universe) >= 100 else records
    ind, sek = {}, {}
    for x in base:
        ind.setdefault(x.get("industrija"), []).append(x)
        sek.setdefault(x.get("sektor"), []).append(x)
    trz = {}
    if base is universe:
        for key, (_, burze) in TRZISTA.items():
            if burze:
                trz[key] = [x for x in universe if x.get("exchange") in burze]
    if zse:
        aktivne = [x for x in zse if (x.get("promet_eur") or 0) >= ZSE_MIN_PROMET]
        if len(aktivne) < MIN_PEERS:
            aktivne = sorted(zse, key=lambda x: -(x.get("promet_eur") or 0))[:20]
        trz["ZSE"] = aktivne
    print("Momentum, usporedne skupine: " + ", ".join(f"{k} {len(v)}" for k, v in trz.items()))
    return {"svijet": base, "industrija": ind, "sektor": sek, "trziste": trz, "_c": {},
            "min": MIN_PEERS if base is universe else 1, "globalno": base is universe}


def market_group(ref, r):
    """Usporedna skupina za momentum: tržište na kojem dionica kotira, inače cijeli svijet."""
    key = BURZA_TRZISTE.get(r.get("burza"))
    rows = ref.get("trziste", {}).get(key) or []
    if key and len([x for x in rows if x.get("mom_6_1") is not None]) >= MIN_PEERS:
        return key, TRZISTA[key][0], rows
    return "svijet", "dionice svijeta (iznad 1 mlrd. USD)", ref["svijet"]


def peer_group(ref, r):
    for name in ("industrija", "sektor"):
        g = r.get(name)
        rows = ref[name].get(g, []) if g else []
        if len(rows) >= ref["min"]:
            return name, g, rows
    return "svijet", None, ref["svijet"]


def ref_values(ref, r, key, scope):
    """Sortirane vrijednosti pokazatelja u referentnoj skupini (svijet ili ista industrija)."""
    name, g, rows = ("svijet", None, ref["svijet"]) if scope == "svijet" else peer_group(ref, r)
    ck = (name, g, key)
    if ck not in ref["_c"]:
        ref["_c"][ck] = sorted(x[key] for x in rows if x.get(key) is not None)
    vals = ref["_c"][ck]
    if name != "svijet" and len(vals) < min(5, ref["min"]):
        return ref_values(ref, r, key, "svijet")
    return vals


def pct_in(vals, v, smjer):
    """Postotak usporedivih tvrtki koje su lošije od ove (0-100)."""
    if v is None or not vals:
        return None
    lo, hi = bisect_left(vals, v), bisect_right(vals, v)
    p = (lo + (hi - lo) / 2) / len(vals) * 100
    return p if smjer > 0 else 100 - p


def _ref(ref, records):
    return ref if ref is not None else build_ref([], records)


def rank(records, ref=None):
    ref = _ref(ref, records)
    weights = CONFIG["rangiranje"]["tezine"]
    for r in records:
        r["trend"] = trend_score(r)
        momentum_inputs(r)
    for r in records:
        key, naziv, rows = market_group(ref, r)
        valjane = [x for x in rows if x.get("mom_6_1") is not None]
        r["momentum_usporedba"] = {"trziste": naziv, "broj": len(valjane)}
        r["momentum_napomena"] = None
        if r.get("mom_6_1") is None:
            r["ocjena"] = None
            r["momentum_napomena"] = "premalo povijesti"
            continue
        num = den = 0.0
        for k, w in weights.items():
            ck = ("trziste", key, k)
            if ck not in ref["_c"]:
                ref["_c"][ck] = sorted(x[k] for x in valjane if x.get(k) is not None)
            p = pct_in(ref["_c"][ck], r.get(k), 1)
            if p is not None:
                num += w * p
                den += w
        r["ocjena"] = round(num / den, 1) if den else None
    records.sort(key=lambda r: (r["ocjena"] is None, -(r["ocjena"] or 0)))
    for i, r in enumerate(records, 1):
        r["rang"] = i if r["ocjena"] is not None else None
    return records


MEDIJANI = ["pe_eff", "fwd_pe_eff", "pb_eff", "ps", "ev_ebitda_eff", "p_fcf_eff", "rast_prihoda", "rast_eps",
            "neto_marza", "bruto_marza", "roe", "roic_eff", "roa", "fcf_marza", "dug_kapital"]


def industry_context(records, ref=None):
    """Za svaku dionicu zapamti s kojom se skupinom uspoređuje i medijane te skupine."""
    ref = _ref(ref, records)
    for r in records:
        name, g, rows = peer_group(ref, r)
        med = {}
        for key in MEDIJANI:
            vals = [v for v in ref_values(ref, r, key, "industrija") if v != LOSE]
            med[key.replace("_eff", "")] = round(statistics.median(vals), 2) if vals else None
        r["usporedba"] = {"razina": name if ref["globalno"] else "praćene dionice", "skupina": g,
                          "broj_tvrtki": len(rows), "medijani": med}


def rank_value(records, ref=None):
    ref = _ref(ref, records)
    for r in records:
        skupine, num, den, detalji = {}, 0.0, 0.0, {}
        for grupa, (w, metrike) in VRIJEDNOST.items():
            ps = []
            for key, smjer in metrike:
                p = pct_in(ref_values(ref, r, key, VRIJEDNOST_USPOREDBA[grupa]), r.get(key), smjer)
                if p is not None:
                    ps.append(p)
                    detalji[key] = round(p)
            if ps:
                skupine[grupa] = round(sum(ps) / len(ps), 1)
                num += w * skupine[grupa]
                den += w
        r["vrijednost_skupine"] = skupine
        r["percentili"] = detalji
        # ocjena se daje samo ako postoje barem 3 od 5 skupina i vrednovanje
        r["ocjena_vrijednosti"] = round(num / den, 1) if len(skupine) >= 3 and "vrednovanje" in skupine else None
    order = sorted([r for r in records if r["ocjena_vrijednosti"] is not None], key=lambda r: -r["ocjena_vrijednosti"])
    for i, r in enumerate(order, 1):
        r["rang_vrijednosti"] = i


def rank_quality(records, ref=None):
    ref = _ref(ref, records)
    for r in records:
        num = den = 0.0
        n = 0
        for k, d, w in KVALITETA:
            p = pct_in(ref_values(ref, r, k, "industrija"), r.get(k), d)
            if p is not None:
                num += w * p
                den += w
                n += 1
                r.setdefault("percentili", {})[k] = round(p)
        r["ocjena_kvalitete"] = round(num / den, 1) if n >= 4 else None
    order = sorted([r for r in records if r["ocjena_kvalitete"] is not None], key=lambda r: -r["ocjena_kvalitete"])
    for i, r in enumerate(order, 1):
        r["rang_kvalitete"] = i


def fair_value(r):
    """Procjena fer vrijednosti: medijan Grahamova broja, P/E industrije × EPS i ciljne cijene analitičara."""
    c, pb = r.get("cijena"), r.get("pb")
    eps = r.get("eps_razrijedjeni") if r.get("eps_razrijedjeni") is not None else r.get("eps")
    med_pe = (r.get("usporedba") or {}).get("medijani", {}).get("pe")
    procjene = {}
    if c and eps and eps > 0 and pb and pb > 0:
        procjene["graham"] = math.sqrt(22.5 * eps * c / pb)
    if eps and eps > 0 and med_pe:
        procjene["pe_industrije"] = med_pe * eps
    if (r.get("broj_analiticara") or 0) >= 3 and r.get("potencijal") is not None and c:
        procjene["analiticari"] = c * (1 + r["potencijal"] / 100)
    k = r.get("eur_tecaj")
    r["fer_procjene"] = {n: {"iznos": v, "eur": v * k if k else None} for n, v in procjene.items()}
    if len(procjene) >= 2 and c:
        fv = statistics.median(procjene.values())
        r["fer_vrijednost"] = fv
        r["fer_vrijednost_eur"] = fv * k if k else None
        r["do_fer_vrijednosti"] = (fv / c - 1) * 100
    else:
        r["fer_vrijednost"] = r["fer_vrijednost_eur"] = r["do_fer_vrijednosti"] = None


def fetch_indices(aktivne_podjele=None, datum=None):
    """Prinosi usporednih indeksa; za Zagrebačku burzu tržišni prosjek svih dionica (približno CROBEX).
    Vraća i popis dionica Zagrebačke burze (za usporedbu momentuma)."""
    out, zse_dionice = {}, []
    polja = [k for k, _ in PERF_POLJA]
    try:
        for row in tv_scan(list(INDEKSI), polja + ["close"]):
            out[row["s"]] = {"naziv": INDEKSI[row["s"]], **{n: clean(v) for (_, n), v in zip(PERF_POLJA, row["d"])},
                             "razina": clean(row["d"][-1])}
    except Exception as e:
        print(f"Indeksi nisu dostupni: {e}", file=sys.stderr)
    try:
        stupci = ["market_cap_basic", "float_shares_percent_current"] + polja + ["close", "SMA50", "SMA200",
                                                                                 "average_volume_30d_calc"]
        body = {"filter": [{"left": "exchange", "operation": "equal", "right": "ZSE"},
                           {"left": "type", "operation": "equal", "right": "stock"}],
                "columns": stupci, "range": [0, 500]}
        r = requests.post(TV_URL, json=body, headers=HEADERS, timeout=60)
        r.raise_for_status()
        data = r.json().get("data", [])
        rows = [x["d"][:len(polja) + 3] for x in data]
        for x, row in zip(data, rows):
            d = {c: clean(v) for c, v in zip(stupci, x["d"])}
            rec = {n: d.get(k) for k, n in PERF_POLJA}
            rec.update({"oznaka_tv": x["s"], "cijena": d.get("close"), "sma50": d.get("SMA50"),
                        "sma200": d.get("SMA200")})
            if (aktivne_podjele or {}).get(x["s"]):
                ispr = podjele.ispravi(rec, aktivne_podjele[x["s"]], datum)
                if ispr:
                    print(f"Podjela {x['s']} (prosjek ZSE): preračunato {', '.join(ispr)}", file=sys.stderr)
                    for i, (_, n) in enumerate(PERF_POLJA):  # prinosi ulaze u prosjek tržišta
                        row[2 + i] = rec.get(n)
            rec["promet_eur"] = (d.get("average_volume_30d_calc") or 0) * (d.get("close") or 0)
            rec["trend"] = trend_score(rec)
            momentum_inputs(rec)
            zse_dionice.append(rec)
        # ponder: slobodno dostupna tržišna kapitalizacija, najviše 10 % po dionici (kao kod CROBEX-a)
        w = [(clean(d[0]) or 0) * (clean(d[1]) or 100) / 100 for d in rows]
        for _ in range(5):
            tot = sum(w) or 1
            w = [min(x, 0.10 * tot) for x in w]
        zse = {"naziv": "Zagrebačka burza (prosjek tržišta, približno CROBEX)", "broj": len(rows)}
        for i, (_, n) in enumerate(PERF_POLJA):
            par = [(wi, clean(d[2 + i])) for wi, d in zip(w, rows) if clean(d[2 + i]) is not None and wi > 0]
            zse[n] = sum(a * b for a, b in par) / sum(a for a, _ in par) if par else None
        # sastav (cijena i ponder svake dionice) za kasniji izračun prinosa tržišta između dva datuma
        tot = sum(w) or 1
        zse["_sastav"] = {x["s"]: [clean(d[-1]), round(wi / tot, 6)] for x, d, wi in zip(data, rows, w)
                          if clean(d[-1]) and wi > 0}
        if len(rows) >= 10:
            out["ZSE"] = zse
        print(f"ZSE prosjek iz {len(rows)} dionica")
    except Exception as e:
        print(f"Prosjek Zagrebačke burze nije dostupan: {e}", file=sys.stderr)
    return out, zse_dionice


def yahoo_extras(symbol):
    """Za strane dionice: revizije prognoza analitičara, trgovanje članova uprave i razvodnjavanje."""
    import yfinance as yf

    t, out = yf.Ticker(symbol), {}
    try:
        er = t.eps_revisions
        if er is not None and not er.empty and "0y" in er.index:
            row = {str(k).lower(): v for k, v in er.loc["0y"].items()}
            up, down = row.get("uplast30days"), row.get("downlast30days")
            out["revizije_gore"] = int(up) if up == up and up is not None else None
            out["revizije_dolje"] = int(down) if down == down and down is not None else None
    except Exception as e:
        print(f"  revizije {symbol}: {e}", file=sys.stderr)
    try:
        ip = t.insider_purchases
        if ip is not None and not ip.empty:
            lab = ip.columns[0]
            d = {str(x[lab]).strip(): x for _, x in ip.iterrows()}

            def g(name, col):
                x = d.get(name)
                v = x[col] if x is not None and col in x else None
                return None if v is None or v != v else int(v)
            out["insider_kupnje"], out["insider_prodaje"] = g("Purchases", "Trans"), g("Sales", "Trans")
    except Exception as e:
        print(f"  insideri {symbol}: {e}", file=sys.stderr)
    try:
        bs = t.balance_sheet
        if bs is not None and "Ordinary Shares Number" in bs.index:
            sh = bs.loc["Ordinary Shares Number"].dropna()
            if len(sh) >= 2 and float(sh.iloc[1]):
                out["razvodnjavanje"] = (float(sh.iloc[0]) / float(sh.iloc[1]) - 1) * 100
    except Exception as e:
        print(f"  dionice {symbol}: {e}", file=sys.stderr)
    try:
        out.update(yahoo_kvaliteta_zarade(t))
    except Exception as e:
        print(f"  kvaliteta zarade {symbol}: {e}", file=sys.stderr)
    return out


def _redak(df, nazivi):
    """Prvi postojeći redak izvještaja (yfinance mijenja nazive redaka)."""
    if df is None or df.empty:
        return None
    for n in nazivi:
        if n in df.index:
            return df.loc[n]
    return None


def yahoo_kvaliteta_zarade(t):
    """Pretvara li se dobit u novac: novac iz poslovanja i slobodni novac prema neto dobiti (zadnja
    4 tromjesečja) te koliko dana kupci u prosjeku plaćaju (DSO = potraživanja / prihod tromjesečja × 91)."""
    out = {}
    cf = t.quarterly_cashflow
    ocf = _redak(cf, ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"])
    ni = _redak(cf, ["Net Income From Continuing Operations", "Net Income"])
    fcf = _redak(cf, ["Free Cash Flow"])
    if ocf is not None and ni is not None:
        par = [(o, n) for o, n in zip(ocf.iloc[:4], ni.iloc[:4]) if o == o and n == n]
        if len(par) == 4:
            dobit = sum(n for _, n in par)
            out["novac_dobit"] = sum(o for o, _ in par) / dobit if dobit > 0 else None
            if fcf is not None:
                f4 = [x for x in fcf.iloc[:4] if x == x]
                out["slobodni_novac_dobit"] = sum(f4) / dobit if dobit > 0 and len(f4) == 4 else None
    bs, inc = t.quarterly_balance_sheet, t.quarterly_income_stmt
    pot = _redak(bs, ["Accounts Receivable", "Receivables", "Gross Accounts Receivable"])
    pri = _redak(inc, ["Total Revenue", "Operating Revenue"])
    if pot is not None and pri is not None:
        dani = []
        for d, a in pot.items():
            r = pri.get(d)
            if a == a and r is not None and r == r and r > 0:
                dani.append((str(d)[:10], round(float(a) / float(r) * 91.25, 1)))
        dani.sort()
        if dani:
            out["naplata_dani"] = [list(x) for x in dani[-6:]]
            zadnji = datetime.fromisoformat(dani[-1][0])
            # usporedba s istim tromjesečjem prošle godine (sezonalnost), inače s najstarijim dostupnim
            prije = [x for x in dani if 300 <= (zadnji - datetime.fromisoformat(x[0])).days <= 430]
            prije = prije[-1] if prije else (dani[0] if (zadnji - datetime.fromisoformat(dani[0][0])).days >= 170 else None)
            if prije and prije[1] > 0:
                out["naplata_usporedba"] = list(prije)
                out["naplata_promjena"] = (dani[-1][1] / prije[1] - 1) * 100
    return out


def kvaliteta_zarade(r):
    """Isto iz podataka TradingViewa (za sve dionice; strane dionice kasnije dobiju točnije s Yahooa)."""
    if r.get("banka"):  # novčani tok banke (depoziti, krediti) ne govori o kvaliteti dobiti
        r["novac_dobit"] = r["slobodni_novac_dobit"] = None
        return
    nm, pr, ocf = r.get("neto_marza"), r.get("prihodi"), r.get("novac_poslovanje")
    dobit = nm / 100 * pr if nm is not None and pr else None
    r["novac_dobit"] = ocf / dobit if ocf is not None and dobit and dobit > 0 else None
    fm = r.get("fcf_marza")
    r["slobodni_novac_dobit"] = fm / nm if fm is not None and nm and nm > 0 else None


def max_drawdown(rows):
    """Najveći pad od prethodnog vrha (u %), iz dnevnih cijena."""
    vrh, pad = None, 0.0
    for _, c, *_ in rows:
        if c is None:
            continue
        vrh = c if vrh is None or c > vrh else vrh
        pad = min(pad, (c / vrh - 1) * 100)
    return pad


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
    pf = r.get("p_fcf")
    r["p_fcf_eff"] = pf if pf is not None and pf > 0 else (LOSE if pf is not None else None)
    r["fcf_prinos"] = 100 / pf if pf else None
    r["prinos_zarade"] = 100 / ev if ev and ev > 0 else (-1.0 if ev is not None else None)
    r["banka"] = "bank" in (r.get("industrija") or "").lower()
    # preporuka analitičara: 1 = jaka kupnja ... 5 = jaka prodaja; manje od 3 analitičara = premalo pouzdano
    n = r.get("broj_analiticara") or 0
    r["preporuka_eff"] = r.get("preporuka_analiticara") if n >= 3 else None
    if n < 3:
        r["potencijal_eff_napomena"] = "premalo analitičara" if n else None


def _uvjet(opis, vrijednost, ok, info=False):
    """info=True: redak samo objašnjava (npr. sastavnice ranga) i ne odlučuje prolazi li dionica."""
    u = {"opis": opis, "vrijednost": vrijednost, "ok": ok}
    if info:
        u["info"] = True
    return u


def _f(v, d=1, suf=""):
    return "–" if v is None else f"{v:,.{d}f}{suf}".replace(",", " ").replace(".", ",")


def investor_filters(records, ref=None):
    """Pojednostavljeni kriteriji poznatih investitora. ok: True/False, None = nema podataka.

    Tri filtra, po jedan za kriterij s najboljom povijesnom potvrdom:
    Buffett (kvaliteta), Greenblatt (kvaliteta i cijena), O'Neil (trend i rast dobiti)."""
    ref = _ref(ref, records)

    # Greenblatt, kao u originalu: zbroj rangova po povratu na kapital i po prinosu zarade,
    # prolazi gornja trećina svjetskih tvrtki (bez financijskih) po tom zbroju.
    gb = [x for x in ref["svijet"] if x.get("sektor") != "Finance"
          and x.get("roic_eff") is not None and x.get("prinos_zarade") is not None]
    gb_roc = sorted(x["roic_eff"] for x in gb)
    gb_ey = sorted(x["prinos_zarade"] for x in gb)

    def gb_zbroj(roc, ey):
        return pct_in(gb_roc, roc, 1) + pct_in(gb_ey, ey, 1)
    gb_zbr = sorted(gb_zbroj(x["roic_eff"], x["prinos_zarade"]) for x in gb) if gb else []

    def bolji(p):
        return None if p is None else f"bolji od {p:.0f} % tvrtki"

    for r in records:
        de, c, f = r.get("dug_kapital"), r.get("cijena"), {}

        def ok(cond, *vals):
            return None if any(v is None for v in vals) else bool(cond)

        banka = r.get("banka")
        f["buffett"] = [
            _uvjet("ROE iznad 15 %", _f(r.get("roe"), 1, " %"), ok((r.get("roe") or 0) > 15, r.get("roe"))),
            _uvjet("Neto marža iznad 10 %", _f(r.get("neto_marza"), 1, " %"), ok((r.get("neto_marza") or 0) > 10, r.get("neto_marza"))),
            _uvjet("ROA iznad 1 % (mjerilo za banke umjesto duga)", _f(r.get("roa"), 2, " %"), ok((r.get("roa") or 0) > 1, r.get("roa")))
            if banka else _uvjet("Dug / kapital ispod 0,5", _f(de, 2), ok(de is not None and de < 0.5, de)),
        ]
        if not banka:
            f["buffett"].append(_uvjet("Pozitivan slobodni novčani tok", _f(r.get("fcf_marza"), 1, " %"), ok((r.get("fcf_marza") or 0) > 0, r.get("fcf_marza"))))

        roc, ey = r.get("roic_eff"), r.get("prinos_zarade")
        p_roc = pct_in(gb_roc, roc, 1) if gb else None
        p_ey = pct_in(gb_ey, ey, 1) if gb else None
        p_zbr = pct_in(gb_zbr, gb_zbroj(roc, ey), 1) if gb and roc is not None and ey is not None else None
        f["greenblatt"] = [
            _uvjet("Povrat na kapital (ROIC)",
                   "–" if roc is None else f"{_f(roc, 1, ' %')} · bolji od {p_roc:.0f} %", None, info=True),
            _uvjet("Prinos zarade",
                   "–" if ey is None else f"{_f(ey, 1, ' %')} · bolji od {p_ey:.0f} %", None, info=True),
            _uvjet("Zbroj obaju rangova u gornjoj trećini svjetskih tvrtki",
                   "–" if p_zbr is None else bolji(p_zbr), ok(p_zbr is not None and p_zbr >= 200 / 3, p_zbr)),
        ]

        mx = r.get("max_52t")
        od_vrha = (c / mx - 1) * 100 if c and mx else None
        r["od_vrha_52t"] = od_vrha
        f["oneil"] = [
            _uvjet("Cijena iznad prosjeka 200 dana", f"{_f(c, 2)} / {_f(r.get('sma200'), 2)}", ok(c and r.get("sma200") and c > r["sma200"], c, r.get("sma200"))),
            _uvjet("Rast dobiti iznad 25 %", _f(r.get("rast_eps"), 1, " %"), ok((r.get("rast_eps") or 0) > 25, r.get("rast_eps"))),
            _uvjet("Najviše 15 % ispod godišnjeg vrha", _f(od_vrha, 1, " %"), ok(od_vrha is not None and od_vrha >= -15, od_vrha)),
        ]
        out = {}
        for k, uvjeti in f.items():
            vals = [u["ok"] for u in uvjeti if not u.get("info")]
            out[k] = {"uvjeti": uvjeti,
                      "prolazi": False if False in vals else (None if None in vals else True)}
        if r.get("sektor") == "Finance":
            out["greenblatt"] = {"uvjeti": f["greenblatt"], "prolazi": None,
                                 "napomena": "ne primjenjuje se na banke i financijske tvrtke"}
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
    con.execute(
        """CREATE TABLE IF NOT EXISTS indeksi (
            datum TEXT NOT NULL, oznaka TEXT NOT NULL, razina REAL, sastav TEXT,
            PRIMARY KEY (datum, oznaka)
        )"""
    )


def main():
    stocks = CONFIG["dionice"]
    now = datetime.now(timezone.utc)
    if europa_trguje(now):
        print("Europske burze danas već trguju, a podaci bi se upisali pod jučerašnji datum. Cijene se ne mijenjaju; "
              "pokreni nakon 12:00 UTC ili pričekaj večernje ažuriranje.", file=sys.stderr)
        return
    try:
        tv = fetch_tradingview(stocks)
    except Exception as e:
        print(f"TradingView nedostupan: {e}", file=sys.stderr)
        tv = {}
    if tv:
        # dionice koje TradingView odjednom ne vraća: potraži jesu li promijenile oznaku
        for s in stocks:
            if (tv.get(s["tv"]) or {}).get("cijena") is None and not s.get("yahoo"):
                print(f"TradingView ne vraća {s['tv']}; tražim novu oznaku", file=sys.stderr)
                novi = trazi_simbol(s)
                if novi:
                    try:
                        zamjena = fetch_tradingview([dict(s, tv=novi)])
                        if (zamjena.get(novi) or {}).get("cijena") is not None:
                            tv[s["tv"]] = zamjena[novi]
                            print(f"  koristim {novi} umjesto {s['tv']} (ažuriraj config.json)", file=sys.stderr)
                    except Exception as e:
                        print(f"  {novi}: {e}", file=sys.stderr)
        for sym, extra in fetch_tv_extra(stocks).items():
            if sym in tv:
                tv[sym].update(extra)

    # podjele dionica: TradingView zna danima davati podatke na osnovi prije podjele
    datum = trading_date(now).strftime("%Y-%m-%d")
    aktivne_podjele = {}
    if DB_PATH.exists():
        with sqlite3.connect(DB_PATH) as con0:
            aktivne_podjele = podjele.aktivne(con0, CONFIG, datum)
    for sym, info in aktivne_podjele.items():
        polja = podjele.ispravi(tv.get(sym), info, datum)
        if polja:
            print(f"Podjela {sym}: TradingView još daje podatke prije podjele; preračunato: {', '.join(polja)}",
                  file=sys.stderr)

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

    # Preračun u eure po dnevnom referentnom tečaju ECB-a
    tecaji = fx_rates()
    tec = dict(tecaji, EUR=1.0)
    for r in records:
        val = r.get("valuta")
        k = 1.0 if val == "EUR" else (1 / tecaji[val] if val in tecaji else None)
        r["eur_tecaj"] = k
        r["cijena_eur"] = r["cijena"] * k if k and r.get("cijena") is not None else None
        prepare_fundamentals(r, tec)
        r["trzisna_kap_eur"] = r["trzisna_kap"] * k if k and r.get("trzisna_kap") is not None else None
        r["promet_eur"] = r["prosj_volumen_30d"] * r["cijena_eur"] if r.get("prosj_volumen_30d") and r.get("cijena_eur") else None
        if r.get("piotroski") is None:
            r["piotroski"] = r.get("piotroski_god")
        for key in ("sljedeci_rezultati", "zadnji_rezultati", "div_sljedeca_datum"):
            r[key] = tv_date(r.get(key))
        for key in ("sljedeci_rezultati", "div_sljedeca_datum"):
            if r.get(key) and r[key] < now.strftime("%Y-%m-%d"):
                r[key] = None
        if not r.get("div_sljedeca_datum") or (r.get("valuta_fundamenta") and r.get("valuta_fundamenta") != r.get("valuta")):
            r["div_sljedeca_iznos"] = None  # iznos je u valuti izvještaja; bez preračuna ga ne prikazujemo
        value_inputs(r, tec)
        kvaliteta_zarade(r)
        if r.get("banka"):
            r["altman_z"] = None  # Altmanov Z-score nije primjenjiv na banke
        eur_returns(r, now)

    universe = fetch_universe(tec)
    indeksi, zse_dionice = fetch_indices(aktivne_podjele, datum)
    ref = build_ref(universe, records, zse_dionice)
    records = rank(records, ref)
    industry_context(records, ref)
    rank_value(records, ref)
    rank_quality(records, ref)
    investor_filters(records, ref)
    for r in records:
        fair_value(r)

    # Usporedba s indeksom tržišta na kojem dionica kotira
    for r in records:
        key = BURZA_INDEKS.get(r.get("burza"))
        idx = indeksi.get(key)
        r["indeks"] = idx["naziv"] if idx else None
        r["vs_indeks"] = {n: r[n] - idx[n] for _, n in PERF_POLJA
                          if idx and r.get(n) is not None and idx.get(n) is not None}

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    init_db(con)
    for r in records:
        if r.get("cijena") is None:
            continue
        con.execute(
            "INSERT OR REPLACE INTO cijene VALUES (?,?,?,?,?,?,?)",
            (datum, r["oznaka"], json.dumps(r, ensure_ascii=False), r.get("cijena"),
             r.get("promjena_1d"), r.get("ocjena"), r.get("rang")),
        )
    # dnevne razine indeksa (za provjeru prognoza u odnosu na tržište)
    for key, idx in indeksi.items():
        sastav = idx.pop("_sastav", None)
        if idx.get("razina") is not None or sastav:
            con.execute("INSERT OR REPLACE INTO indeksi VALUES (?,?,?,?)",
                        (datum, key, idx.get("razina"), json.dumps(sastav) if sastav else None))
    con.commit()

    # podjele dionica (split): prije čitanja povijesti, da ni graf ni volatilnost ne vide lažni pad
    podjele.primijeni(con, CONFIG, datum)
    stanje_podjela = podjele.stanje(con, CONFIG, datum)
    for r in records:
        r["podjela"] = stanje_podjela.get(r["oznaka"])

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
        extra = {}
        if s.get("yahoo"):
            try:
                extra = yahoo_extras(s["yahoo"])
            except Exception as e:
                print(f"Dodatni podaci s Yahooa nisu dostupni za {s['yahoo']}: {e}", file=sys.stderr)
        for r in records:
            if r["oznaka"] == s["oznaka"]:
                dividend_info(r, div, tecaji)
                if r.get("banka"):
                    for k in ("novac_dobit", "slobodni_novac_dobit"):
                        extra.pop(k, None)
                r.update(extra)
                r["max_pad_1g"] = max_drawdown(rows[-260:]) if len(rows) >= 120 else None
        (HIST_DIR / f"{s['oznaka']}.json").write_text(
            json.dumps({"izvor": izvor, "podaci": rows}, ensure_ascii=False), encoding="utf-8")
        povijest[s["oznaka"]] = [[d, c] for d, c, _ in rows[-90:]]

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(
        json.dumps(
            {"azurirano": now.isoformat(timespec="minutes"), "dionice": records, "povijest": povijest,
             "tecaji_ecb": tecaji,
             "referenca": {"broj_tvrtki": len(universe), "indeksi": indeksi}},
            ensure_ascii=False, indent=1,
        ),
        encoding="utf-8",
    )
    ok = sum(1 for r in records if r.get("cijena") is not None)
    print(f"Spremljeno {ok}/{len(records)} dionica u {OUT_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
