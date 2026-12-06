import json, sys, statistics
sys.path.insert(0, "scripts")
import requests
import fetch_prices as f

T = ["NASDAQ:NVDA", "ZSE:KOEI", "ZSE:ZABA", "XETR:MBG", "NASDAQ:PLTR"]
CAND = """bid ask Value.Traded piotroski_f_score_ttm piotroski_f_score_fy altman_z_score_ttm altman_z_score_fy
net_debt_fq ebitda_ttm ebit_ttm total_debt_fq interest_coverage_fy interest_coverage_ttm interst_cover_fy
dividend_payout_ratio_ttm dividend_payout_ratio_fy continuous_dividend_payout continuous_dividend_growth
earnings_release_next_date earnings_release_date earnings_release_next_trading_date_fq
dividend_ex_date_upcoming dividend_amount_upcoming dividend_payment_date_upcoming
total_shares_outstanding_fundamental total_shares_outstanding float_shares_outstanding float_shares_percent_current
price_free_cash_flow_ttm free_cash_flow_ttm book_value_per_share_fq industry sector
eps_surprise_percent_fq eps_surprise_fq net_debt_to_ebitda_fq total_shares_outstanding_yoy_growth
dps_common_stock_prim_issue_yoy_growth_fy dividends_per_share_yoy_growth_fy beneish_m_score_ttm
sloan_ratio_ttm graham_numbers_fy graham_number_fq Perf.5Y Perf.3Y""".split()
for c in CAND:
    try:
        rows = f.tv_scan(T, [c])
        print(f"OK  {c:45}", {r['s'].split(':')[1]: r['d'][0] for r in rows})
    except Exception as e:
        print(f"NE  {c:45} {e}")

IDX = ["ZSE:CRBEX", "ZSE:CROBEX", "ZSE:CBXR", "SP:SPX", "TVC:SPX", "XETR:DAX", "TVC:SX5E", "TVC:DEU40", "AMEX:URTH", "AMEX:SPY", "NASDAQ:NDX"]
for i in IDX:
    try:
        rows = f.tv_scan([i], ["close", "Perf.1M", "Perf.Y", "Perf.YTD", "description"])
        print("IDX", i, rows)
    except Exception as e:
        print("IDX NE", i, e)

for ind in ["Semiconductors", "Major Banks", "Electrical Products"]:
    body = {"filter": [{"left": "industry", "operation": "equal", "right": ind},
                       {"left": "market_cap_basic", "operation": "greater", "right": 1e9},
                       {"left": "type", "operation": "equal", "right": "stock"},
                       {"left": "is_primary", "operation": "equal", "right": True}],
            "columns": ["price_earnings_ttm", "price_book_ratio", "enterprise_value_ebitda_ttm", "return_on_equity_fq"], "range": [0, 1000]}
    r = requests.post("https://scanner.tradingview.com/global/scan", json=body, headers=f.HEADERS, timeout=60)
    d = r.json().get("data", [])
    pes = [x["d"][0] for x in d if x["d"][0] and x["d"][0] > 0]
    print("IND", ind, r.status_code, len(d), "median PE", statistics.median(pes) if pes else None)

import yfinance as yf
for s in ["NVDA", "PLTR", "MBG.DE"]:
    t = yf.Ticker(s)
    for name in ["eps_revisions", "insider_purchases", "calendar"]:
        try:
            print("YF", s, name, getattr(t, name))
        except Exception as e:
            print("YF", s, name, "ERR", e)
    try:
        inc = t.income_stmt
        print("YF", s, "Diluted EPS", inc.loc["Diluted EPS"].to_dict() if "Diluted EPS" in inc.index else None)
        bs = t.balance_sheet
        print("YF", s, "shares", bs.loc["Ordinary Shares Number"].to_dict() if "Ordinary Shares Number" in bs.index else None)
    except Exception as e:
        print("YF", s, "stmt ERR", e)
r = requests.get("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip", headers=f.HEADERS, timeout=60)
print("ECB", r.status_code, len(r.content))
