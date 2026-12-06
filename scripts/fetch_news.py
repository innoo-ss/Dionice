"""Dnevno prikupljanje i rangiranje vijesti o praćenim kompanijama.

Izvori: Google News RSS (hrvatski i engleski), koji skuplja vijesti iz javnih medija.
Rangiranje: ako postoji tajna ANTHROPIC_API_KEY, Claude procjenjuje važnost svake vijesti
za buduće kretanje cijene; inače se koristi jednostavno bodovanje po ključnim riječima.
"""
import html
import json
import os
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote_plus

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
DB_PATH = ROOT / "data" / "dionice.db"
OUT_PATH = ROOT / "docs" / "data" / "news.json"
NCFG = CONFIG["vijesti"]

LOCALES = {
    "hr": "hl=hr&gl=HR&ceid=HR:hr",
    "en": "hl=en-US&gl=US&ceid=US:en",
}


def google_news(query, lang):
    url = f"https://news.google.com/rss/search?q={quote_plus(query + ' when:2d')}&{LOCALES[lang]}"
    for pokusaj in range(4):
        time.sleep(1.5 + pokusaj * 10)
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (dionice-agent)"}, timeout=30)
        if r.status_code != 429:
            break
    r.raise_for_status()
    root = ET.fromstring(r.content)
    items = []
    for it in root.iter("item"):
        title = html.unescape(it.findtext("title") or "").strip()
        src_el = it.find("source")
        source = src_el.text.strip() if src_el is not None and src_el.text else ""
        if source and title.endswith(" - " + source):
            title = title[: -len(source) - 3]
        try:
            pub = parsedate_to_datetime(it.findtext("pubDate"))
        except Exception:
            continue
        items.append({
            "naslov": title,
            "izvor": source,
            "link": it.findtext("link"),
            "objavljeno": pub.astimezone(timezone.utc).isoformat(timespec="minutes"),
            "jezik": lang,
        })
    return items[: NCFG["max_po_upitu"]]


def norm(title):
    return re.sub(r"[^a-z0-9čćžšđ ]", "", title.lower())[:80]


def collect():
    cutoff = datetime.now(timezone.utc) - timedelta(hours=NCFG["max_starost_sati"])
    seen, out = set(), []
    for s in CONFIG["dionice"]:
        iskljuci = [x.lower() for x in s["vijesti"].get("iskljuci", [])]
        for lang, queries in s["vijesti"].items():
            if lang == "iskljuci":
                continue
            for q in queries:
                try:
                    items = google_news(q, lang)
                except Exception as e:
                    print(f"Greška za upit '{q}': {e}", file=sys.stderr)
                    continue
                for it in items:
                    if datetime.fromisoformat(it["objavljeno"]) < cutoff:
                        continue
                    if any(x in it["naslov"].lower() for x in iskljuci):
                        continue  # vijest o drugoj tvrtki sličnog imena
                    key = norm(it["naslov"])
                    if key in seen:
                        continue
                    seen.add(key)
                    it["oznaka"] = s["oznaka"]
                    it["kompanija"] = s["naziv"]
                    out.append(it)
    return out


# ---------- Rangiranje: Claude ----------

def rank_with_claude(items):
    import anthropic
    from pydantic import BaseModel

    class Ocjena(BaseModel):
        id: int
        relevantno: bool
        vaznost: int  # 1-10
        smjer: str  # "pozitivno" | "negativno" | "neutralno"
        kategorija: str
        sazetak: str  # jedna rečenica na hrvatskom: što se dogodilo i zašto može utjecati na cijenu

    class Rezultat(BaseModel):
        ocjene: list[Ocjena]

    lista = "\n".join(
        f"[{i}] ({it['kompanija']}, {it['oznaka']}) {it['naslov']} | izvor: {it['izvor']} | {it['objavljeno']}"
        for i, it in enumerate(items)
    )
    prompt = f"""Ti si analitičar dionica. Ispod su naslovi vijesti iz zadnjih dana o kompanijama čije dionice pratimo.
Za SVAKU vijest vrati ocjenu:
- relevantno: false ako vijest nije stvarno o toj kompaniji (npr. isto ime, sport, oglas) ili nema veze s poslovanjem.
- vaznost: 1-10, koliko vijest može utjecati na buduću cijenu dionice. 9-10: rezultati poslovanja koji odstupaju od očekivanja, preuzimanja, velike regulatorne ili sudske odluke, promjena uprave, dokapitalizacija, dividenda, smjernice. 6-8: veliki ugovori, nove proizvodne linije, analitičarske preporuke, makro/sektorske vijesti s jasnim utjecajem. 3-5: umjereno relevantne poslovne vijesti. 1-2: rutinske ili PR vijesti.
- smjer: "pozitivno", "negativno" ili "neutralno" za cijenu dionice.
- kategorija: kratko, npr. "Rezultati", "Akvizicija", "Ugovor", "Regulativa", "Uprava", "Dividenda", "Tržište", "Proizvod", "Analitičari", "Ostalo".
- sazetak: jedna kratka rečenica na hrvatskom što se dogodilo i zašto je to bitno za dionicu.
Ako više naslova govori o istom događaju, sve ih ocijeni, ali samo najinformativniji neka ima punu važnost, ostali neka imaju važnost umanjenu za 3.

Vijesti:
{lista}"""
    client = anthropic.Anthropic()
    resp = client.messages.parse(
        model=NCFG["claude_model"],
        max_tokens=16000,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": prompt}],
        output_format=Rezultat,
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise RuntimeError(f"Claude nije vratio ocjene (stop_reason={resp.stop_reason})")
    by_id = {o.id: o for o in resp.parsed_output.ocjene}
    out = []
    for i, it in enumerate(items):
        o = by_id.get(i)
        if o is None or not o.relevantno:
            continue
        it.update(vaznost=max(1, min(10, o.vaznost)), smjer=o.smjer, kategorija=o.kategorija,
                  sazetak=o.sazetak, ocijenio="Claude")
        out.append(it)
    return out


# ---------- Rangiranje: ključne riječi (rezerva) ----------

KEYWORDS = [
    ("Rezultati", 9, r"rezultat|dobit|gubitak|prihod|earnings|revenue|profit|loss|guidance|smjernic|quarter|kvartal|tromjeseč"),
    ("Akvizicija", 9, r"preuzim|akvizic|spajanj|acquisi|merger|takeover|buyout"),
    ("Kapital/dividenda", 8, r"dividend|dokapital|ipo|split|buyback|otkup dionic|share offering"),
    ("Regulativa/sud", 8, r"istrag|tužb|kazn|lawsuit|probe|investigation|sec |antitrust|regulat|sankcij|tariff|carin"),
    ("Uprava", 7, r"uprav|ceo|direktor|predsjednik uprave|resign|ostavk|imenovan"),
    ("Ugovor", 6, r"ugovor|narudžb|contract|deal|order|partnership|partnerstv|investic"),
    ("Analitičari", 6, r"upgrade|downgrade|price target|ciljana cijena|preporuk|rating|analyst"),
    ("Proizvod", 5, r"chip|gpu|model|launch|proizvod|tvornic|plant|lng"),
]
NEG = r"pad|gubit|tužb|kazn|istrag|ostavk|downgrade|loss|fall|drop|cut|probe|lawsuit|plunge|slump|miss"
POS = r"rast|dobit|rekord|ugovor|upgrade|beat|surge|jump|rise|record|win|raste"


def rank_with_keywords(items):
    for it in items:
        t = it["naslov"].lower()
        score = 3
        cat = "Ostalo"
        for name, w, pat in KEYWORDS:
            if re.search(pat, t) and w > score:
                score, cat = w, name
        neg, pos = bool(re.search(NEG, t)), bool(re.search(POS, t))
        it.update(vaznost=score, smjer="negativno" if neg and not pos else "pozitivno" if pos and not neg else "neutralno",
                  kategorija=cat, sazetak="", ocijenio="ključne riječi")
    return items


def main():
    items = collect()
    print(f"Prikupljeno {len(items)} vijesti")
    ranked = None
    if items and os.environ.get("ANTHROPIC_API_KEY"):
        try:
            ranked = rank_with_claude(items)
            print(f"Claude ocijenio: {len(ranked)} relevantnih vijesti")
        except Exception as e:
            print(f"Claude rangiranje nije uspjelo ({e}); koristim ključne riječi", file=sys.stderr)
    if ranked is None:
        ranked = rank_with_keywords(items)

    ranked.sort(key=lambda x: (x["vaznost"], x["objavljeno"]), reverse=True)

    now = datetime.now(timezone.utc)
    con = sqlite3.connect(DB_PATH)
    con.execute(
        """CREATE TABLE IF NOT EXISTS vijesti (
            datum TEXT, oznaka TEXT, naslov TEXT, izvor TEXT, link TEXT, objavljeno TEXT,
            vaznost INTEGER, smjer TEXT, kategorija TEXT, sazetak TEXT, ocijenio TEXT,
            PRIMARY KEY (oznaka, naslov)
        )"""
    )
    for it in ranked:
        con.execute(
            "INSERT OR IGNORE INTO vijesti VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (now.strftime("%Y-%m-%d"), it["oznaka"], it["naslov"], it["izvor"], it["link"], it["objavljeno"],
             it["vaznost"], it["smjer"], it["kategorija"], it["sazetak"], it["ocijenio"]),
        )
    con.commit()
    con.close()

    OUT_PATH.write_text(
        json.dumps({"azurirano": now.isoformat(timespec="minutes"), "vijesti": ranked}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    print(f"Spremljeno {len(ranked)} vijesti u {OUT_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
