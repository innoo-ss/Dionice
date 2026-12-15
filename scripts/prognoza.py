"""Prognoza cijena za 1, 3 i 6 mjeseci te 1 godinu (slabiji ishod, realna, bolji ishod), u eurima.

Model je namjerno jednostavan i proziran (inačica 2, od 9.12.2026.):
  * očekivani (prosječni) prinos = dugoročni prinos dionica, isti za sve + korekcije iz pokazatelja s
    najboljom povijesnom potvrdom (momentum, revizije prognoza analitičara, iznenađenje u rezultatima,
    vrijednost, kvaliteta, otkup ili izdavanje dionica), uz malu težinu ciljne cijene analitičara te
    vijesti, stanje tržišta i RSI − dividenda (cijena padne za iznos dividende);
  * beta ne povećava očekivani prinos: rizičnije dionice povijesno nisu donosile veći prinos;
  * realna prognoza je medijan (srednji ishod), a ne prosjek: kod dionice koja jako oscilira medijan je
    niži od prosjeka za otprilike σ²/2 godišnje (nekoliko velikih dobitaka podiže prosjek, a većina
    ishoda je ispod njega);
  * raspon = volatilnost iz povijesti cijena (log-normalna razdioba): slabiji i bolji ishod su 25. i
    75. percentil (1 od 4 ishoda je lošiji, odnosno bolji), pa bi stvarna cijena u otprilike polovici
    slučajeva trebala završiti između njih;
  * sve je u eurima: za dionice u stranoj valuti raspon uključuje i kolebanje tečaja (uz povijesnu
    povezanost tečaja i cijene dionice); očekivana promjena tečaja je nula.

Prognoze se spremaju svaki dan u data/dionice.db (tablica prognoze). Prva prognoza u svakom
kalendarskom tjednu je "službena" i koristi se za provjeru kad dospije:
  * je li stvarna cijena u rasponu, greška realne prognoze, pogođen smjer;
  * interval score: širina raspona + kazna za promašaj (niže je bolje, ne može se "varati" ni
    preširokim ni preuskim rasponom);
  * usporedba s indeksom: je li model bolje od pretpostavke "dionica prati indeks" pogodio koliko će
    dionica biti bolja ili lošija od svog tržišta (kretanje cijelog tržišta se tako poništi).
"""
import json
import math
import sqlite3
import statistics
import sys
from bisect import bisect_right
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_prices import BURZA_INDEKS, DB_PATH, HIST_DIR, ROOT, fx_history, trading_date  # noqa: E402

LATEST = ROOT / "docs" / "data" / "latest.json"
NEWS = ROOT / "docs" / "data" / "news.json"
OUT = ROOT / "docs" / "data" / "prognoze.json"

HORIZONTI = {"1m": (30, 1 / 12, "1 mjesec"), "3m": (91, 0.25, "3 mjeseca"),
             "6m": (182, 0.5, "6 mjeseci"), "1g": (365, 1.0, "1 godina")}
# koliko se oslanjamo na nedavnu volatilnost (ostatak je povijesna)
TEZINA_NEDAVNE = {"1m": 0.6, "3m": 0.4, "6m": 0.3, "1g": 0.2}
KVANTIL = 25  # slabiji ishod = 25. percentil, bolji ishod = 75. percentil
Z = statistics.NormalDist().inv_cdf(1 - KVANTIL / 100)  # ≈ 0,674
NERIZICNA = 3.0  # % godišnje (približno kamate na državne obveznice)
PREMIJA = 5.0  # % godišnje: dugoročna premija dionica iznad nerizične kamate
# približni dividendni prinos indeksa: S&P 500, MSCI World i naš prosjek ZSE su cjenovni indeksi
# (bez dividendi), a DAX uključuje reinvestirane dividende
INDEKS_DIVIDENDA = {"SP:SPX": 1.3, "AMEX:URTH": 1.8, "ZSE": 3.0, "XETR:DAX": 0.0}
FX_ZADANO = 8.0  # % godišnje, ako povijesni tečajevi nisu dostupni
INDEKS_VOL = 16.0  # % godišnje, približna volatilnost širokog indeksa (za medijan indeksa)
MODEL = 2  # inačica modela, sprema se uz svaku prognozu
# Službene prognoze starijih inačica se ne provjeravaju (odluka od 9.12.2026.: vrijedi samo novi model).
MODEL_PROVJERA_OD = 2


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def load_history(oznaka):
    p = HIST_DIR / f"{oznaka}.json"
    if not p.exists():
        return []
    return [(r[0], r[1]) for r in json.loads(p.read_text(encoding="utf-8")).get("podaci", []) if r[1]]


def realized_vol(oznaka):
    """Godišnja volatilnost iz dnevnih cijena (ako ima barem 60 dana povijesti)."""
    rows = [c for _, c in load_history(oznaka)][-253:]
    if len(rows) < 60:
        return None
    lr = [math.log(rows[i] / rows[i - 1]) for i in range(1, len(rows)) if rows[i - 1] > 0]
    return statistics.stdev(lr) * math.sqrt(252) * 100


_FX = {}


def fx_series(cur):
    """[(datum, jedinica valute za 1 EUR)] iz povijesti ECB-a, zadnjih ~400 dana."""
    if cur not in _FX:
        hist = fx_history()
        _FX[cur] = [(d, hist[d][cur]) for d in sorted(hist)[-400:] if cur in hist[d]]
    return _FX[cur]


def fx_risk(oznaka, cur):
    """(volatilnost tečaja u % godišnje, korelacija tečaja s cijenom dionice) za dionice u stranoj valuti."""
    if cur in (None, "EUR"):
        return 0.0, 0.0
    ser = fx_series(cur)
    if len(ser) < 60:
        return FX_ZADANO, 0.0
    last = ser[-253:]
    # vrijednost jedne jedinice strane valute u eurima = 1 / tečaj
    lr_fx = [math.log(last[i - 1][1] / last[i][1]) for i in range(1, len(last))]
    sig_fx = statistics.stdev(lr_fx) * math.sqrt(252) * 100
    dani = [d for d, _ in ser]

    def rate(d):
        i = bisect_right(dani, d) - 1
        return ser[i][1] if i >= 0 else None

    hist = load_history(oznaka)[-253:]
    xs, ys = [], []
    for (d0, c0), (d1, c1) in zip(hist, hist[1:]):
        r0, r1 = rate(d0), rate(d1)
        if r0 and r1 and c0 > 0:
            xs.append(math.log(c1 / c0))
            ys.append(math.log(r0 / r1))
    rho = 0.0
    if len(xs) >= 60:
        try:
            rho = clamp(statistics.correlation(xs, ys), -0.9, 0.9)
        except statistics.StatisticsError:
            pass
    return sig_fx, rho


def news_sentiment(news, oznaka):
    """-1 (vrlo negativno) do +1 (vrlo pozitivno), ponderirano važnošću; None ako je premalo vijesti."""
    items = [n for n in news if n.get("oznaka") == oznaka]
    if len(items) < 2:
        return None, len(items)
    znak = {"pozitivno": 1, "negativno": -1}
    w = sum(n.get("vaznost", 1) for n in items)
    return sum(n.get("vaznost", 1) * znak.get(n.get("smjer"), 0) for n in items) / w, len(items)


def forecast(s, news, indeksi):
    """Vrati prognozu (u eurima) za sve horizonte i popis doprinosa (u % za svaki horizont)."""
    c = s.get("cijena")
    if not c:
        return None
    valuta = s.get("valuta") or "EUR"
    c_eur = s.get("cijena_eur") or c * (s.get("eur_tecaj") or 1)

    # --- volatilnost (godišnja, %) u izvornoj valuti ---
    vol_m = s.get("volatilnost_m")
    sig_rec = clamp(vol_m * 0.8 * math.sqrt(252), 12, 90) if vol_m else None
    sig_hist = realized_vol(s["oznaka"])
    if sig_hist is None:
        sig_hist = 0.5 * sig_rec + 0.5 * 30 if sig_rec else 30.0
    if sig_rec is None:
        sig_rec = sig_hist
    sig_hist = clamp(sig_hist, 15, 90)
    # --- tečaj: za ulagača u eurima kolebanje tečaja je dodatni rizik ---
    sig_fx, rho = fx_risk(s["oznaka"], valuta)

    # --- godišnji očekivani (prosječni) prinos: isti za sve dionice ---
    # Beta se ne koristi: povijesno rizičnije dionice nisu donosile veći prinos (ravna "linija tržišta").
    beta = s.get("beta")
    godisnje = [("Dugoročni prinos dionica", NERIZICNA + PREMIJA)]

    # --- korekcije (godišnje, %): najveće težine imaju pokazatelji s najboljom povijesnom potvrdom ---
    if s.get("ocjena") is not None:
        godisnje.append(("Momentum", 0.12 * (s["ocjena"] - 50)))  # ±6
    gore, dolje = s.get("revizije_gore"), s.get("revizije_dolje")
    if gore is not None and dolje is not None and gore + dolje >= 3:
        godisnje.append(("Revizije prognoza analitičara", 4 * (gore - dolje) / (gore + dolje)))  # ±4
    if s.get("eps_iznenadjenje") is not None:
        godisnje.append(("Zadnji rezultati prema očekivanjima", 3 * clamp(s["eps_iznenadjenje"] / 10, -1, 1)))  # ±3
    if s.get("ocjena_vrijednosti") is not None:
        godisnje.append(("Ocjena vrijednosti", 0.08 * (s["ocjena_vrijednosti"] - 50)))  # ±4
    if s.get("ocjena_kvalitete") is not None:
        godisnje.append(("Kvaliteta tvrtke", 0.06 * (s["ocjena_kvalitete"] - 50)))  # ±3
    razv = s.get("razvodnjavanje")
    if razv is not None and abs(razv) < 50:
        # tvrtke koje otkupljuju dionice povijesno prolaze bolje od onih koje izdaju nove
        godisnje.append(("Otkup ili izdavanje dionica", clamp(-0.5 * razv, -3, 3)))
    n_an = s.get("broj_analiticara") or 0
    if n_an >= 3 and s.get("potencijal") is not None:
        # ciljne cijene su u prosjeku preoptimistične i kasne za cijenom (nakon pada izgledaju kao velik
        # potencijal), pa im dajemo malu težinu; +15 % je "neutralno"
        godisnje.append(("Ciljna cijena analitičara", clamp(0.15 * (s["potencijal"] - 15), -4, 4)))
    # Fer vrijednost se više ne koristi: kod velikih tvrtki njezin medijan je najčešće upravo ciljna
    # cijena analitičara (dvostruko brojanje), a jeftinoću bolje mjeri ocjena vrijednosti.
    idx_key = BURZA_INDEKS.get(s.get("burza"))
    idx = indeksi.get(idx_key)
    stanje = 0.0
    if idx and idx.get("perf_3m") is not None and idx.get("perf_1m") is not None:
        if idx["perf_3m"] < -5 and idx["perf_1m"] < 0:
            stanje = -2.0
            godisnje.append((f"Stanje tržišta ({idx['naziv'].split(' (')[0]} u padu)", stanje))
        elif idx["perf_3m"] > 5 and idx["perf_1m"] > 0:
            stanje = 1.0
            godisnje.append((f"Stanje tržišta ({idx['naziv'].split(' (')[0]} u rastu)", stanje))
    if s.get("div_prinos"):
        godisnje.append(("Isplata dividende (cijena padne za dividendu)", -s["div_prinos"]))
    # što bi model očekivao za sam indeks (godišnje, cjenovno): za usporedbu "bolje ili lošije od tržišta"
    idx_god = NERIZICNA + PREMIJA + stanje - INDEKS_DIVIDENDA.get(idx_key, 1.5)
    idx_drag = INDEKS_VOL / 100

    # --- kratkoročne korekcije (u % za horizont, ne godišnje) ---
    sent, n_news = news_sentiment(news, s["oznaka"])
    rsi = s.get("rsi")
    kratko = {}
    if sent is not None:
        kratko["Vijesti zadnjih dana"] = {"1m": 1.5 * sent, "3m": 1.0 * sent, "6m": 0.75 * sent, "1g": 0.5 * sent}
    if rsi is not None and (rsi > 75 or rsi < 25):
        k = -1.0 if rsi > 75 else 1.0
        kratko["RSI (" + ("pregrijano" if rsi > 75 else "preprodano") + ")"] = {
            "1m": k, "3m": 0.5 * k, "6m": 0.25 * k, "1g": 0.0}

    ukupno_god = clamp(sum(v for _, v in godisnje), -25, 35)
    out = {}
    for h, (dana, t, naziv) in HORIZONTI.items():
        dopr = [(n, v * t) for n, v in godisnje] + [(n, v[h]) for n, v in kratko.items() if v[h]]
        mu = ukupno_god * t + sum(v[h] for v in kratko.values())
        w = TEZINA_NEDAVNE[h]
        sig_lok = (w * sig_rec + (1 - w) * sig_hist) / 100
        sfx = sig_fx / 100
        sig = math.sqrt(max(sig_lok ** 2 + sfx ** 2 + 2 * rho * sig_lok * sfx, 1e-6))
        sd = sig * math.sqrt(t)
        # medijan je niži od prosjeka: exp(-σ²t/2)
        m = math.log(1 + mu / 100) - sd ** 2 / 2
        # doprinos je izražen tako da zbroj svih doprinosa točno daje realnu prognozu
        dopr.append(("Kolebanje cijene", (1 + mu / 100) * (math.exp(-sd ** 2 / 2) - 1) * 100))
        idx_med = ((1 + idx_god * t / 100) * math.exp(-idx_drag ** 2 * t / 2) - 1) * 100
        pes, real, opt = c_eur * math.exp(m - Z * sd), c_eur * math.exp(m), c_eur * math.exp(m + Z * sd)
        out[h] = {
            "dana": dana, "naziv": naziv,
            "pes": pes, "realna": real, "opt": opt,
            "pes_pct": (pes / c_eur - 1) * 100, "realna_pct": (real / c_eur - 1) * 100, "opt_pct": (opt / c_eur - 1) * 100,
            "volatilnost": sig * 100, "volatilnost_lokalno": sig_lok * 100,
            "indeks_ocekivano_pct": idx_med, "prema_indeksu_pct": (math.exp(m) - 1) * 100 - idx_med,
            "prosjek_pct": mu,
            "doprinosi": [[n, round(v, 2)] for n, v in sorted(dopr, key=lambda x: -abs(x[1]))],
        }
    info = {"volatilnost_nedavna": sig_rec, "volatilnost_povijesna": sig_hist, "beta": beta,
            "vijesti_raspolozenje": sent, "vijesti_broj": n_news,
            "indeks": idx_key, "indeks_naziv": idx["naziv"].split(" (")[0] if idx else None}
    if valuta != "EUR":
        info.update({"tecaj_volatilnost": sig_fx, "tecaj_korelacija": rho})
    return out, info, c_eur


def init_db(con):
    con.execute(
        """CREATE TABLE IF NOT EXISTS prognoze (
            datum TEXT NOT NULL, oznaka TEXT NOT NULL, horizont TEXT NOT NULL, cilj_datum TEXT NOT NULL,
            cijena REAL, valuta TEXT, pes REAL, realna REAL, opt REAL, volatilnost REAL,
            podaci TEXT, sluzbena INTEGER DEFAULT 0,
            PRIMARY KEY (datum, oznaka, horizont)
        )"""
    )
    con.execute(
        """CREATE TABLE IF NOT EXISTS indeksi (
            datum TEXT NOT NULL, oznaka TEXT NOT NULL, razina REAL, sastav TEXT,
            PRIMARY KEY (datum, oznaka)
        )"""
    )


def uskladi_raspon(con):
    """Prognoze spremljene s drugim percentilom (do 7.12.2026. bio je 10./90.) preračunaj na trenutni.
    Realna prognoza i volatilnost ostaju iste, mijenja se samo širina raspona."""
    for d, o, h, real, vol, pod in con.execute(
            "SELECT datum, oznaka, horizont, realna, volatilnost, podaci FROM prognoze").fetchall():
        p = json.loads(pod or "{}")
        if p.get("kvantil", 10) == KVANTIL or h not in HORIZONTI or not vol or not real:
            continue
        sd = vol / 100 * math.sqrt(HORIZONTI[h][1])
        p["kvantil"] = KVANTIL
        con.execute("UPDATE prognoze SET pes=?, opt=?, podaci=? WHERE datum=? AND oznaka=? AND horizont=?",
                    (real * math.exp(-Z * sd), real * math.exp(Z * sd), json.dumps(p, ensure_ascii=False), d, o, h))


def zanemari_stari_model(con):
    """Službene prognoze modela starijeg od MODEL_PROVJERA_OD postaju obične dnevne prognoze: ostaju u
    bazi, ali se ne provjeravaju, ne broje u arhivi i ne određuju službenu prognozu tjedna."""
    n = 0
    for d, o, h, pod in con.execute("SELECT datum, oznaka, horizont, podaci FROM prognoze WHERE sluzbena=1").fetchall():
        if json.loads(pod or "{}").get("model", 1) < MODEL_PROVJERA_OD:
            con.execute("UPDATE prognoze SET sluzbena=0 WHERE datum=? AND oznaka=? AND horizont=?", (d, o, h))
            n += 1
    if n:
        print(f"Zanemareno službenih prognoza starog modela: {n}")


def actual_price(con, oznaka, cilj):
    """Stvarna cijena na ciljni datum: prvi zapis na taj dan ili do 7 dana poslije.
    Vraća (datum, cijena u izvornoj valuti, cijena u eurima)."""
    do = (date.fromisoformat(cilj) + timedelta(days=7)).isoformat()
    row = con.execute("SELECT datum, cijena, podaci FROM cijene WHERE oznaka=? AND datum>=? AND datum<=? "
                      "ORDER BY datum LIMIT 1", (oznaka, cilj, do)).fetchone()
    if not row or row[1] is None:
        return None
    p = json.loads(row[2] or "{}")
    eur = p.get("cijena_eur") or row[1] * (p.get("eur_tecaj") or 1)
    return row[0], row[1], eur


def index_return(con, key, d0, d1):
    """Prinos indeksa (u %) od d0 do d1 iz spremljenih dnevnih razina (najbliži zapis do 5 dana ranije)."""
    if not key:
        return None

    def row(d):
        od = (date.fromisoformat(d) - timedelta(days=5)).isoformat()
        return con.execute("SELECT razina, sastav FROM indeksi WHERE oznaka=? AND datum<=? AND datum>=? "
                           "ORDER BY datum DESC LIMIT 1", (key, d, od)).fetchone()

    a, b = row(d0), row(d1)
    if not a or not b:
        return None
    if a[1] and b[1]:
        # prosjek Zagrebačke burze: portfelj s ponderima s početnog dana
        s0, s1 = json.loads(a[1]), json.loads(b[1])
        par = [(w, s1[k][0] / p0) for k, (p0, w) in s0.items() if k in s1 and p0 and s1[k][0]]
        # promjena veća od 3× u bilo kojem smjeru gotovo je sigurno podjela dionica ili greška u podacima
        par = [(w, x) for w, x in par if 1 / 3 <= x <= 3]
        tot = sum(w for w, _ in par)
        return (sum(w * x for w, x in par) / tot - 1) * 100 if tot else None
    if a[0] and b[0]:
        return (b[0] / a[0] - 1) * 100
    return None


def main():
    now = datetime.now(timezone.utc)
    latest = json.loads(LATEST.read_text(encoding="utf-8"))
    news = json.loads(NEWS.read_text(encoding="utf-8")).get("vijesti", []) if NEWS.exists() else []
    indeksi = (latest.get("referenca") or {}).get("indeksi", {})
    burze = {s["oznaka"]: s.get("burza") for s in latest["dionice"]}
    datum = trading_date(now).date()
    datum_s = datum.isoformat()

    con = sqlite3.connect(DB_PATH)
    init_db(con)
    uskladi_raspon(con)
    zanemari_stari_model(con)
    tjedan = datum.isocalendar()[:2]
    trenutne = []
    for s in latest["dionice"]:
        res = forecast(s, news, indeksi)
        if not res:
            continue
        hz, info, c_eur = res
        for h, f in hz.items():
            cilj = (datum + timedelta(days=f["dana"])).isoformat()
            f["cilj_datum"] = cilj
            # službena = prva prognoza u kalendarskom tjednu (za ovu dionicu i horizont)
            vec = [r[0] for r in con.execute(
                "SELECT datum FROM prognoze WHERE oznaka=? AND horizont=? AND sluzbena=1 AND datum<>?",
                (s["oznaka"], h, datum_s)) if date.fromisoformat(r[0]).isocalendar()[:2] == tjedan]
            podaci = {"doprinosi": f["doprinosi"], "kvantil": KVANTIL, "model": MODEL, "valuta_izvorna": s.get("valuta"),
                      "cijena_izvorna": s["cijena"], "indeks": info["indeks"],
                      "indeks_ocekivano_pct": f["indeks_ocekivano_pct"], "prema_indeksu_pct": f["prema_indeksu_pct"]}
            con.execute("INSERT OR REPLACE INTO prognoze VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (datum_s, s["oznaka"], h, cilj, c_eur, "EUR", f["pes"], f["realna"], f["opt"],
                         f["volatilnost"], json.dumps(podaci, ensure_ascii=False), 0 if vec else 1))
        trenutne.append({"oznaka": s["oznaka"], "naziv": s["naziv"], "burza": s.get("burza"), "valuta": s.get("valuta"),
                         "cijena": s["cijena"], "cijena_eur": c_eur, "eur_tecaj": s.get("eur_tecaj"),
                         "info": info, "horizonti": hz})
    con.commit()

    # --- provjera dospjelih službenih prognoza ---
    dospjele, stat = [], {h: [] for h in HORIZONTI}
    for d, o, h, cilj, c0, val, pes, real, opt, pod in con.execute(
            "SELECT datum, oznaka, horizont, cilj_datum, cijena, valuta, pes, realna, opt, podaci FROM prognoze "
            "WHERE sluzbena=1 AND cilj_datum<=? ORDER BY cilj_datum DESC", (datum_s,)).fetchall():
        if h not in HORIZONTI:
            continue
        a = actual_price(con, o, cilj)
        if not a:
            continue
        p = json.loads(pod or "{}")
        stv = a[2] if val == "EUR" else a[1]
        rec = {"datum": d, "oznaka": o, "horizont": h, "cilj_datum": cilj, "stvarni_datum": a[0], "cijena": c0,
               "valuta": val, "pes": pes, "realna": real, "opt": opt, "stvarno": stv, "model": p.get("model", 1),
               "u_rasponu": pes <= stv <= opt, "greska_pct": (real / stv - 1) * 100,
               "smjer_pogodjen": (real - c0) * (stv - c0) > 0 or abs(stv / c0 - 1) < 0.005}
        # interval score: širina raspona + kazna za promašaj (2/α puta udaljenost od granice), u % početne cijene
        alfa = 2 * p.get("kvantil", 10) / 100
        rec["sirina_pct"] = (opt - pes) / c0 * 100
        rec["kazna_pct"] = 2 / alfa * (max(pes - stv, 0) + max(stv - opt, 0)) / c0 * 100
        rec["interval_score"] = rec["sirina_pct"] + rec["kazna_pct"]
        # usporedba s indeksom (u izvornoj valuti, pa se tečaj poništi)
        key = p.get("indeks") or BURZA_INDEKS.get(burze.get(o))
        r_idx = index_return(con, key, d, a[0])
        if r_idx is not None:
            c_lok = p.get("cijena_izvorna") or c0
            stv_vs = (a[1] / c_lok - 1) * 100 - r_idx
            prog_vs = p.get("prema_indeksu_pct")
            if prog_vs is None:
                prog_vs = (real / c0 - 1) * 100 - (NERIZICNA + PREMIJA - INDEKS_DIVIDENDA.get(key, 1.5)) * HORIZONTI[h][1]
            rec.update({"indeks_pct": r_idx, "stvarno_vs_indeks": stv_vs, "prognoza_vs_indeks": prog_vs,
                        "odnos_pogodjen": prog_vs * stv_vs > 0,
                        "bolje_od_naivne": abs(stv_vs - prog_vs) < abs(stv_vs)})
        dospjele.append(rec)
        stat[h].append(rec)

    def avg(rs, k, fn=lambda x: x):
        v = [fn(r[k]) for r in rs if r.get(k) is not None]
        return statistics.mean(v) if v else None

    provjera = {}
    for h, rs in stat.items():
        nxt = con.execute("SELECT MIN(cilj_datum) FROM prognoze WHERE sluzbena=1 AND horizont=? AND cilj_datum>?",
                          (h, datum_s)).fetchone()[0]
        ri = [r for r in rs if "indeks_pct" in r]
        provjera[h] = {
            "broj": len(rs),
            "u_rasponu_pct": 100 * sum(r["u_rasponu"] for r in rs) / len(rs) if rs else None,
            "prosj_greska_pct": avg(rs, "greska_pct", abs),
            "smjer_pct": 100 * sum(r["smjer_pogodjen"] for r in rs) / len(rs) if rs else None,
            "interval_score": avg(rs, "interval_score"),
            "sirina_pct": avg(rs, "sirina_pct"),
            "kazna_pct": avg(rs, "kazna_pct"),
            "indeks_broj": len(ri),
            "odnos_pct": 100 * sum(r["odnos_pogodjen"] for r in ri) / len(ri) if ri else None,
            "bolje_od_naivne_pct": 100 * sum(r["bolje_od_naivne"] for r in ri) / len(ri) if ri else None,
            "greska_vs_indeks": statistics.mean(abs(r["stvarno_vs_indeks"] - r["prognoza_vs_indeks"]) for r in ri) if ri else None,
            "greska_naivna": statistics.mean(abs(r["stvarno_vs_indeks"]) for r in ri) if ri else None,
            "sljedece_dospijeva": nxt,
        }
    ukupno = con.execute("SELECT COUNT(*), COUNT(DISTINCT datum), MIN(datum) FROM prognoze WHERE sluzbena=1").fetchone()
    con.close()

    OUT.write_text(json.dumps({
        "azurirano": now.isoformat(timespec="minutes"), "datum": datum_s, "kvantil": KVANTIL, "valuta": "EUR",
        "trenutne": trenutne, "provjera": provjera, "dospjele": dospjele[:80],
        "arhiva": {"sluzbenih_prognoza": ukupno[0], "dana": ukupno[1], "od": ukupno[2]},
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Prognoze za {len(trenutne)} dionica spremljene; dospjelih za provjeru: {len(dospjele)}")


if __name__ == "__main__":
    main()
