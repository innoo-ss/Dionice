"""Podjele dionica (split): prilagodba svih spremljenih podataka.

Kad se dionica podijeli npr. u omjeru 1:10, svaka stara dionica postaje 10 novih, a cijena jedne
dionice padne na desetinu. Vrijednost udjela se ne mijenja. Bez prilagodbe bi taj dan izgledao kao pad
od 90 %: pokvario bi povijest cijena, provjeru prognoza, prosjek Zagrebačke burze i obavijesti.

Najavljene podjele upisuju se u config.json pod "podjele". Ako je poznat prvi dan trgovanja
podijeljenim dionicama, upisuje se kao "datum". Ako nije, agent sam prepozna taj dan: cijena u odnosu
na prethodni zapis padne otprilike za omjer podjele (npr. na 7,5–12,5 % kod omjera 1:10).

Na dan podjele sve spremljene cijene prije toga dana dijele se omjerom (u tablicama cijene, prognoze
i sastavu prosjeka ZSE-a), a volumeni se množe omjerom. Postotci (prinosi, prognoze u %) se ne mijenjaju.
Svaka podjela se primjenjuje samo jednom (tablica podjele).
"""
import json
import math
import sys
from datetime import date, datetime, timedelta, timezone

# podaci po dionici koji se dijele omjerom (cijene i iznosi po dionici)
POLJA_PO_DIONICI = (
    "cijena", "cijena_eur", "max_52t", "min_52t", "sma50", "sma200", "ciljna_cijena",
    "fer_vrijednost", "fer_vrijednost_eur", "eps", "eps_razrijedjeni", "eps_prognoza", "eps_prognoza_lokalno",
    "div_po_dionici_god", "div_po_dionici_kv", "div_zadnja", "div_zadnja_eur", "div_zadnja_iznos",
    "div_sljedeca_iznos",
)
POLJA_VOLUMEN = ("volumen", "prosj_volumen_30d")  # broj dionica: množi se omjerom
TOLERANCIJA = 0.25  # cijena/prethodna × omjer mora biti unutar 1 ± 0,25

# TradingView zna nekoliko dana nakon podjele davati podatke izračunate iz cijena i iznosa prije podjele.
PRATI_DANA = 90
POLJA_POVIJEST = ("sma50", "sma200", "max_52t")  # iz povijesti cijena
POLJA_PROMJENE = {"perf_1t": 7, "perf_1m": 30, "perf_3m": 91, "perf_6m": 182, "perf_1g": 365, "perf_3g": 1095,
                  "perf_5g": 1826, "perf_ytd": None}  # prinos u %, iz cijene prije toliko dana
POLJA_IZNOSI = ("eps", "eps_razrijedjeni", "eps_prognoza", "ciljna_cijena", "div_zadnja_iznos", "div_po_dionici_god",
                "div_po_dionici_kv", "div_sljedeca_iznos")  # iznosi po dionici iz izvještaja i procjena analitičara
POLJA_OMJERI_CIJENE = ("pe", "pb", "ps", "p_fcf")  # nova cijena / stari iznos po dionici: omjer puta premali


def init_db(con):
    con.execute(
        """CREATE TABLE IF NOT EXISTS podjele (
            simbol TEXT NOT NULL, datum TEXT NOT NULL, omjer REAL NOT NULL, oznaka TEXT,
            cijena_prije REAL, cijena_poslije REAL, primijenjeno TEXT,
            PRIMARY KEY (simbol, datum)
        )"""
    )


def najave(config):
    return [n for n in (config.get("podjele") or {}).get("popis", []) if n.get("simbol") and (n.get("omjer") or 0) > 1]


def primijenjena(con, n):
    """Je li ova najavljena podjela već provedena (nakon dana kad je izglasana)."""
    return con.execute("SELECT datum FROM podjele WHERE simbol=? AND omjer=? AND datum>=?",
                       (n["simbol"], n["omjer"], n.get("izglasano") or "0000")).fetchone()


def _cijena(con, n, datum, prije):
    """(datum, cijena) na zadani dan ili zadnji zapis prije njega: iz naših dnevnih zapisa ako dionicu
    pratimo, inače iz sastava prosjeka ZSE-a."""
    op = "<" if prije else "="
    if n.get("oznaka"):
        row = con.execute(f"SELECT datum, cijena FROM cijene WHERE oznaka=? AND datum{op}? AND cijena IS NOT NULL "
                          "ORDER BY datum DESC LIMIT 1", (n["oznaka"], datum)).fetchone()
        if row:
            return row
    for d, s in con.execute(f"SELECT datum, sastav FROM indeksi WHERE sastav IS NOT NULL AND datum{op}? "
                            "ORDER BY datum DESC LIMIT 10", (datum,)):
        v = json.loads(s).get(n["simbol"])
        if v and v[0]:
            return d, v[0]
    return None


def _podijeli(p, omjer):
    for k in POLJA_PO_DIONICI:
        if isinstance(p.get(k), (int, float)) and not isinstance(p.get(k), bool):
            p[k] = p[k] / omjer
    for k in POLJA_VOLUMEN:
        if isinstance(p.get(k), (int, float)) and not isinstance(p.get(k), bool):
            p[k] = p[k] * omjer
    for v in (p.get("fer_procjene") or {}).values():
        for k in ("iznos", "eur"):
            if isinstance(v.get(k), (int, float)):
                v[k] = v[k] / omjer
    return p


def prilagodi(con, simbol, oznaka, omjer, datum):
    """Sve zapise prije dana podjele preračunaj kao da je podjela uvijek vrijedila."""
    if oznaka:
        for d, pod, c in con.execute("SELECT datum, podaci, cijena FROM cijene WHERE oznaka=? AND datum<?",
                                     (oznaka, datum)).fetchall():
            con.execute("UPDATE cijene SET podaci=?, cijena=? WHERE datum=? AND oznaka=?",
                        (json.dumps(_podijeli(json.loads(pod), omjer), ensure_ascii=False),
                         c / omjer if c is not None else None, d, oznaka))
        for d, h, c, pes, real, opt, pod in con.execute(
                "SELECT datum, horizont, cijena, pes, realna, opt, podaci FROM prognoze WHERE oznaka=? AND datum<?",
                (oznaka, datum)).fetchall():
            p = json.loads(pod or "{}")
            if isinstance(p.get("cijena_izvorna"), (int, float)):
                p["cijena_izvorna"] = p["cijena_izvorna"] / omjer
            con.execute("UPDATE prognoze SET cijena=?, pes=?, realna=?, opt=?, podaci=? "
                        "WHERE datum=? AND oznaka=? AND horizont=?",
                        (*[(v / omjer if v is not None else None) for v in (c, pes, real, opt)],
                         json.dumps(p, ensure_ascii=False), d, oznaka, h))
    for d, k, s in con.execute("SELECT datum, oznaka, sastav FROM indeksi WHERE sastav IS NOT NULL AND datum<?",
                               (datum,)).fetchall():
        sa = json.loads(s)
        if simbol in sa and sa[simbol][0]:
            sa[simbol][0] = sa[simbol][0] / omjer
            con.execute("UPDATE indeksi SET sastav=? WHERE datum=? AND oznaka=?", (json.dumps(sa), d, k))


def primijeni(con, config, datum):
    """Provedi najavljene podjele koje su stupile na snagu do zadanog dana (trgovinski dan, YYYY-MM-DD).
    Vraća popis provedenih podjela."""
    init_db(con)
    provedene = []
    for n in najave(config):
        row = primijenjena(con, n)
        if row:
            if row[0] == datum:  # kasnije pokretanje istog dana: zapamti zadnju cijenu (zatvaranje), ne onu iz sredine dana
                danas = _cijena(con, n, datum, prije=False)
                if danas and danas[1]:
                    con.execute("UPDATE podjele SET cijena_poslije=? WHERE simbol=? AND datum=?", (danas[1], n["simbol"], datum))
            continue
        omjer = float(n["omjer"])
        # Upisani datum samo kaže od kada podjela vrijedi. Primjenjuje se tek kad i cijena potvrdi omjer:
        # izvor zna kasniti ili ponavljati staru cijenu, a krivo primijenjena podjela pokvarila bi povijest.
        if n.get("datum") and datum < n["datum"]:
            continue
        danas, prije = _cijena(con, n, datum, prije=False), _cijena(con, n, datum, prije=True)
        if not danas or not prije or not prije[1]:
            continue
        if abs(danas[1] / prije[1] * omjer - 1) > TOLERANCIJA:
            if n.get("datum"):
                print(f"Podjela {n['simbol']} vrijedi od {n['datum']}, ali cijena ({danas[1]:g} prema {prije[1]:g}) "
                      "još ne pokazuje omjer; čekam", file=sys.stderr)
            continue
        dan = datum
        prilagodi(con, n["simbol"], n.get("oznaka"), omjer, dan)
        con.execute("INSERT OR REPLACE INTO podjele VALUES (?,?,?,?,?,?,?)",
                    (n["simbol"], dan, omjer, n.get("oznaka"), prije[1] if prije else None,
                     danas[1] if danas else None, datetime.now(timezone.utc).isoformat(timespec="minutes")))
        provedene.append({**n, "datum": dan, "cijena_prije": prije[1] if prije else None,
                          "cijena_poslije": danas[1] if danas else None})
        print(f"Podjela dionica {n['simbol']} 1:{omjer:g} od {dan}: spremljeni podaci prilagođeni")
    con.commit()
    return provedene


def aktivne(con, config, datum):
    """Podjele za koje TradingView možda još daje podatke na staroj osnovi: provedene u zadnjih PRATI_DANA dana
    i najavljene koje su možda stupile na snagu danas. {simbol TradingViewa: podaci za ispravi()}"""
    init_db(con)
    out = {}
    od = (date.fromisoformat(datum) - timedelta(days=PRATI_DANA)).isoformat()
    for n in najave(config):
        omjer = float(n["omjer"])
        row = primijenjena(con, n)
        if row:
            if not od <= row[0] <= datum:
                continue
            dan, b = row[0], 1.0  # spremljeni zapisi prije podjele već su preračunati
        else:
            if n.get("datum") and datum < n["datum"]:
                continue
            dan, b = datum, omjer  # podjela bi stupila na snagu danas; zapisi su još na staroj osnovi
        prije = _cijena(con, n, dan, prije=True)
        ref = None
        if n.get("oznaka"):
            r = con.execute("SELECT podaci FROM cijene WHERE oznaka=? AND datum<? ORDER BY datum DESC LIMIT 1",
                            (n["oznaka"], dan)).fetchone()
            ref = json.loads(r[0]) if r else None
        out[n["simbol"]] = {"omjer": omjer, "dan": dan, "provedena": bool(row), "b": b, "ref": ref,
                            "cijena_prije": prije[1] / b if prije and prije[1] else None}
    return out


def ispravi(rec, info, datum):
    """Podatke TradingViewa koji su još na osnovi prije podjele preračunaj na nove dionice (mijenja rec).
    Povijest cijena (prosjeci, godišnji raspon, prinosi) prepoznaje se po tome što je prosjek oko omjer puta
    veći od cijene; iznosi po dionici (EPS, dividenda, ciljna cijena) i omjeri (P/E, P/B, P/FCF) po usporedbi
    sa zadnjim zapisom prije podjele. Vraća popis ispravljenih polja."""
    c = rec.get("cijena") if rec else None
    if not info or not c:
        return []
    m, ref, b = info["omjer"], info.get("ref") or {}, info["b"]
    granica = math.sqrt(m)  # između "isto" (1) i "omjer puta" (m)
    p = info.get("cijena_prije")  # zadnja cijena prije podjele, preračunata na nove dionice
    if not info["provedena"]:  # podjela još nije zabilježena: cijena mora potvrditi omjer
        if not p or abs(c / p - 1) > TOLERANCIJA:
            return []
    elif p and c > p * granica:  # izvor opet daje staru cijenu: ne ispravljaj napola
        return []

    def num(d, k):
        v = d.get(k)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    out = []
    # 1. povijest cijena
    stara = False
    for k in POLJA_POVIJEST:
        v = num(rec, k)
        if v and v > c * granica:
            rec[k], stara = v / m, True
            out.append(k)
    if stara:
        v, r_min = num(rec, "min_52t"), num(ref, "min_52t")
        kand = [x for x in ((v / m if v and v > c * granica else v), (r_min / b if r_min else None)) if x]
        if kand:
            rec["min_52t"] = min(kand)
            out.append("min_52t")
        if datum == info["dan"] and info.get("cijena_prije") and num(rec, "promjena_1d") is not None:
            rec["promjena_1d"] = (c / info["cijena_prije"] - 1) * 100
            out.append("promjena_1d")
        d0, dan = date.fromisoformat(datum), info["dan"]
        for k, dana in POLJA_PROMJENE.items():
            v = num(rec, k)
            pocetak = f"{d0.year - 1}-12-31" if dana is None else (d0 - timedelta(days=dana)).isoformat()
            if v is not None and v > -100 and pocetak < dan:
                rec[k] = ((1 + v / 100) * m - 1) * 100
                out.append(k)
        for k in ("rsi", "tehnicka_preporuka"):  # ne mogu se preračunati
            if rec.get(k) is not None:
                rec[k] = None
                out.append(k)
    # 2. iznosi po dionici i omjeri s cijenom (samo za praćene dionice, uz zapis prije podjele)
    for k in POLJA_IZNOSI:
        v, r = num(rec, k), num(ref, k)
        if v and r and v / (r / b) > granica:
            rec[k] = v / m
            out.append(k)
            if k == "ciljna_cijena":
                rec["potencijal"] = (rec[k] / c - 1) * 100
                out.append("potencijal")
    for k in POLJA_OMJERI_CIJENE:
        v, r = num(rec, k), num(ref, k)
        if v and r and v / r > 0 and v / r < 1 / granica:
            rec[k] = v * m
            out.append(k)
    v, r = num(rec, "div_prinos"), num(ref, "div_prinos")
    if v and r and v / r > granica:
        rec["div_prinos"] = v / m
        out.append("div_prinos")
    v, r = num(rec, "prosj_volumen_30d"), num(ref, "prosj_volumen_30d")
    if v and r and v / (r * b) < 1 / granica:
        rec["prosj_volumen_30d"] = v * m
        out.append("prosj_volumen_30d")
    return out


def stanje(con, config, datum):
    """{oznaka: info} za praćene dionice: najavljena (još nije provedena) ili nedavno provedena podjela."""
    init_db(con)
    out = {}
    for n in najave(config):
        if not n.get("oznaka"):
            continue
        row = primijenjena(con, n)
        if row:
            out[n["oznaka"]] = {"status": "provedena", "omjer": n["omjer"], "datum": row[0]}
        else:
            out[n["oznaka"]] = {"status": "najavljena", "omjer": n["omjer"], "datum": n.get("datum"),
                                "izglasano": n.get("izglasano"), "napomena": n.get("napomena")}
    return out
