"""Prognoza cijena za 1 mjesec, 3 mjeseca i 1 godinu (pesimistična, realna, optimistična).

Model je namjerno jednostavan i proziran:
  * očekivani prinos = tržišni prinos prema beti + male korekcije iz pokazatelja koje već prikupljamo
    (analitičari, fer vrijednost, momentum, vrijednost, kvaliteta, revizije prognoza, iznenađenje u
    rezultatima, vijesti, stanje tržišta, RSI) − dividenda (cijena padne za iznos dividende);
  * raspon = volatilnost iz povijesti cijena (log-normalna razdioba): pesimistična i optimistična
    prognoza su 25. i 75. percentil (1 od 4 ishoda je lošiji, odnosno bolji), pa bi stvarna cijena
    u otprilike polovici slučajeva trebala završiti između njih.

Prognoze se spremaju svaki dan u data/dionice.db (tablica prognoze). Prva prognoza u svakom
kalendarskom tjednu je "službena" i koristi se za provjeru točnosti kad dospije.
"""
import json
import math
import sqlite3
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fetch_prices import BURZA_INDEKS, DB_PATH, HIST_DIR, ROOT, trading_date  # noqa: E402

LATEST = ROOT / "docs" / "data" / "latest.json"
NEWS = ROOT / "docs" / "data" / "news.json"
OUT = ROOT / "docs" / "data" / "prognoze.json"

HORIZONTI = {"1m": (30, 1 / 12, "1 mjesec"), "3m": (91, 0.25, "3 mjeseca"), "1g": (365, 1.0, "1 godina")}
KVANTIL = 25  # pesimistična = 25. percentil, optimistična = 75. percentil
Z = statistics.NormalDist().inv_cdf(1 - KVANTIL / 100)  # ≈ 0,674
NERIZICNA = 3.0  # % godišnje (približno kamate na državne obveznice)
PREMIJA = 5.0  # % godišnje: dugoročna premija dionica iznad nerizične kamate


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def realized_vol(oznaka):
    """Godišnja volatilnost iz dnevnih cijena (ako ima barem 60 dana povijesti)."""
    p = HIST_DIR / f"{oznaka}.json"
    if not p.exists():
        return None
    rows = [r[1] for r in json.loads(p.read_text(encoding="utf-8")).get("podaci", []) if r[1]]
    rows = rows[-253:]
    if len(rows) < 60:
        return None
    lr = [math.log(rows[i] / rows[i - 1]) for i in range(1, len(rows)) if rows[i - 1] > 0]
    return statistics.stdev(lr) * math.sqrt(252) * 100


def news_sentiment(news, oznaka):
    """-1 (vrlo negativno) do +1 (vrlo pozitivno), ponderirano važnošću; None ako je premalo vijesti."""
    items = [n for n in news if n.get("oznaka") == oznaka]
    if len(items) < 2:
        return None, len(items)
    znak = {"pozitivno": 1, "negativno": -1}
    w = sum(n.get("vaznost", 1) for n in items)
    return sum(n.get("vaznost", 1) * znak.get(n.get("smjer"), 0) for n in items) / w, len(items)


def forecast(s, news, indeksi):
    """Vrati prognozu za sve horizonte i popis doprinosa (u % za svaki horizont)."""
    c = s.get("cijena")
    if not c:
        return None

    # --- volatilnost (godišnja, %) ---
    vol_m = s.get("volatilnost_m")
    sig_rec = clamp(vol_m * 0.8 * math.sqrt(252), 12, 90) if vol_m else None
    sig_hist = realized_vol(s["oznaka"])
    if sig_hist is None:
        sig_hist = 0.5 * sig_rec + 0.5 * 30 if sig_rec else 30.0
    if sig_rec is None:
        sig_rec = sig_hist
    sig_hist = clamp(sig_hist, 15, 90)

    # --- godišnji očekivani prinos: tržište prema beti ---
    beta = s.get("beta")
    beta_adj = clamp(0.67 * beta + 0.33, 0.3, 2.0) if beta is not None else 1.0
    godisnje = [("Tržišni prinos (prema beti)", NERIZICNA + PREMIJA * beta_adj)]

    # --- korekcije (godišnje, %) ---
    n_an = s.get("broj_analiticara") or 0
    if n_an >= 3 and s.get("potencijal") is not None:
        # ciljne cijene su u prosjeku preoptimistične, pa ih jako umanjujemo (+10 % je "neutralno")
        godisnje.append(("Ciljna cijena analitičara", clamp(0.35 * (s["potencijal"] - 10), -10, 10)))
    if s.get("do_fer_vrijednosti") is not None:
        godisnje.append(("Fer vrijednost", clamp(0.10 * s["do_fer_vrijednosti"], -6, 6)))
    if s.get("ocjena") is not None:
        godisnje.append(("Momentum", 0.12 * (s["ocjena"] - 50)))
    if s.get("ocjena_vrijednosti") is not None:
        godisnje.append(("Ocjena vrijednosti", 0.06 * (s["ocjena_vrijednosti"] - 50)))
    if s.get("ocjena_kvalitete") is not None:
        godisnje.append(("Kvaliteta tvrtke", 0.04 * (s["ocjena_kvalitete"] - 50)))
    gore, dolje = s.get("revizije_gore"), s.get("revizije_dolje")
    if gore is not None and dolje is not None and gore + dolje >= 3:
        godisnje.append(("Revizije prognoza analitičara", 3 * (gore - dolje) / (gore + dolje)))
    if s.get("eps_iznenadjenje") is not None:
        godisnje.append(("Zadnji rezultati prema očekivanjima", 2 * clamp(s["eps_iznenadjenje"] / 10, -1, 1)))
    idx = indeksi.get(BURZA_INDEKS.get(s.get("burza")))
    if idx and idx.get("perf_3m") is not None and idx.get("perf_1m") is not None:
        if idx["perf_3m"] < -5 and idx["perf_1m"] < 0:
            godisnje.append((f"Stanje tržišta ({idx['naziv'].split(' (')[0]} u padu)", -2.0))
        elif idx["perf_3m"] > 5 and idx["perf_1m"] > 0:
            godisnje.append((f"Stanje tržišta ({idx['naziv'].split(' (')[0]} u rastu)", 1.0))
    if s.get("div_prinos"):
        godisnje.append(("Isplata dividende (cijena padne za dividendu)", -s["div_prinos"]))

    # --- kratkoročne korekcije (u % za horizont, ne godišnje) ---
    sent, n_news = news_sentiment(news, s["oznaka"])
    rsi = s.get("rsi")
    kratko = {}
    if sent is not None:
        kratko["Vijesti zadnjih dana"] = {"1m": 1.5 * sent, "3m": 1.0 * sent, "1g": 0.5 * sent}
    if rsi is not None and (rsi > 75 or rsi < 25):
        kratko["RSI (" + ("pregrijano" if rsi > 75 else "preprodano") + ")"] = {
            "1m": -1.0 if rsi > 75 else 1.0, "3m": -0.5 if rsi > 75 else 0.5, "1g": 0.0}

    ukupno_god = clamp(sum(v for _, v in godisnje), -25, 35)
    out = {}
    for h, (dana, t, naziv) in HORIZONTI.items():
        dopr = [(n, v * t) for n, v in godisnje] + [(n, v[h]) for n, v in kratko.items() if v[h]]
        mu = ukupno_god * t + sum(v[h] for v in kratko.values())
        w = {"1m": 0.6, "3m": 0.4, "1g": 0.2}[h]
        sig = (w * sig_rec + (1 - w) * sig_hist) / 100
        m = math.log(1 + mu / 100)
        sd = sig * math.sqrt(t)
        pes, real, opt = c * math.exp(m - Z * sd), c * math.exp(m), c * math.exp(m + Z * sd)
        out[h] = {
            "dana": dana, "naziv": naziv,
            "pes": pes, "realna": real, "opt": opt,
            "pes_pct": (pes / c - 1) * 100, "realna_pct": (real / c - 1) * 100, "opt_pct": (opt / c - 1) * 100,
            "volatilnost": sig * 100,
            "doprinosi": [[n, round(v, 2)] for n, v in sorted(dopr, key=lambda x: -abs(x[1]))],
        }
    return out, {"volatilnost_nedavna": sig_rec, "volatilnost_povijesna": sig_hist, "beta": beta,
                 "vijesti_raspolozenje": sent, "vijesti_broj": n_news}


def init_db(con):
    con.execute(
        """CREATE TABLE IF NOT EXISTS prognoze (
            datum TEXT NOT NULL, oznaka TEXT NOT NULL, horizont TEXT NOT NULL, cilj_datum TEXT NOT NULL,
            cijena REAL, valuta TEXT, pes REAL, realna REAL, opt REAL, volatilnost REAL,
            podaci TEXT, sluzbena INTEGER DEFAULT 0,
            PRIMARY KEY (datum, oznaka, horizont)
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


def actual_price(con, oznaka, cilj):
    """Stvarna cijena na ciljni datum: prvi zapis na taj dan ili do 7 dana poslije."""
    do = (date.fromisoformat(cilj) + timedelta(days=7)).isoformat()
    row = con.execute("SELECT datum, cijena FROM cijene WHERE oznaka=? AND datum>=? AND datum<=? ORDER BY datum LIMIT 1",
                      (oznaka, cilj, do)).fetchone()
    return row


def main():
    now = datetime.now(timezone.utc)
    latest = json.loads(LATEST.read_text(encoding="utf-8"))
    news = json.loads(NEWS.read_text(encoding="utf-8")).get("vijesti", []) if NEWS.exists() else []
    indeksi = (latest.get("referenca") or {}).get("indeksi", {})
    datum = trading_date(now).date()
    datum_s = datum.isoformat()

    con = sqlite3.connect(DB_PATH)
    init_db(con)
    uskladi_raspon(con)
    tjedan = datum.isocalendar()[:2]
    trenutne = []
    for s in latest["dionice"]:
        res = forecast(s, news, indeksi)
        if not res:
            continue
        hz, info = res
        for h, f in hz.items():
            cilj = (datum + timedelta(days=f["dana"])).isoformat()
            f["cilj_datum"] = cilj
            # službena = prva prognoza u kalendarskom tjednu (za ovu dionicu i horizont)
            vec = [r[0] for r in con.execute(
                "SELECT datum FROM prognoze WHERE oznaka=? AND horizont=? AND sluzbena=1 AND datum<>?",
                (s["oznaka"], h, datum_s)) if date.fromisoformat(r[0]).isocalendar()[:2] == tjedan]
            con.execute("INSERT OR REPLACE INTO prognoze VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (datum_s, s["oznaka"], h, cilj, s["cijena"], s.get("valuta"), f["pes"], f["realna"], f["opt"],
                         f["volatilnost"], json.dumps({"doprinosi": f["doprinosi"], "kvantil": KVANTIL}, ensure_ascii=False),
                         0 if vec else 1))
        trenutne.append({"oznaka": s["oznaka"], "naziv": s["naziv"], "burza": s.get("burza"), "valuta": s.get("valuta"),
                         "cijena": s["cijena"], "eur_tecaj": s.get("eur_tecaj"), "info": info, "horizonti": hz})
    con.commit()

    # --- provjera dospjelih službenih prognoza ---
    dospjele, stat = [], {h: [] for h in HORIZONTI}
    for d, o, h, cilj, c0, val, pes, real, opt in con.execute(
            "SELECT datum, oznaka, horizont, cilj_datum, cijena, valuta, pes, realna, opt FROM prognoze "
            "WHERE sluzbena=1 AND cilj_datum<=? ORDER BY cilj_datum DESC", (datum_s,)):
        a = actual_price(con, o, cilj)
        if not a:
            continue
        stv = a[1]
        rec = {"datum": d, "oznaka": o, "horizont": h, "cilj_datum": cilj, "stvarni_datum": a[0], "cijena": c0,
               "valuta": val, "pes": pes, "realna": real, "opt": opt, "stvarno": stv,
               "u_rasponu": pes <= stv <= opt, "greska_pct": (real / stv - 1) * 100,
               "smjer_pogodjen": (real - c0) * (stv - c0) > 0 or abs(stv / c0 - 1) < 0.005}
        dospjele.append(rec)
        stat[h].append(rec)
    provjera = {}
    for h, rs in stat.items():
        nxt = con.execute("SELECT MIN(cilj_datum) FROM prognoze WHERE sluzbena=1 AND horizont=? AND cilj_datum>?",
                          (h, datum_s)).fetchone()[0]
        provjera[h] = {
            "broj": len(rs),
            "u_rasponu_pct": 100 * sum(r["u_rasponu"] for r in rs) / len(rs) if rs else None,
            "prosj_greska_pct": statistics.mean(abs(r["greska_pct"]) for r in rs) if rs else None,
            "smjer_pct": 100 * sum(r["smjer_pogodjen"] for r in rs) / len(rs) if rs else None,
            "sljedece_dospijeva": nxt,
        }
    ukupno = con.execute("SELECT COUNT(*), COUNT(DISTINCT datum), MIN(datum) FROM prognoze WHERE sluzbena=1").fetchone()
    con.close()

    OUT.write_text(json.dumps({
        "azurirano": now.isoformat(timespec="minutes"), "datum": datum_s, "kvantil": KVANTIL, "trenutne": trenutne,
        "provjera": provjera, "dospjele": dospjele[:60],
        "arhiva": {"sluzbenih_prognoza": ukupno[0], "dana": ukupno[1], "od": ukupno[2]},
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Prognoze za {len(trenutne)} dionica spremljene; dospjelih za provjeru: {len(dospjele)}")


if __name__ == "__main__":
    main()
