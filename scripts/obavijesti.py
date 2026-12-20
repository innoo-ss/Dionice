"""Obavijesti na Telegram o značajnim promjenama praćenih dionica.

Pokreće se na kraju večernjeg ažuriranja. Pravila i pragovi su u config.json pod "obavijesti".
Tajne (GitHub → Settings → Secrets and variables → Actions):
  TELEGRAM_TOKEN      token bota od @BotFather
  TELEGRAM_CHAT_ID    broj razgovora s botom (bot ga sam pošalje kod prve probe)
  OBAVIJESTI_RAZINE   po želji, osobne razine cijena u eurima, jedna po retku, npr. "ZABA ispod 20"

Načini rada:
  python scripts/obavijesti.py            pregled u zapisniku, ništa se ne šalje ni ne bilježi
  python scripts/obavijesti.py --salji    šalje i bilježi poslano (večernje pokretanje)
  python scripts/obavijesti.py --proba    probna poruka s današnjim stanjem, ništa se ne bilježi

Zapisnik pokretanja je javan, pa se osobne razine nikad ne ispisuju.
"""
import hashlib
import html
import json
import math
import os
import re
import sqlite3
import statistics
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from fetch_prices import CONFIG, DB_PATH, HIST_DIR, OUT_PATH, ZSE_MIN_PROMET, trading_date
import podjele

OCFG = {
    "stranica": "https://innoo-ss.github.io/Dionice/",
    "dnevni_sigma": 3.0, "dnevni_min": 3.0, "dnevni_max": 10.0,
    "tjedni_sigma": 2.5, "tjedni_min": 6.0, "tjedni_max": 20.0,
    "tjedni_pauza_dana": 7,
    "trend_pojas": 2.0, "trend_pauza_dana": 28,
    "ekstrem_pauza_dana": 28,
    "volumen_puta": 3.0,
    "zse_min_promet": ZSE_MIN_PROMET,
    "vijesti": True, "vijesti_max": 5, "vijesti_sati": 30,
}
OCFG.update({k: v for k, v in CONFIG.get("obavijesti", {}).items() if not k.startswith("_")})

MJESECI = ["siječnja", "veljače", "ožujka", "travnja", "svibnja", "lipnja", "srpnja",
           "kolovoza", "rujna", "listopada", "studenoga", "prosinca"]
DANI = ["ponedjeljak", "utorak", "srijeda", "četvrtak", "petak", "subota", "nedjelja"]
DANI_KR = ["pon", "uto", "sri", "čet", "pet", "sub", "ned"]
KAL_PATH = OUT_PATH.parent / "kalendar.json"

# Vijesti: strogi uzorci, jer ocjena po ključnim riječima hvata i komentare o tečaju, tuđe IPO-e i sl.
VIJEST_UZORCI = {
    "rezultati": re.compile(
        r"\b(q[1-4]|first|second|third|fourth|fiscal)[- ](quarter )?(results|earnings|profit|revenue|sales)"
        r"|\bquarterly (results|earnings|profit|revenue)"
        r"|\b(reports?|posts?|announces?) (record |strong |weak )?(q[1-4] |quarterly |annual |full[- ]year )?"
        r"(results|earnings|profit|revenue)"
        r"|\bearnings (beat|miss|report|results|call|surprise)"
        r"|\b(beats?|miss(es)?|tops?|exceeds?) .{0,40}(estimates|expectations|forecasts?)"
        r"|\b(raises?|cuts?|lowers?|reaffirms?|boosts?|trims?|withdraws?) .{0,30}(guidance|outlook|forecast)"
        r"|\b(profit|sales|revenue) warning|\b10-[qk]\b|annual report .{0,20}delay"
        r"|rezultat\w* poslovanja|financijsk\w* rezultat|poslovn\w* rezultat|neto dobit|dobit prije"
        r"|tromjesečj|kvartal\w* (rezultat|izvješ)|polugodiš|devetomjeseč|godišnj\w* (rezultat|izvješ)|smjernic",
        re.I),
    "dividenda": re.compile(
        r"\b(declares?|announces?|raises?|hikes?|increases?|cuts?|slashes?|suspends?|proposes?|approves?|boosts?)"
        r" .{0,25}dividend|\bdividend (hike|increase|cut|raise|suspension|payout of)|special dividend"
        r"|dividend[aeiu]\b|dividendom\b|isplat\w* dividend|glavn\w* skupštin|otkup vlastitih|dokapitalizacij",
        re.I),
    "uprava": re.compile(
        r"\b(appoints?|names?|named|hires?|taps?) .{0,40}\b(ceo|cfo|chief executive|chief financial|chairman|president)\b"
        r"|\b(ceo|cfo|chief executive|chairman)\b .{0,30}\b(steps? down|resigns?|retires?|to retire|departs?|exits?"
        r"|ousted|fired|leaves?|placed on leave|suspended|reinstated)\b"
        r"|\bnew (ceo|cfo|chief executive|chairman)\b|\b(probe|investigation) into (its )?(ceo|chief executive)"
        r"|\breinstat\w* .{0,30}(ceo|chief executive)"
        r"|novi (predsjednik|član)\w* uprave|nov\w* uprav\w|imenovan\w* .{0,30}uprav|ostavk\w* .{0,30}uprav"
        r"|uprav\w* .{0,30}ostavk|razriješ",
        re.I),
}
VIJEST_SUM = re.compile(r"\b(stocks? to buy|should you buy|buy now|is it a buy|best .{0,20}stocks|top \d+"
                        r"|\d+ (dividend|ai|growth) stocks|millionaire|could make you|prediction"
                        r"|when does|what to expect|preview|ahead of|what to watch|set to report|(is|are) (due|scheduled) to"
                        r"|earnings (date|on deck|this week)|to report (earnings|results)|results this week|earnings approach"
                        r"|(may|could|might|will) (surge|soar|jump|rise|fall|drop|rebound|crash))\b", re.I)
VIJEST_NAZIV = {"rezultati": "rezultati", "dividenda": "dividenda/kapital", "uprava": "uprava"}

RAZINA_RX = re.compile(r"^\s*([A-Za-z0-9.]+)\s*(ispod|iznad|<|>)\s*([0-9]+(?:[.,][0-9]+)?)\s*(?:€|eur)?\s*$", re.I)


# ---------- pomoćne ----------

def broj(v, d=1):
    """Hrvatski zapis broja: 1.234,5"""
    s = f"{abs(v):,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("−" if v < 0 and round(abs(v), d) != 0 else "") + s


def g(v):
    """Broj bez suvišnih nula: 3, 2,5"""
    return broj(v, 0 if float(v).is_integer() else 1)


def pct(v, d=1, predznak=True):
    return (("+" if v > 0 and predznak else "") + broj(v, d)) + " %"


def datum_hr(d):
    return f"{DANI[d.weekday()]}, {d.day}. {MJESECI[d.month - 1]} {d.year}."


def esc(s):
    return html.escape(str(s or ""), quote=False)


def tipicni_pomak(r, danas):
    """Uobičajeni dnevni pomak u % (standardna devijacija dnevnih prinosa), bez današnjeg dana.

    Vlastita ili Yahoo povijest (barem 20 dnevnih promjena): zadnjih 40 dana, pomiješano s cijelom
    godinom kad je ima. Inače mjesečna volatilnost s TradingViewa, a ako je ni nje nema (ili je
    nevjerojatna, npr. kod tek uvrštenih dionica), i kraća vlastita povijest."""
    p = HIST_DIR / f"{r['oznaka']}.json"
    rows = []
    if p.exists():
        rows = [c for d, c, *_ in json.loads(p.read_text(encoding="utf-8")).get("podaci", []) if c and d < danas]
    lr = [math.log(rows[i] / rows[i - 1]) for i in range(1, len(rows))]
    if len(lr) >= 20:
        s40 = statistics.pstdev(lr[-40:]) * 100
        if len(lr) >= 120:
            s1g = statistics.pstdev(lr[-252:]) * 100
            return math.sqrt((s40 ** 2 + s1g ** 2) / 2), "povijest"
        return s40, "povijest"
    v = r.get("volatilnost_m")
    if v and 0.3 <= v <= 15:
        return v, "TradingView"
    if len(lr) >= 5:
        return statistics.pstdev(lr) * 100, "kratka povijest"
    return 2.5, "zadano"


def prag(sigma, k, lo, hi):
    return min(max(k * sigma, lo), hi)


def init_db(con):
    con.execute(
        """CREATE TABLE IF NOT EXISTS obavijesti (
            datum TEXT NOT NULL, oznaka TEXT NOT NULL, pravilo TEXT NOT NULL, kljuc TEXT NOT NULL,
            tekst TEXT, poslano INTEGER DEFAULT 1,
            PRIMARY KEY (datum, oznaka, pravilo, kljuc)
        )"""
    )


def zadnja(con, oznaka, pravilo, kljuc=None, poslano=None):
    q = "SELECT datum, kljuc, poslano FROM obavijesti WHERE oznaka=? AND pravilo=?"
    a = [oznaka, pravilo]
    if kljuc is not None:
        q += " AND kljuc=?"
        a.append(kljuc)
    if poslano is not None:
        q += " AND poslano=?"
        a.append(poslano)
    return con.execute(q + " ORDER BY datum DESC LIMIT 1", a).fetchone()


def unutar(datum_str, danas, dana):
    return datum_str is not None and (date.fromisoformat(danas) - date.fromisoformat(datum_str)).days < dana


def prethodni_zapis(con, oznaka, danas):
    row = con.execute("SELECT datum, podaci FROM cijene WHERE oznaka=? AND datum<? ORDER BY datum DESC LIMIT 1",
                      (oznaka, danas)).fetchone()
    return json.loads(row[1]) if row else None


def razine_iz_tajne(oznake):
    out, lose = [], 0
    for i, red in enumerate(re.split(r"[\n;]", os.environ.get("OBAVIJESTI_RAZINE", "")), 1):
        if not red.strip():
            continue
        m = RAZINA_RX.match(red)
        if not m or m.group(1).upper() not in oznake:
            lose += 1
            continue
        smjer = "ispod" if m.group(2).lower() in ("ispod", "<") else "iznad"
        out.append((m.group(1).upper(), smjer, float(m.group(3).replace(",", "."))))
    if lose:
        print(f"Osobne razine: {lose} redaka nije prepoznato (očekivani oblik: ZABA ispod 20)")
    return out


# ---------- pravila ----------

def vlastiti_prosjek_volumena(con, oznaka, danas, dana=30, najmanje=10):
    """(prosječni dnevni volumen, broj dana) iz naših dnevnih zapisa prije zadanog dana."""
    v = [json.loads(p).get("volumen") for (p,) in con.execute(
        "SELECT podaci FROM cijene WHERE oznaka=? AND datum<? ORDER BY datum DESC LIMIT ?", (oznaka, danas, dana))]
    v = [x for x in v if x]
    return (statistics.mean(v), len(v)) if len(v) >= najmanje else (None, None)


def dan_isteka_opcija(d):
    """Treći petak u ožujku, lipnju, rujnu i prosincu: istječu opcije i terminski ugovori, a S&P i Nasdaq
    prilagođavaju indekse (triple witching). Promet je tada na cijeloj američkoj burzi višestruko veći."""
    return d.month in (3, 6, 9, 12) and d.weekday() == 4 and 15 <= d.day <= 21


# Mogući razlog velikog pomaka ili prometa: najvažnija vijest dana o toj dionici (redom važnosti)
RAZLOG_UZORCI = [
    ("ulazak u indeks", re.compile(
        r"\b(join(s|ing)?|added to|add(s|ed|ing)? to|enter(s|ing)?|entry|inclusion|moves? (onto|into)|addition|"
        r"removed from|drop(s|ped)? from|exit(s|ing)?)\b.{0,40}\b(S&P ?500|S&P ?400|S&P ?600|Nasdaq[- ]?100|"
        r"Dow Jones|Russell [123]000)"
        r"|\b(S&P ?500|Nasdaq[- ]?100|Dow Jones)\b.{0,30}\b(addition|entry|inclusion|join|rebalanc)", re.I)),
    ("rezultati", VIJEST_UZORCI["rezultati"]),
    ("uprava", VIJEST_UZORCI["uprava"]),
    ("analitičari", re.compile(r"\b(upgrade[sd]?|downgrade[sd]?|price target|initiat\w* coverage|"
                               r"(raises?|cuts?|lowers?) .{0,20}target)\b", re.I)),
    ("regulativa", re.compile(r"\b(approv\w*|FDA|FERC|antitrust|lawsuit|probe|investigation|DOJ|SEC|"
                              r"indict\w*|fine[sd]?|ban(s|ned)?|tariff\w*|sanction\w*)\b", re.I)),
    ("posao", re.compile(r"\b(acqui\w+|merger|takeover|buyout|to buy|deal|agreement|contract|partnership|"
                         r"stake|financing|offering|buyback)\b", re.I)),
    ("dividenda", VIJEST_UZORCI["dividenda"]),
]


def moguci_razlog(con, oznaka, sada, sati=30):
    """(vrsta, naslov, izvor, link) najvažnije vijesti o dionici u zadnjih `sati` sati ili None."""
    od = (sada - timedelta(hours=sati)).isoformat(timespec="minutes")
    rows = [(n, i, l) for n, i, l in con.execute(
        "SELECT naslov, izvor, link FROM vijesti WHERE oznaka=? AND objavljeno>=? ORDER BY objavljeno DESC",
        (oznaka, od)) if n and not VIJEST_SUM.search(n) and not n.rstrip().endswith("?")]
    for vrsta, rx in RAZLOG_UZORCI:
        for n, i, l in rows:
            if rx.search(n):
                return vrsta, n, i, l
    return None


def dodaj_razloge(con, svi, records, danas_d, sada):
    """Velikom dnevnom pomaku ili prometu dodaje mogući razlog: vijest dana i/ili dan isteka opcija."""
    po = {r["oznaka"]: r for r in records}
    istek = dan_isteka_opcija(danas_d)
    for oz, evs in svi.items():
        e = next((e for e in evs if e["pravilo"] in ("dnevni", "volumen") and e["salji"]), None)
        if not e:
            continue
        rz = moguci_razlog(con, oz, sada)
        vec = {x.get("javno", "") for x in evs if x["pravilo"] == "vijest"}
        if rz and not any(rz[1] in j for j in vec):
            vrsta, naslov, izvor, link = rz
            e["tekst"] += (f'\n↳ mogući razlog ({vrsta}): <a href="{esc(link)}">{esc(naslov)}</a>'
                           + (f" ({esc(izvor)})" if izvor else ""))
        ev = next((e for e in evs if e["pravilo"] == "volumen" and e["salji"]), None)
        if istek and ev and po.get(oz, {}).get("burza") in ("NYSE", "NASDAQ", "AMEX"):
            ev["tekst"] += ("\n↳ danas je dan isteka opcija i prilagodbe indeksa (triple witching), "
                            "kad je promet na američkoj burzi inače višestruko veći")


def dogadjaji(con, records, danas):
    """Vraća {oznaka: [događaj, ...]}. Događaj: dict(pravilo, kljuc, red, tekst, salji); salji=False se samo bilježi."""
    o = OCFG
    out = {}

    def dodaj(r, pravilo, kljuc, red, tekst, salji=True):
        out.setdefault(r["oznaka"], []).append(
            {"pravilo": pravilo, "kljuc": kljuc, "red": red, "tekst": tekst, "salji": salji})

    for r in records:
        c, chg = r.get("cijena"), r.get("promjena_1d")
        if c is None or r.get("greska"):
            continue
        oz, val = r["oznaka"], r.get("valuta") or ""
        zse = r.get("burza") == "ZSE"
        prev = prethodni_zapis(con, oz, danas)
        zastarjelo = bool(prev and prev.get("cijena") == c and prev.get("volumen") == r.get("volumen"))
        promet_danas = (r.get("volumen") or 0) * (r.get("cijena_eur") or 0)
        likvidno_danas = not zse or promet_danas >= o["zse_min_promet"]
        likvidno_inace = not zse or (r.get("promet_eur") or 0) >= o["zse_min_promet"]
        sigma, _ = tipicni_pomak(r, danas)
        r["_sigma"] = sigma
        dnevni_smjer = None

        # 1. neuobičajen dnevni pomak (uz ispravak za dan bez dividende)
        if chg is not None and not zastarjelo and likvidno_danas:
            p = prag(sigma, o["dnevni_sigma"], o["dnevni_min"], o["dnevni_max"])
            div = r.get("div_zadnja")
            ex = r.get("div_zadnja_datum") == danas and div and chg < 0
            stvarno = ((c + div) / (c / (1 + chg / 100)) - 1) * 100 if ex else chg
            smjer = "gore" if stvarno > 0 else "dolje"
            znak = "▲" if stvarno > 0 else "▼"
            if abs(stvarno) >= p:
                dnevni_smjer = smjer
                tekst = f"{znak} {pct(chg)} danas (uobičajeno ±{broj(sigma)} % dnevno)"
                if ex:
                    tekst += f"; dan bez dividende od {broj(div, 2)} {val}, bez nje {pct(stvarno)}"
                dodaj(r, "dnevni", smjer, 0, tekst)
            elif ex and abs(chg) >= p:
                dodaj(r, "dnevni", "dividenda", 2.5,
                      f"• {pct(chg)} danas, ali to je dan bez dividende ({broj(div, 2)} {val} po dionici), "
                      f"pa je stvarna promjena {pct(stvarno)}")

        # 2. tjedni pomak (postupno klizanje), samo ako nije već javljen velik dnevni pomak
        w = r.get("perf_1t")
        if w is not None and likvidno_inace:
            p = prag(sigma * math.sqrt(5), o["tjedni_sigma"], o["tjedni_min"], o["tjedni_max"])
            smjer = "gore" if w > 0 else "dolje"
            nedavni_dnevni = zadnja(con, oz, "dnevni", smjer, 1)
            if (abs(w) >= p and dnevni_smjer != smjer
                    and not unutar((zadnja(con, oz, "tjedni", smjer, 1) or [None])[0], danas, o["tjedni_pauza_dana"])
                    and not unutar((nedavni_dnevni or [None])[0], danas, o["tjedni_pauza_dana"])):
                dodaj(r, "tjedni", smjer, 1, f"{'▲' if w > 0 else '▼'} {pct(w)} u zadnjih tjedan dana "
                                             f"(uobičajeno ±{broj(sigma * math.sqrt(5))} % tjedno)")

        # 3. volumen (ako TradingView nema prosjek, npr. kod tek uvrštene dionice, računamo ga iz naših zapisa)
        vol, avg, avg_dana = r.get("volumen"), r.get("prosj_volumen_30d"), None
        if vol and not avg:
            avg, avg_dana = vlastiti_prosjek_volumena(con, oz, danas)
        if vol and avg and not zastarjelo and likvidno_danas and vol >= o["volumen_puta"] * avg:
            dodaj(r, "volumen", "", 3, f"• volumen {broj(vol / avg)}× veći od prosjeka"
                                       + (f" zadnjih {avg_dana} dana" if avg_dana else "")
                                       + (f" (promet {broj(promet_danas, 0)} €)" if zse else ""))

        # 4. novi 52-tjedni maksimum ili minimum
        if prev and not zastarjelo and likvidno_danas:
            for kljuc, polje, veci, opis in (("max", "max_52t", True, "maksimum"), ("min", "min_52t", False, "minimum")):
                a, b = r.get(polje), prev.get(polje)
                if a is None or b is None or a == b or (a > b) != veci:
                    continue
                if unutar((zadnja(con, oz, "52t", kljuc, 1) or [None])[0], danas, o["ekstrem_pauza_dana"]):
                    continue
                dodaj(r, "52t", kljuc, 2, f"• novi 52-tjedni {opis} ({broj(a, 2)} {val})")

        # 5. probijanje 200-dnevnog prosjeka (promjena dugoročnog trenda)
        sma = r.get("sma200")
        if sma and likvidno_inace:
            omjer = c / sma - 1
            stanje = "iznad" if omjer >= o["trend_pojas"] / 100 else "ispod" if omjer <= -o["trend_pojas"] / 100 else None
            zad = zadnja(con, oz, "trend")
            if stanje and (zad is None or zad[1] != stanje):
                tekst = (f"• cijena je {'probila 200-dnevni prosjek prema gore' if stanje == 'iznad' else 'pala ispod 200-dnevnog prosjeka'} "
                         f"({broj(sma, 2)} {val}): dugoročni trend se okreće "
                         f"{'prema gore' if stanje == 'iznad' else 'prema dolje'}")
                if zad is None:
                    dodaj(r, "trend", stanje, 4, tekst, salji=False)  # početno stanje, bez poruke
                else:
                    poslan = zadnja(con, oz, "trend", poslano=1)
                    dodaj(r, "trend", stanje, 4, tekst,
                          salji=not unutar(poslan[0] if poslan else None, danas, o["trend_pauza_dana"]))
    return out


def vijesti(con, oznake, danas, sada):
    if not OCFG["vijesti"]:
        return {}
    od = (sada - timedelta(hours=OCFG["vijesti_sati"])).isoformat(timespec="minutes")
    rows = con.execute("SELECT oznaka, naslov, izvor, link, objavljeno FROM vijesti WHERE objavljeno>=? "
                       "ORDER BY objavljeno DESC", (od,)).fetchall()
    out, vidjeno, n = {}, set(), 0
    for oz, naslov, izvor, link, _ in rows:
        if oz not in oznake or VIJEST_SUM.search(naslov or "") or (naslov or "").rstrip().endswith("?"):
            continue
        kat = next((k for k, rx in VIJEST_UZORCI.items() if rx.search(naslov or "")), None)
        if not kat or (oz, kat) in vidjeno:
            continue  # jedna vijest po dionici i vrsti, da se ista priča ne ponavlja iz više izvora
        kljuc = f"{kat}:" + hashlib.sha1(f"{oz}|{naslov}".encode()).hexdigest()[:16]
        nedavno = (date.fromisoformat(danas) - timedelta(days=3)).isoformat()
        if con.execute("SELECT 1 FROM obavijesti WHERE oznaka=? AND pravilo='vijest' AND (kljuc=? OR "
                       "(kljuc LIKE ? AND datum>?))", (oz, kljuc, f"{kat}:%", nedavno)).fetchone():
            continue  # ista vijest ili ista vrsta vijesti za tu dionicu u zadnja 3 dana
        vidjeno.add((oz, kat))
        n += 1
        if n > OCFG["vijesti_max"]:
            break
        t = f'📰 {VIJEST_NAZIV[kat]}: <a href="{esc(link)}">{esc(naslov)}</a>' + (f" ({esc(izvor)})" if izvor else "")
        out.setdefault(oz, []).append({"pravilo": "vijest", "kljuc": kljuc, "red": 6, "tekst": t, "salji": True,
                                       "javno": f"vijest ({VIJEST_NAZIV[kat]}): {naslov}"})
    return out


def osobne(con, records, danas, razine):
    out, stanje = {}, []
    po = {r["oznaka"]: r for r in records}
    for oz, smjer, razina in razine:
        r = po.get(oz)
        if not r or r.get("cijena_eur") is None:
            continue
        sad = r["cijena_eur"]
        prev = prethodni_zapis(con, oz, danas)
        prije = (prev or {}).get("cijena_eur")
        if prije is None and r.get("promjena_1d") is not None:
            prije = sad / (1 + r["promjena_1d"] / 100)
        preko = sad < razina if smjer == "ispod" else sad > razina
        bilo = prije is not None and (prije < razina if smjer == "ispod" else prije > razina)
        stanje.append(f"{oz}: {broj(sad, 2)} €, razina {smjer} {broj(razina, 2)} € – "
                      + ("dosegnuta" if preko else "još nije dosegnuta"))
        if preko and not bilo:
            t = f"🔔 cijena {'pala ispod' if smjer == 'ispod' else 'porasla iznad'} tvoje razine {broj(razina, 2)} €"
            out.setdefault(oz, []).append({"pravilo": "razina", "kljuc": "", "red": -1, "tekst": t, "salji": True,
                                           "osobno": True})
    return out, stanje


PODJELA_DANA = 7  # toliko dana nakon podjele dionica šute pravila koja gledaju cijenu i volumen
PODJELA_TISINA = {"dnevni", "tjedni", "volumen", "52t", "trend", "razina"}


def podjele_dogadjaji(con, svi, oznake, danas_d):
    """Nakon podjele dionica (split) TradingView neko vrijeme može uspoređivati s cijenama prije podjele, pa bi
    pravila javila lažni pad, novi minimum, prolazak ispod prosjeka 200 dana ili 10× veći volumen. Zato ta
    pravila tjedan dana šute, a jednom se javlja što se dogodilo."""
    podjele.init_db(con)
    od = (danas_d - timedelta(days=PODJELA_DANA)).isoformat()
    for oz, d, omjer, c0, c1 in con.execute(
            "SELECT oznaka, datum, omjer, cijena_prije, cijena_poslije FROM podjele "
            "WHERE oznaka IS NOT NULL AND datum>=? AND datum<=?", (od, danas_d.isoformat())).fetchall():
        if oz not in oznake:
            continue
        svi[oz] = [e for e in svi.get(oz, []) if e["pravilo"] not in PODJELA_TISINA]
        if not zadnja(con, oz, "podjela", d, poslano=1):
            m = g(omjer)
            cijene = f" ({broj(c0, 2)} → {broj(c1, 2)})" if c0 and c1 else ""
            svi[oz].append({"pravilo": "podjela", "kljuc": d, "red": -2, "salji": True, "tekst": (
                f"✂️ podjela dionica 1:{m} od {int(d[8:])}. {int(d[5:7])}. {d[:4]}.: svaka dionica postala je {m} novih, "
                f"pa je cijena jedne dionice oko {m} puta niža{cijene}. Vrijednost udjela se ne mijenja. "
                f"Spremljene cijene i prognoze su prilagođene, a pravila koja gledaju cijenu šute tjedan dana. "
                f"Ako imaš osobnu razinu za ovu dionicu, podijeli je s {m}.")})
        if not svi[oz]:
            del svi[oz]


# ---------- poruka ----------

def kalendar_podsjetnik(con, danas_lok, sve=False, dana=14):
    """Pon–čet: događaji sutra. Petak: cijeli sljedeći tjedan (vikendom nema provjere).
    Vraća (tekst odjeljka ili None, pravilo za bilježenje, događaji)."""
    if not KAL_PATH.exists():
        return None, None, []
    evs = json.loads(KAL_PATH.read_text(encoding="utf-8")).get("dogadjaji", [])
    if sve:
        od, do, naslov, pravilo = danas_lok, danas_lok + timedelta(days=dana), f"📅 Nadolazeći događaji ({dana} dana)", None
    elif danas_lok.weekday() == 4:
        od, do, naslov, pravilo = danas_lok + timedelta(days=1), danas_lok + timedelta(days=7), "📅 Sljedeći tjedan", "kalendar_tjedan"
    elif danas_lok.weekday() < 4:
        od = do = danas_lok + timedelta(days=1)
        naslov, pravilo = "📅 Sutra", "kalendar"
    else:
        return None, None, []
    izbor = [e for e in evs if od <= date.fromisoformat(e["datum"]) <= do and (sve or not con.execute(
        "SELECT 1 FROM obavijesti WHERE pravilo=? AND kljuc=?", (pravilo, e["id"])).fetchone())]
    if not izbor:
        return None, pravilo, []
    redovi = []
    for e in izbor:
        d = date.fromisoformat(e["datum"])
        dan = "" if od == do else f"{DANI_KR[d.weekday()]} {d.day}. {d.month}. · "
        tko = f'<b><a href="{OCFG["stranica"]}#/{e["oznaka"]}">{e["oznaka"]}</a></b> ' if e.get("oznaka") else ""
        redovi.append(f"• {dan}{tko}{esc(e['opis'])}{' (okvirno)' if e.get('okvirno') else ''}")
    return f"<b>{naslov}</b>\n" + "\n".join(redovi), pravilo, izbor


def poruka(records, svi, danas_d, naslov=None, dodatak=None):
    po = {r["oznaka"]: r for r in records}
    blokovi = []
    for oz, evs in svi.items():
        evs = [e for e in evs if e["salji"]]
        if not evs:
            continue
        r = po[oz]
        evs.sort(key=lambda e: e["red"])
        c_eur = r.get("cijena_eur")
        cijena = f"{broj(c_eur, 2)} €" if c_eur is not None else ""
        if r.get("valuta") and r["valuta"] != "EUR":
            cijena += f" ({broj(r['cijena'], 2)} {r['valuta']})"
        zag = (f'<b><a href="{OCFG["stranica"]}#/{oz}">{oz}</a></b> · {esc(r.get("naziv"))} · {cijena}')
        tez = min(e["red"] for e in evs)
        blokovi.append((tez, -abs(r.get("promjena_1d") or 0), zag + "\n" + "\n".join(e["tekst"] for e in evs)))
    if not blokovi and not dodatak:
        return None
    blokovi.sort(key=lambda b: (b[0], b[1]))
    glava = naslov or f"<b>Dionice – {datum_hr(danas_d)}</b>"
    dijelovi = [glava] + [b[2] for b in blokovi] + ([dodatak] if dodatak else [])
    return "\n\n".join(dijelovi) + f'\n\n<a href="{OCFG["stranica"]}">Otvori pregled</a>'


def podijeli(tekst, max_len=3800):
    dijelovi, cur = [], ""
    for blok in tekst.split("\n\n"):
        if cur and len(cur) + len(blok) + 2 > max_len:
            dijelovi.append(cur)
            cur = ""
        cur = (cur + "\n\n" + blok) if cur else blok
    return dijelovi + ([cur] if cur else [])


def telegram(metoda, token, **params):
    try:
        resp = requests.post(f"https://api.telegram.org/bot{token}/{metoda}", json=params, timeout=30)
        data = resp.json()
    except Exception as e:  # poruka greške može sadržavati URL s tokenom
        raise RuntimeError(f"Telegram nije dostupan: {str(e).replace(token, '***')}") from None
    if not data.get("ok"):
        raise RuntimeError(f"Telegram je odbio zahtjev ({metoda}): HTTP {resp.status_code} {data.get('description', '')}")
    return data.get("result")


def posalji(tekst, token, chat):
    for dio in podijeli(tekst):
        telegram("sendMessage", token, chat_id=chat, text=dio, parse_mode="HTML",
                 link_preview_options={"is_disabled": True})


def posalji_chat_id(token):
    """Bez TELEGRAM_CHAT_ID: botu se javi svima koji su mu nedavno pisali i pošalje im njihov broj razgovora."""
    chats = {}
    for u in telegram("getUpdates", token) or []:
        msg = u.get("message") or u.get("my_chat_member") or {}
        ch = msg.get("chat") or {}
        if ch.get("type") == "private":
            chats[ch["id"]] = ch
    for cid in chats:
        telegram("sendMessage", token, chat_id=cid, parse_mode="HTML",
                 text=(f"Pozdrav! Tvoj chat ID je <code>{cid}</code>\n\nUpiši ga na GitHubu kao tajnu "
                       f"<b>TELEGRAM_CHAT_ID</b> (Settings → Secrets and variables → Actions) i ponovno pokreni probu."))
    return len(chats)


# ---------- glavno ----------

def main():
    nacin = "salji" if "--salji" in sys.argv else "proba" if "--proba" in sys.argv else "pregled"
    data = json.loads(OUT_PATH.read_text(encoding="utf-8"))
    sada = datetime.fromisoformat(data["azurirano"])
    danas_d = trading_date(sada).date()
    danas = danas_d.isoformat()
    records = [r for r in data["dionice"] if r.get("oznaka")]
    oznake = {r["oznaka"] for r in records}
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat = re.sub(r"\s", "", os.environ.get("TELEGRAM_CHAT_ID", ""))

    con = sqlite3.connect(DB_PATH)
    init_db(con)
    svi = dogadjaji(con, records, danas)
    for oz, evs in vijesti(con, oznake, danas, sada).items():
        svi.setdefault(oz, []).extend(evs)
    razine = razine_iz_tajne(oznake)
    osobni, stanje_razina = osobne(con, records, danas, razine)
    for oz, evs in osobni.items():
        svi.setdefault(oz, []).extend(evs)
    podjele_dogadjaji(con, svi, oznake, danas_d)
    dodaj_razloge(con, svi, records, danas_d, sada)
    # isti događaj istog dana se ne ponavlja (npr. kad se večernje pokretanje ponovi)
    for oz in list(svi):
        svi[oz] = [e for e in svi[oz] if e.get("osobno") or not con.execute(
            "SELECT 1 FROM obavijesti WHERE datum=? AND oznaka=? AND pravilo=? AND kljuc=?",
            (danas, oz, e["pravilo"], e["kljuc"])).fetchone()]
        if not svi[oz]:
            del svi[oz]

    # javni zapisnik: pragovi i događaji bez osobnih razina
    print(f"Obavijesti za {danas} ({nacin}):")
    for r in records:
        if r.get("_sigma") is not None:
            s = r["_sigma"]
            print(f"  {r['oznaka']:6} uobičajeno ±{s:.1f} % dnevno → prag dnevno "
                  f"{prag(s, OCFG['dnevni_sigma'], OCFG['dnevni_min'], OCFG['dnevni_max']):.1f} %, tjedno "
                  f"{prag(s * math.sqrt(5), OCFG['tjedni_sigma'], OCFG['tjedni_min'], OCFG['tjedni_max']):.1f} %")
    for oz, evs in svi.items():
        for e in evs:
            if e.get("osobno"):
                continue
            oznaka = "" if e["salji"] else " [bez poruke: početno stanje ili pauza]"
            print(f"  → {oz}: {e.get('javno') or re.sub('<[^>]+>', '', e['tekst'])}{oznaka}")
    if razine:
        print(f"  osobne razine: {len(razine)} postavljeno (detalji se ne ispisuju)")

    danas_lok = sada.astimezone(ZoneInfo("Europe/Zagreb")).date()
    kal_txt, kal_pravilo, kal_evs = kalendar_podsjetnik(con, danas_lok)
    for e in kal_evs:
        print(f"  📅 {e['datum']} {e.get('oznaka') or '—'}: {e['opis']}")
    tekst = poruka(records, svi, danas_d, dodatak=kal_txt)

    if nacin == "proba":
        if not token:
            sys.exit("Nema tajne TELEGRAM_TOKEN.")
        if not chat:
            n = posalji_chat_id(token)
            if n:
                print(f"Chat ID poslan u {n} razgovora. Upiši ga kao tajnu TELEGRAM_CHAT_ID i pokreni probu ponovno.")
                return
            sys.exit("Nema tajne TELEGRAM_CHAT_ID, a botu nitko nije pisao u zadnja 24 sata. "
                     "Otvori bota u Telegramu, pritisni Start i pokreni probu ponovno.")
        o = OCFG
        uvod = ("<b>Probna poruka: obavijesti rade ✅</b>\n\n"
                "Javljat ću ti se navečer nakon zatvaranja burzi, samo kad se nešto značajno dogodi:\n"
                f"• dnevni pomak veći od {g(o['dnevni_sigma'])}× uobičajenog za tu dionicu "
                f"(barem {g(o['dnevni_min'])} %; {g(o['dnevni_max'])} % i više javljam uvijek)\n"
                f"• tjedni pomak veći od {g(o['tjedni_sigma'])}× uobičajenog "
                f"(barem {g(o['tjedni_min'])} %; {g(o['tjedni_max'])} % i više javljam uvijek)\n"
                "• probijanje 200-dnevnog prosjeka (promjena dugoročnog trenda)\n"
                "• novi 52-tjedni maksimum ili minimum\n"
                f"• volumen barem {g(o['volumen_puta'])}× veći od prosjeka\n"
                "• važne vijesti: rezultati, dividende, promjene uprave\n"
                f"• ZSE: samo uz promet od barem {broj(o['zse_min_promet'], 0)} €\n"
                "• kalendar: podsjetnik večer prije događaja, a petkom pregled cijelog sljedećeg tjedna")
        if stanje_razina:
            uvod += "\n\n<b>Tvoje razine</b>\n" + "\n".join(esc(s) for s in stanje_razina)
        primjer = poruka(records, svi, danas_d, dodatak=kalendar_podsjetnik(con, danas_lok, sve=True)[0],
                         naslov=f"<b>Ovako bi izgledala poruka za {danas_d.day}. {MJESECI[danas_d.month - 1]} {danas_d.year}.</b>")
        posalji(uvod + "\n\n" + (primjer or "Danas nema značajnih promjena."), token, chat)
        print("Probna poruka poslana.")
        return

    if nacin == "pregled":
        print("Pregled: ništa nije poslano ni zabilježeno.")
        return

    # --salji: pošalji, pa zabilježi (osobne razine se ne bilježe u javnu bazu)
    if not token or not chat:
        print("Nema tajni TELEGRAM_TOKEN i TELEGRAM_CHAT_ID, pa se ništa ne šalje.")
        return
    if tekst:
        posalji(tekst, token, chat)
        print("Poruka poslana.")
    else:
        print("Nema značajnih promjena, poruka se ne šalje.")
    for oz, evs in svi.items():
        for e in evs:
            if e.get("osobno"):
                continue
            con.execute("INSERT OR REPLACE INTO obavijesti VALUES (?,?,?,?,?,?)",
                        (danas, oz, e["pravilo"], e["kljuc"], e.get("javno") or re.sub("<[^>]+>", "", e["tekst"]),
                         1 if e["salji"] else 0))
    for e in kal_evs:
        con.execute("INSERT OR REPLACE INTO obavijesti VALUES (?,?,?,?,?,?)",
                    (danas, e.get("oznaka") or "-", kal_pravilo, e["id"], f"{e['datum']}: {e['opis']}", 1))
    con.commit()
    con.close()


if __name__ == "__main__":
    main()
