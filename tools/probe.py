import json, requests
H={"User-Agent":"Mozilla/5.0"}
cfg=json.load(open("config.json"))
T=[d["tv"] for d in cfg["dionice"]]
cols=["price_earnings_ttm","price_book_ratio","price_sales_current","price_revenue_ttm","price_earnings_forward_fy","price_sales_forward_fy",
 "earnings_per_share_forecast_next_fy","earnings_per_share_diluted_ttm","revenue_forecast_next_fy","total_revenue_ttm",
 "total_revenue_yoy_growth_ttm","earnings_per_share_diluted_yoy_growth_ttm","net_income_yoy_growth_ttm",
 "net_margin_ttm","gross_margin_ttm","operating_margin_ttm","return_on_equity_fq","return_on_equity","return_on_assets_fq",
 "debt_to_equity_fq","debt_to_equity","current_ratio_fq","free_cash_flow_margin_ttm","enterprise_value_ebitda_ttm",
 "price_target_1y","price_target_average","recommendation_mark","recommendation_total","price_target_1y_delta","close"]
ok=[]
for c in cols:
    r=requests.post("https://scanner.tradingview.com/global/scan",json={"symbols":{"tickers":T,"query":{"types":[]}},"columns":[c]},headers=H,timeout=30)
    if r.status_code!=200: print("X",c,r.status_code,r.text[:80]); continue
    d={x["s"].split(":")[1]:x["d"][0] for x in r.json()["data"]}
    n=sum(v is not None for v in d.values())
    print(f"{c:45} {n:2}/{len(T)}  " + " ".join(f"{k}={v:.3g}" if isinstance(v,(int,float)) else f"{k}={v}" for k,v in d.items()))
