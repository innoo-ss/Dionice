import json, re, requests, sys
H={"User-Agent":"Mozilla/5.0"}
print("=== yfinance ZSE probe")
import yfinance as yf
for s in ["KOEI.ZA","PODR.ZA","KOEI-R-A.ZA","ADRS2.ZA","PODR.ZG"]:
    try:
        h=yf.Ticker(s).history(period="1mo"); print(s, len(h))
    except Exception as e: print(s,"ERR",e)
print("=== stooq probe")
for s in ["koei.hr","podr.hr","nvda.us"]:
    try:
        r=requests.get(f"https://stooq.com/q/d/l/?s={s}&i=d",headers=H,timeout=20); print(s,r.status_code,r.text[:120].replace("\n"," | "))
    except Exception as e: print(s,"ERR",e)
print("=== zse.hr page probe")
try:
    r=requests.get("https://zse.hr/hr/papir/310?isin=HRKOEIRA0009",headers=H,timeout=20)
    print(r.status_code,len(r.text))
    for m in sorted(set(re.findall(r'(?:href|src)="([^"]*(?:xls|csv|export|history|povijes|download)[^"]*)"',r.text,re.I)))[:20]: print("link",m)
except Exception as e: print("ERR",e)

print("=== screen")
cols=["name","description","exchange","close","currency","market_cap_basic","Perf.W","Perf.1M","Perf.3M","Perf.6M","Perf.Y","SMA50","SMA200","type","country"]
body={"filter":[{"left":"market_cap_basic","operation":"greater","right":15e9},{"left":"type","operation":"equal","right":"stock"},
      {"left":"is_primary","operation":"equal","right":True}],
      "columns":cols,"sort":{"sortBy":"Perf.6M","sortOrder":"desc"},"range":[0,400],"options":{"lang":"en"}}
r=requests.post("https://scanner.tradingview.com/global/scan",json=body,headers=H,timeout=60)
print(r.status_code, r.text[:200] if r.status_code!=200 else "")
rows=[dict(zip(cols,x["d"]),s=x["s"]) for x in r.json().get("data",[])]
print("rows",len(rows))
json.dump(rows,open("screen.json","w"))
# scoring vs current tracked
cur=json.load(open("docs/data/latest.json"))["dionice"]
keys={"perf_1t":"Perf.W","perf_1m":"Perf.1M","perf_3m":"Perf.3M","perf_6m":"Perf.6M","perf_1g":"Perf.Y"}
w={"perf_1t":.1,"perf_1m":.2,"perf_3m":.25,"perf_6m":.2,"perf_1g":.15,"trend":.1}
def trend(c,a,b):
    if None in (c,a,b): return None
    return ((c>a)+(c>b)+(a>b))/3*100
def score(cand):
    pool=[{k:s.get(k) for k in w} for s in cur]
    for p,s in zip(pool,cur): p["trend"]=trend(s.get("cijena"),s.get("sma50"),s.get("sma200"))
    me={k:cand.get(v) for k,v in keys.items()}; me["trend"]=trend(cand["close"],cand["SMA50"],cand["SMA200"])
    pool.append(me); num=den=0
    for k,wt in w.items():
        vals=[p[k] for p in pool if p[k] is not None]
        if me[k] is None or len(vals)<2: continue
        below=sum(v<me[k] for v in vals); eq=sum(v==me[k] for v in vals)
        num+=wt*(below+(eq-1)/2)/(len(vals)-1)*100; den+=wt
    return num/den if den else 0
for c in rows: c["score"]=score(c)
good=[c for c in rows if c["score"]>95 and all(c.get(k) is not None for k in ["Perf.1M","Perf.3M","Perf.6M","Perf.Y"]) and c["close"] and c["close"]>c["SMA50"]>c["SMA200"]]
good.sort(key=lambda c:(-c["score"], -(c["Perf.Y"] or 0)))
for c in good[:60]:
    print(f'{c["score"]:.1f} {c["s"]:<18} {c["description"][:30]:<30} {c["country"]} cap={c["market_cap_basic"]/1e9:.0f}B 1M={c["Perf.1M"]:.1f} 3M={c["Perf.3M"]:.1f} 6M={c["Perf.6M"]:.1f} 1Y={c["Perf.Y"]:.1f}')
