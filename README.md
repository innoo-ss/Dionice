# Agent dionice

Svaki radni dan automatski prikuplja cijene i pokazatelje praćenih dionica (Zagrebačka burza i strane burze), rangira ih i skuplja najvažnije vijesti o kompanijama.

- **Web stranica:** https://innoo-ss.github.io/Dionice/
- **Popis dionica:** `config.json` (dodaj/ukloni dionicu i pojmove za vijesti)
- **Baza:** `data/dionice.db` (SQLite, tablice `cijene` i `vijesti`, cijela povijest)
- **Skripte:** `scripts/fetch_prices.py` (cijene), `scripts/fetch_news.py` (vijesti), `scripts/prognoza.py` (prognoze), `scripts/obavijesti.py` (Telegram obavijesti), `scripts/podjele.py` (podjele dionica)
- **Raspored:** `.github/workflows/dnevno.yml` (pon–pet navečer + jutarnje dopunjavanje); ručno pokretanje: Actions → Dnevno ažuriranje → Run workflow. Ručno pokretanje radnim danom od 8:30 po našem vremenu do 12:00 UTC ne mijenja cijene: podaci bi se upisali pod jučerašnji datum, a europske burze već trguju

**Obavijesti na Telegram** (`scripts/obavijesti.py`, pravila u `config.json` pod `obavijesti`): nakon večernjeg ažuriranja stiže jedna poruka, samo kad se dogodi nešto značajno (neuobičajen dnevni ili tjedni pomak u odnosu na uobičajeno kretanje dionice, probijanje 200-dnevnog prosjeka, novi 52-tjedni maksimum ili minimum, skok volumena, važna vijest). Potrebne tajne: `TELEGRAM_TOKEN` i `TELEGRAM_CHAT_ID`; po želji `OBAVIJESTI_RAZINE` (osobne razine cijena u eurima, npr. `ZABA ispod 20`, jedna po retku). Proba: Actions → Proba obavijesti → Run workflow.

Uz velik dnevni pomak ili promet obavijest dodaje **mogući razlog**: najvažniju vijest dana o toj dionici (redom: ulazak u indeks, rezultati, uprava, analitičari, regulativa, poslovi, dividenda) i napomenu kad je dan isteka opcija i prilagodbe indeksa (treći petak u ožujku, lipnju, rujnu i prosincu). Ako TradingView nema prosjek volumena (tek uvrštene dionice), računa se iz naših dnevnih zapisa (barem 10 dana).

Uz svaku dionicu u poruci stoji i **kratak opis kretanja**: cijene zadnjih 5 dana trgovanja (u eurima, s datumima) i trend riječima: niz rasta ili pada, tjedan, mjesec i 3 mjeseca, položaj prema prosjecima 50 i 200 dana, udaljenost od godišnjeg vrha i usporedba s tržištem.

**Upozorenje o podacima:** kad dionica 2 dana trgovanja zaredom nema svježih podataka (TradingView je ne vraća ili ponavlja staru cijenu), stiže jedno upozorenje, a kad se podaci vrate, jedna obavijest. Blagdani se prepoznaju po tome što se toga dana nije promijenio ni indeks burze, pa se ne broje. Prag je `podaci_dana` u `config.json` pod `obavijesti`.

**Podjele dionica** (`scripts/podjele.py`, `config.json` pod `podjele`): kad se dionica podijeli (npr. 1:10), sve spremljene cijene, prognoze i sastav prosjeka ZSE-a prije toga dana preračunaju se na nove dionice, pa nema lažnog pada od 90 %. Ako prvi dan trgovanja nije upisan, agent ga prepozna sam po padu cijene za omjer podjele. Telegram tada jednom javi podjelu, a pravila koja gledaju cijenu i volumen te dionice šute tjedan dana. Ni upisani datum ne pokreće podjelu dok je cijena ne potvrdi. TradingView zna danima nakon podjele davati prosjeke, godišnji raspon, prinose, EPS, dividendu, ciljnu cijenu i P/E izračunate iz podataka prije podjele; agent ih tada sam preračuna (do 90 dana nakon podjele), i za dionice u prosjeku ZSE-a. RSI i tehnička preporuka tada se ne prikazuju jer se ne mogu preračunati.

**Kvaliteta zarade** (stranica dionice): pretvara li se dobit u novac. *Dobit u novcu* = novac iz poslovanja / neto dobit (ispod 0,8× dio dobiti postoji samo u knjigama), *slobodni novac / dobit* (nisko kad tvrtka gotovo sav novac ulaže), *operativna / neto marža* (neto osjetno viša znači dobit izvan poslovanja, npr. rast vrijednosti udjela) i *naplata potraživanja* (koliko dana kupci plaćaju, uspoređeno s istim tromjesečjem prošle godine). Strane dionice s Yahooa (tromjesečni izvještaji), domaće s TradingViewa; za banke se ne računa. Samo za prikaz, ne ulazi u prognozu.

**Nestanak dionice s TradingViewa:** ako TradingView prestane vraćati dionicu, dohvat je potraži po oznaci i nazivu, u zapisu ispiše kandidate i, ako je novi simbol jednoznačan, privremeno ga koristi (tada ažuriraj `tv` u `config.json`).

**Kalendar događaja** (`scripts/kalendar.py` → `docs/data/kalendar.json`): objave rezultata i nadolazeći dani bez dividende s TradingViewa, ručno upisani događaji i sjednice ECB-a i Feda (`config.json` pod `kalendar`) te prve provjere prognoza. Prikazuje se na stranici, a Telegram podsjeća večer prije (petkom za cijeli sljedeći tjedan).

Za rangiranje vijesti pomoću Claudea dodaj tajnu `ANTHROPIC_API_KEY` (Settings → Secrets and variables → Actions). Bez nje se vijesti rangiraju po ključnim riječima.

Ovo nije investicijski savjet.
