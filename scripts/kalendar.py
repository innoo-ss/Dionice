"""Kalendar događaja za praćene dionice.

Izvori:
  * objave rezultata i nadolazeći dani bez dividende s TradingViewa (docs/data/latest.json)
  * ručno upisani događaji i sjednice središnjih banaka (config.json → "kalendar")
  * prve provjere naših službenih prognoza (baza, tablica prognoze)

Rezultat je docs/data/kalendar.json, koji čitaju stranica i Telegram obavijesti.
Na prognozu ne utječe; služi kao informacija i podsjetnik.
"""
import hashlib
import json
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fetch_prices import CONFIG, DB_PATH, OUT_PATH, ROOT

KAL_PATH = ROOT / "docs" / "data" / "kalendar.json"
DANA_NAPRIJED = 120
OKVIRNO_NAKON_DANA = 45  # udaljeniji datumi rezultata s TradingViewa često su procjena
HORIZONT_NAZIV = {"1m": "1 mjesec", "3m": "3 mjeseca", "6m": "6 mjeseci", "1g": "1 godinu"}
RED_VRSTE = {"kamate": 0, "rezultati": 1, "dividenda": 2, "indeks": 3, "dionice": 4, "provjera": 5}


def lokalni_datum(iso):
    return datetime.fromisoformat(iso).astimezone(ZoneInfo("Europe/Zagreb")).date()


def broj(v, d=2):
    return f"{v:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def dogadjaji(danas):
    data = json.loads(OUT_PATH.read_text(encoding="utf-8"))
    nazivi = {s["oznaka"]: s["naziv"] for s in CONFIG["dionice"]}
    do = danas + timedelta(days=DANA_NAPRIJED)
    out = []

    def dodaj(datum, oznaka, vrsta, opis, izvor, okvirno=False):
        d = date.fromisoformat(datum)
        if danas <= d <= do:
            out.append({"datum": datum, "oznaka": oznaka, "naziv": nazivi.get(oznaka) if oznaka else None,
                        "vrsta": vrsta, "opis": opis, "izvor": izvor, "okvirno": okvirno})

    for r in data["dionice"]:
        oz = r.get("oznaka")
        if r.get("sljedeci_rezultati"):
            d = r["sljedeci_rezultati"]
            okv = r.get("burza") == "ZSE" or (date.fromisoformat(d) - danas).days > OKVIRNO_NAKON_DANA
            dodaj(d, oz, "rezultati", "Objava rezultata", "TradingView", okv)
        if r.get("div_sljedeca_datum"):
            iznos = r.get("div_sljedeca_iznos")
            opis = "Dan bez dividende" + (f" ({broj(iznos)} {r.get('valuta', '')})" if iznos else "")
            dodaj(r["div_sljedeca_datum"], oz, "dividenda",
                  opis + ": tko želi ovu dividendu, dionicu mora imati prije tog dana", "TradingView")

        pod = r.get("podjela") or {}
        if pod.get("status") == "najavljena" and pod.get("datum"):
            m = f"{pod['omjer']:g}"
            dodaj(pod["datum"], oz, "dionice", f"Podjela dionica 1:{m}: prvi dan trgovanja podijeljenim dionicama. "
                  f"Cijena jedne dionice bit će oko {m} puta niža, a vrijednost udjela ostaje ista", "glavna skupština")

    for e in CONFIG.get("kalendar", {}).get("dogadjaji", []):
        dodaj(e["datum"], e.get("oznaka"), e.get("vrsta", "dogadjaj"), e["opis"], e.get("izvor", ""),
              e.get("okvirno", False))

    # prva provjera naših službenih prognoza za svaki horizont
    if DB_PATH.exists():
        con = sqlite3.connect(DB_PATH)
        try:
            for h, naziv in HORIZONT_NAZIV.items():
                dospjelo = con.execute("SELECT 1 FROM prognoze WHERE sluzbena=1 AND horizont=? AND cilj_datum<=?",
                                       (h, danas.isoformat())).fetchone()
                prvi = con.execute("SELECT MIN(cilj_datum) FROM prognoze WHERE sluzbena=1 AND horizont=?",
                                   (h,)).fetchone()[0]
                if prvi and not dospjelo:
                    dodaj(prvi, None, "provjera",
                          f"Prva provjera naših prognoza za {naziv} (rezultat na kartici Prognoza nakon "
                          f"prvog sljedećeg ažuriranja)", "ova stranica")
        except sqlite3.OperationalError:
            pass
        finally:
            con.close()

    vidjeno, jedinstveni = set(), []
    for e in sorted(out, key=lambda e: (e["datum"], RED_VRSTE.get(e["vrsta"], 9), e["oznaka"] or "")):
        k = (e["datum"], e["oznaka"], e["opis"])
        if k in vidjeno:
            continue
        vidjeno.add(k)
        e["id"] = hashlib.sha1("|".join(str(x) for x in k).encode()).hexdigest()[:12]
        jedinstveni.append(e)
    return jedinstveni


def main():
    data = json.loads(OUT_PATH.read_text(encoding="utf-8"))
    danas = lokalni_datum(data["azurirano"])
    evs = dogadjaji(danas)
    KAL_PATH.write_text(json.dumps({"azurirano": data["azurirano"], "danas": danas.isoformat(), "dogadjaji": evs},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Kalendar: {len(evs)} događaja od {danas} do {danas + timedelta(days=DANA_NAPRIJED)}")
    for e in evs[:15]:
        print(f"  {e['datum']} {e['oznaka'] or '—':6} {e['opis']}{' (okvirno)' if e['okvirno'] else ''}")


if __name__ == "__main__":
    main()
