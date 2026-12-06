import re, requests
H={"User-Agent":"Mozilla/5.0"}
for u in ["https://zse.hr/hr/papir/310?isin=HRKOEIRA0009&tab=security_history",
          "https://zse.hr/hr/papir/310?isin=HRKOEIRA0009&tab=security_history&date_from=2025-12-01&date_to=2026-12-05"]:
    r=requests.get(u,headers=H,timeout=30); t=r.text
    print("URL",u,r.status_code,len(t))
    i=t.find("security_history"); 
    for m in re.finditer(r'<table[\s\S]{0,3000}?</table>', t):
        s=m.group(0)
        if re.search(r'\d{2}\.\d{2}\.\d{4}', s): print("TABLE", re.sub(r'\s+',' ',s)[:1500]); break
    for m in sorted(set(re.findall(r'(?:action|href|data-[a-z-]+)="([^"]*(?:history|xls|csv|date)[^"]*)"',t,re.I)))[:15]: print("ATTR",m)
    for m in sorted(set(re.findall(r'name="([^"]*date[^"]*)"',t,re.I))): print("INPUT",m)
    for m in re.findall(r'(rest\.zse\.hr[^"\'\s]{0,40})',t)[:3]: print("REST-REF", m[:30])
