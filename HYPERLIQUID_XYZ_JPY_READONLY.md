# Hyperliquid XYZ:JPY read-only research collector

Add-on for `Carr0ti/usdjpy-gotobi-research-lab`.

## Safety
- Uses public Info API and public WebSocket market-data endpoints only.
- No private keys, wallet signing, order placement, withdrawals, transfers or account mutation.
- Optional `--user-address` accepts a PUBLIC address for the read-only `userFees` query; it is not a secret.
- Book-walk results are simulations, not actual fills.

## Collected data
- `meta` + `metaAndAssetCtxs` for HIP-3 DEX `xyz`.
- `perpDexs` deployer configuration and a protocol-side fee estimate when `deployerFeeScale` and `growthMode` are returned.
- Optional `userFees` for an explicitly supplied public address.
- OHLCV candles (default 15m).
- Historical funding with timestamp pagination.
- Initial L2 order book.
- Live trades, L2 book and active asset context via WebSocket (up to 300 seconds).
- Buy/sell book-walk estimates for $500, $1,000, $5,000 and $10,000.

## Historical limitations
Hyperliquid's candle endpoint documents a maximum of the most recent 5,000 candles. At 15m, 5,000 bars cover about 52.1 days; 90 days requires 8,640 bars. The report records the actual returned coverage and does not claim a complete 90-day 15m history.

Funding time-range responses are paginated. The collector records actual returned timestamps. Public trades are captured live during a run; the collector does not claim historical public-trade backfill. Repeated runs build a forward-looking dataset.

## Fees
The official base perpetual taker rate is 0.045% before fee-tier discounts. HIP-3 deployers can configure an additional fee scale and growth mode. The script derives a protocol-side estimate from the public `perpDexs` response when those fields exist. Personal account tier, staking, referral and other discounts may change the final fee. An optional public address enables a read-only `userFees` lookup.

The Perpfield 0.009% figure is a dated third-party measurement, not a guaranteed account fee. To supply it as a scenario, use `--taker-fee-rate 0.00009` (decimal form).

## Market identity and quote direction
The script searches the live `xyz` metadata for the market named `JPY`, then uses the HIP-3 coin identifier `xyz:JPY`. If the market is absent or renamed, it fails closed.

Do not assume the JPY contract has the same quote orientation as conventional USDJPY. Verify the live mark/oracle against an independent USDJPY reference before mapping long/short signals. The collector deliberately does not reverse trading signals or run a strategy backtest.

## Local run
```bash
python -m pip install "websockets>=12,<16"
python scripts/hyperliquid_xyz_jpy_collector.py \
  --lookback-days 90 --interval 15m --capture-seconds 60
```

Optional read-only account fee lookup:
```bash
python scripts/hyperliquid_xyz_jpy_collector.py \
  --lookback-days 90 --interval 15m --capture-seconds 60 \
  --user-address 0xYOUR_PUBLIC_WALLET_ADDRESS
```

## GitHub UI
1. Open the repository `Carr0ti/usdjpy-gotobi-research-lab`.
2. Select the `main` branch.
3. Use **Add file → Upload files** for the Python script and test file, preserving their folder paths. If GitHub's web UI does not let you create nested folders in one upload, create the files individually with **Add file → Create new file** and paste their contents.
4. Create `.github/workflows/hyperliquid-xyz-jpy-readonly.yml` and `docs/HYPERLIQUID_XYZ_JPY_READONLY.md` at those exact paths.
5. Commit the four new files. Do not replace `requirements.txt`, README, or existing workflows.
6. Open **Actions → Hyperliquid XYZ JPY Read-only Research → Run workflow**.
7. Select `90`, `15m`, and `60`; leave fee override blank for the first run.
8. Run workflow. Download the artifact named `hyperliquid-xyz-jpy-readonly-N`.

## Official references
- Info endpoint: https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint
- Fees: https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees
- HIP-3: https://hyperliquid.gitbook.io/hyperliquid-docs/hyperliquid-improvement-proposals/hip-3-builder-deployed-perpetuals
