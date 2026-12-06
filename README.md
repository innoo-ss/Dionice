# Agent dionice

Svaki radni dan automatski prikuplja cijene i pokazatelje praćenih dionica (Zagrebačka burza i strane burze), rangira ih i skuplja najvažnije vijesti o kompanijama.

- **Web stranica:** https://innoo-ss.github.io/dionice/
- **Popis dionica:** `config.json` (dodaj/ukloni dionicu i pojmove za vijesti)
- **Baza:** `data/dionice.db` (SQLite, tablice `cijene` i `vijesti`, cijela povijest)
- **Skripte:** `scripts/fetch_prices.py` (cijene), `scripts/fetch_news.py` (vijesti)
- **Raspored:** `.github/workflows/dnevno.yml` (pon–pet navečer + jutarnje dopunjavanje); ručno pokretanje: Actions → Dnevno ažuriranje → Run workflow

Za rangiranje vijesti pomoću Claudea dodaj tajnu `ANTHROPIC_API_KEY` (Settings → Secrets and variables → Actions). Bez nje se vijesti rangiraju po ključnim riječima.

Ovo nije investicijski savjet.
