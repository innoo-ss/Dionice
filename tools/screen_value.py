"""Pretraga dionica s ocjenom vrijednosti > 90 u odnosu na trenutno praćene."""
import copy, json, sys
sys.path.insert(0, "scripts")
import requests
import fetch_prices as f

cur = json.load(open("docs/data/latest.json"))["dionice"]
tec = dict(f.fx_rates(), EUR=1.0)
fields = list(f.TV_FIELDS) + ["description", "country", "exchange"]
body = {"filter": [{"left": "market_cap_basic", "operation": "greater", "right": 10e9},
                   {"left": "type", "operation": "equal", "right": "stock"},
                   {"left": "is_primary", "operation": "equal", "right": True}],
        "columns": fields, "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"}, "range": [0, 1500]}
r = requests.post("https://scanner.tradingview.com/global/scan", json=body, headers=f.HEADERS, timeout=90)
r.raise_for_status()
rows = r.json()["data"]
print("kandidata:", len(rows))
have = {s["oznaka"] for s in cur}
out = []
for row in rows:
    d = dict(zip(fields, row["d"]))
    if d.get("currency") not in tec or row["s"].split(":")[1] in have:
        continue
    rec = {f.TV_FIELDS[k]: f.clean(d[k]) for k in f.TV_FIELDS}
    if rec.get("cijena") is None:
        continue
    val, fval = rec.get("valuta"), rec.get("valuta_fundamenta") or rec.get("valuta")
    rec["valuta_fundamenta_izvorna"] = fval
    if fval != val and fval in tec and val in tec:
        for key in ("trzisna_kap", "eps", "eps_razrijedjeni"):
            if rec.get(key) is not None:
                rec[key] = rec[key] / tec[fval] * tec[val]
    f.value_inputs(rec, tec)
    pool = [copy.deepcopy(s) for s in cur] + [rec]
    f.rank_value(pool)
    sc = pool[-1]["ocjena_vrijednosti"]
    if sc is not None and sc > 70:
        out.append((sc, row["s"], d["description"], d["country"], rec, pool[-1]["vrijednost_skupine"]))
out.sort(key=lambda x: -x[0])
print("s ocjenom > 70:", len(out))
for sc, s, name, country, rec, sk in out[:80]:
    print(f"{sc:5.1f} {s:20} {name[:32]:32} {country[:14]:14} cap={rec['trzisna_kap']/1e9:7.0f} {rec['valuta']} PE={rec.get('pe') or 0:6.1f} fPE={rec.get('fwd_pe') or 0:6.1f} rev={rec.get('rast_prihoda') or 0:6.1f} nm={rec.get('neto_marza') or 0:5.1f} roe={rec.get('roe') or 0:6.1f} de={rec.get('dug_kapital') or 0:5.2f} pot={rec.get('potencijal') or 0:5.1f} n={rec.get('broj_analiticara')} mom1g={rec.get('perf_1g') or 0:6.1f} {sk}")
