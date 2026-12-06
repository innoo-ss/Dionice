import json, requests
cols = ["close","RSI","RSI|1D","SMA50","SMA50|1D","SMA200","SMA200|1D","EMA50","price_book_fq","price_book_ratio",
        "dividend_yield_recent","dividends_yield","dividends_yield_current","beta_1_year","beta_5_year",
        "average_volume_30d_calc","average_volume_10d_calc","Volatility.M","Volatility.W","Recommend.All","Recommend.All|1D",
        "price_52_week_high","High.All","market_cap_basic","sector"]
for t in [["ZSE:KOEI","NASDAQ:NVDA","NYSE:LNG","AMEX:LNG","XETR:MBG"]]:
    for c in cols:
        r = requests.post("https://scanner.tradingview.com/global/scan",
            json={"symbols":{"tickers":t,"query":{"types":[]}},"columns":[c]},
            headers={"User-Agent":"Mozilla/5.0"}, timeout=30)
        try: d = r.json()
        except Exception: d = r.text[:200]
        print(c, r.status_code, json.dumps(d)[:300])
