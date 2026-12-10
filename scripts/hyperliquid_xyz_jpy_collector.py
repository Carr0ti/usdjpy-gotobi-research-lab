#!/usr/bin/env python3
"""Read-only public market-data collector for Hyperliquid HIP-3 xyz:JPY."""
from __future__ import annotations
import argparse, asyncio, csv, json, sys, time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

INFO = "https://api.hyperliquid.xyz/info"
WS = "wss://api.hyperliquid.xyz/ws"
DEX, COIN = "xyz", "xyz:JPY"
BASE_TAKER = 0.00045  # official base perp tier: 0.045%, before HIP-3 scaling/discounts

def now_ms(): return int(time.time() * 1000)
def iso(ms=None): return datetime.fromtimestamp((ms or now_ms())/1000, timezone.utc).isoformat()

def session_flags(ms=None):
    dt = datetime.fromtimestamp((ms or now_ms())/1000, timezone.utc)
    # Calendar weekend flag is exact in UTC. FX-session proxy is deliberately
    # labelled approximate because the Friday/Sunday close shifts with DST.
    weekday = dt.weekday()  # Monday=0, Sunday=6
    weekend_day = weekday >= 5
    fx_closed_proxy = weekend_day or (weekday == 4 and dt.hour >= 21) or (weekday == 6 and dt.hour < 22)
    return {"utc_weekday": dt.strftime("%A"), "utc_weekend_calendar_day": weekend_day,
            "fx_closed_proxy_utc_approx": fx_closed_proxy,
            "note": "Approximate UTC weekend proxy only; actual FX weekly close shifts with daylight saving."}

def api(payload):
    req = Request(INFO, data=json.dumps(payload).encode(),
        headers={"Content-Type":"application/json","User-Agent":"Carr0ti-Gotobi-Research/1.0"})
    try:
        with urlopen(req, timeout=30) as r: return json.loads(r.read().decode())
    except HTTPError as e:
        raise RuntimeError(f"Info API HTTP {e.code}: {e.read().decode(errors='replace')[:800]}") from e
    except (URLError, TimeoutError) as e: raise RuntimeError(f"Info API request failed: {e}") from e

def dump(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str)+"\n", encoding="utf-8")

def csv_out(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader(); w.writerows(rows)

def find_jpy(universe):
    for i, m in enumerate(universe):
        if str(m.get("name","")).upper() == "JPY": return i, m
    raise RuntimeError(f"JPY not found in xyz DEX. Markets: {[m.get('name') for m in universe]}")

def fee_estimate(dex):
    if not dex or dex.get("deployerFeeScale") is None or dex.get("growthMode") is None:
        return None, "unknown: deployerFeeScale/growthMode unavailable"
    scale = float(dex["deployerFeeScale"])
    hip3_scale = scale + 1 if scale < 1 else scale * 2
    growth_scale = 0.1 if bool(dex["growthMode"]) else 1.0
    rate = BASE_TAKER * hip3_scale * growth_scale
    return rate, "protocol estimate; excludes personal tier, staking and referral discounts"

def discover(out, user_address=None):
    meta = api({"type":"meta","dex":DEX})
    ctxs = api({"type":"metaAndAssetCtxs","dex":DEX})
    dexes = api({"type":"perpDexs"})
    if not isinstance(meta,dict) or not isinstance(meta.get("universe"),list):
        raise RuntimeError("Unexpected meta response for xyz")
    i, market = find_jpy(meta["universe"])
    contexts = ctxs[1] if isinstance(ctxs,list) and len(ctxs)>1 else []
    ctx = contexts[i] if i < len(contexts) else {}
    dex = next((x for x in dexes if isinstance(x,dict) and str(x.get("name","")).lower()==DEX),None) if isinstance(dexes,list) else None
    rate, note = fee_estimate(dex)
    user_fees = api({"type":"userFees","user":user_address}) if user_address else None
    result = {"checked_at":iso(),"dex":DEX,"coin":f"{DEX}:{market['name']}",
      "market_metadata":market,"asset_context":ctx,"dex_metadata":dex,
      "protocol_taker_rate_estimate":rate,"fee_note":note,"account_fee_response":user_fees,
      "raw":{"meta":meta,"context":ctx,"perpDexs":dex,"userFees":user_fees}}
    dump(out/"market_verification.json",result)
    return result

def candles(out, days, interval):
    end=now_ms(); start=end-days*86400000
    data=api({"type":"candleSnapshot","req":{"coin":COIN,"interval":interval,"startTime":start,"endTime":end}})
    if not isinstance(data,list): raise RuntimeError("Unexpected candleSnapshot response")
    data=sorted(data,key=lambda x:int(x.get("t",0)))
    rows=[{"open_time_ms":int(x["t"]),"close_time_ms":int(x["T"]),"open":x["o"],
      "high":x["h"],"low":x["l"],"close":x["c"],"volume":x.get("v"),
      "trades":x.get("n"),"interval":x.get("i",interval)} for x in data]
    csv_out(out/f"candles_{interval}.csv",rows); dump(out/f"candles_{interval}.json",rows)
    mins={"1m":1,"3m":3,"5m":5,"15m":15,"30m":30,"1h":60,"2h":120,"4h":240,
      "8h":480,"12h":720,"1d":1440,"3d":4320,"1w":10080,"1M":43200}[interval]
    expected=days*1440//mins
    first=rows[0]["open_time_ms"] if rows else None; last=rows[-1]["open_time_ms"] if rows else None
    return {"requested_days":days,"interval":interval,"expected_bars":expected,
      "returned_bars":len(rows),"endpoint_limit":5000,
      "coverage_start":iso(first) if first else None,"coverage_end":iso(last) if last else None,
      "approx_coverage_days":round((last-first)/86400000,3) if first and last else 0,
      "full_window_confirmed":bool(rows) and len(rows)>=expected,
      "note":"Only most recent 5,000 candles are exposed; 90d at 15m needs 8,640 bars."}

def funding(out, days):
    end=now_ms(); cursor=end-days*86400000; all_rows=[]; pages=0
    while cursor<end and pages<30:
        batch=api({"type":"fundingHistory","coin":COIN,"startTime":cursor,"endTime":end})
        if not isinstance(batch,list): raise RuntimeError("Unexpected fundingHistory response")
        if not batch: break
        all_rows.extend(batch); pages+=1
        latest=max([int(x.get("time",x.get("timestamp",0))) for x in batch],default=0)
        if latest<=cursor: break
        cursor=latest+1
        if len(batch)<500: break
    unique={json.dumps(x,sort_keys=True):x for x in all_rows}
    rows=sorted(unique.values(),key=lambda x:int(x.get("time",x.get("timestamp",0))))
    normalized=[{"time_ms":int(x.get("time",x.get("timestamp",0))),
      "funding_rate":x.get("fundingRate",x.get("funding_rate")),
      "premium":x.get("premium"),"raw_json":json.dumps(x,sort_keys=True)} for x in rows]
    csv_out(out/"funding_history.csv",normalized); dump(out/"funding_history_raw.json",rows)
    return {"requested_days":days,"rows":len(rows),"pages":pages,
      "coverage_start":iso(normalized[0]["time_ms"]) if normalized and normalized[0]["time_ms"] else None,
      "coverage_end":iso(normalized[-1]["time_ms"]) if normalized and normalized[-1]["time_ms"] else None,
      "note":"Time-range responses are paginated in batches of up to 500."}

def book_cost(book, notional, side, fee_rate):
    levels=book.get("levels") or [[],[]]; bids,asks=levels[0],levels[1]
    if not bids or not asks: return {"status":"empty_book","notional":notional,"side":side}
    bid,ask=float(bids[0]["px"]),float(asks[0]["px"]); mid=(bid+ask)/2
    remaining=notional; filled=qty=0.0
    for level in (asks if side=="buy" else bids):
        px,sz=float(level["px"]),float(level["sz"]); avail=px*sz
        take=min(remaining,avail)
        if take>0: filled+=take; qty+=take/px; remaining-=take
        if remaining<=max(1e-8,notional*1e-10): break
    complete=remaining<=max(1e-8,notional*1e-10)
    avg=filled/qty if qty else None
    impact=((avg-mid) if side=="buy" else (mid-avg))/mid*10000 if avg else None
    return {"status":"filled_in_snapshot" if complete else "insufficient_visible_depth",
      "notional_usd_assumption":notional,"side":side,"best_bid":bid,"best_ask":ask,
      "mid":mid,"spread_bps":(ask-bid)/mid*10000,"average_price":avg,
      "book_walk_impact_bps":impact,"filled_notional":filled,
      "unfilled_notional":max(0,remaining),
      "estimated_fee_usd":filled*fee_rate if complete and fee_rate is not None else None,
      "fee_rate_assumption":fee_rate,
      "warning":"Snapshot simulation only; not a fill guarantee. No order is submitted."}

async def websocket_capture(out, seconds):
    import websockets
    trades=out/"live_trades_ws.jsonl"; books=out/"live_book_context_ws.jsonl"
    ntrades=nother=0; started=time.monotonic()
    subs=[{"type":"trades","coin":COIN},{"type":"l2Book","coin":COIN},{"type":"activeAssetCtx","coin":COIN}]
    async with websockets.connect(WS,ping_interval=20,ping_timeout=20,close_timeout=5) as ws:
        for sub in subs: await ws.send(json.dumps({"method":"subscribe","subscription":sub}))
        with trades.open("a",encoding="utf-8") as tf, books.open("a",encoding="utf-8") as bf:
            while time.monotonic()-started<seconds:
                try: msg=json.loads(await asyncio.wait_for(ws.recv(),timeout=10))
                except asyncio.TimeoutError: continue
                record={"received_at":iso(),"session":session_flags(),"message":msg}; channel=msg.get("channel","")
                if channel=="trades":
                    tf.write(json.dumps(record)+"\n"); tf.flush()
                    data=msg.get("data"); ntrades+=len(data) if isinstance(data,list) else 1
                elif channel in ("l2Book","activeAssetCtx"):
                    bf.write(json.dumps(record)+"\n"); bf.flush(); nother+=1
    return {"seconds":seconds,"trade_rows_or_messages":ntrades,
      "book_or_context_messages":nother,"note":"Forward-looking live capture only; not historical trade backfill."}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--lookback-days",type=int,default=90)
    p.add_argument("--interval",default="15m",choices=["1m","3m","5m","15m","30m","1h","2h","4h","8h","12h","1d","3d","1w","1M"])
    p.add_argument("--capture-seconds",type=int,default=60)
    p.add_argument("--output",default="data/raw/hyperliquid_xyz_jpy")
    p.add_argument("--user-address",default=None,help="Optional PUBLIC address for read-only userFees lookup; never a private key.")
    p.add_argument("--taker-fee-rate",type=float,default=None,help="Optional decimal override; 0.00009 means 0.009%.")
    p.add_argument("--skip-websocket",action="store_true")
    a=p.parse_args()
    if not 1<=a.lookback_days<=365: p.error("--lookback-days must be 1..365")
    if not 0<=a.capture_seconds<=300: p.error("--capture-seconds must be 0..300")
    if a.taker_fee_rate is not None and not 0<=a.taker_fee_rate<=0.01: p.error("invalid fee rate")
    run=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out=Path(a.output)/run; out.mkdir(parents=True,exist_ok=True)
    report={"project":"USDJPY Gotobi Research Lab","collector":"Hyperliquid HIP-3 xyz:JPY",
      "run_id":run,"started_at":iso(),"safety":{"read_only":True,"private_keys_used":False,"orders_submitted":False}}
    errors=[]
    try:
        verified=discover(out,a.user_address)
        m=verified["market_metadata"]
        report["market_verification"]={"market_found":True,"api_coin":verified["coin"],
          "szDecimals":m.get("szDecimals"),"maxLeverage":m.get("maxLeverage"),
          "onlyIsolated":m.get("onlyIsolated"),
          "protocol_taker_rate_estimate":verified["protocol_taker_rate_estimate"],
          "fee_note":verified["fee_note"]}
    except Exception as e:
        report["market_verification"]={"market_found":False,"error":str(e)}
        report["errors"]=[str(e)]; dump(out/"report.json",report); print(json.dumps(report,indent=2)); return 2
    fee=a.taker_fee_rate if a.taker_fee_rate is not None else verified["protocol_taker_rate_estimate"]
    report["fee_rate_used"]=fee
    for label,fn in [("candles",lambda:candles(out,a.lookback_days,a.interval)),
                     ("funding",lambda:funding(out,a.lookback_days))]:
        try: report[label]=fn()
        except Exception as e: errors.append(f"{label}: {e}"); report[label]={"error":str(e)}
    try:
        ob=api({"type":"l2Book","coin":COIN})
        dump(out/"initial_orderbook.json",{"captured_at":iso(),"session":session_flags(),"book":ob})
        report["initial_orderbook"]={"time_ms":ob.get("time"),
          "bid_levels":len((ob.get("levels") or [[],[]])[0]),
          "ask_levels":len((ob.get("levels") or [[],[]])[1])}
        sims=[book_cost(ob,n,s,fee) for n in (500,1000,5000,10000) for s in ("buy","sell")]
        report["cost_simulation"]={"fee_rate":fee,"simulations":sims}
        dump(out/"cost_simulation.json",report["cost_simulation"])
    except Exception as e: errors.append(f"orderbook/costs: {e}"); report["cost_simulation"]={"error":str(e)}
    if not a.skip_websocket and a.capture_seconds:
        try: report["live_capture"]=asyncio.run(websocket_capture(out,a.capture_seconds))
        except Exception as e: errors.append(f"websocket: {e}"); report["live_capture"]={"error":str(e)}
    report["limitations"]=[
      "5,000 most-recent candle limit means 90d at 15m (8,640 bars) cannot be complete from this endpoint.",
      "Funding is paginated and actual returned coverage is reported.",
      "Trades are captured live only; this is not historical trade backfill.",
      "Personal fees vary by tier, staking/referral discounts and HIP-3 deployer configuration.",
      "HIP-3 market operator controls oracle and market operation; review deployer risk.",
      "No private key, wallet signing, order placement, withdrawal or account mutation is implemented."
    ]
    report["errors"]=errors; report["status"]="completed_with_errors" if errors else "completed"
    report["finished_at"]=iso(); dump(out/"report.json",report)
    print(json.dumps(report,indent=2)); print(f"Artifacts: {out}")
    return 1 if errors else 0

if __name__=="__main__": sys.exit(main())
