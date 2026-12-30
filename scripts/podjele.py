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
import sys
from datetime import datetime, timezone

# podaci po dionici koji se dijele omjerom (cijene i iznosi po dionici)
POLJA_PO_DIONICI = (
    "cijena", "cijena_eur", "max_52t", "min_52t", "sma50", "sma200", "ciljna_cijena",
    "fer_vrijednost", "fer_vrijednost_eur", "eps", "eps_razrijedjeni", "eps_prognoza", "eps_prognoza_lokalno",
    "div_po_dionici_god", "div_po_dionici_kv", "div_zadnja", "div_zadnja_eur", "div_zadnja_iznos",
    "div_sljedeca_iznos",
)
POLJA_VOLUMEN = ("volumen", "prosj_volumen_30d")  # broj dionica: množi se omjerom
TOLERANCIJA = 0.25  # cijena/prethodna × omjer mora biti unutar 1 ± 0,25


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
