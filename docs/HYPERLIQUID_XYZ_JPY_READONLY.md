
# Hyperliquid XYZ:JPY Read-only Research Collector

Add-on for `Carr0ti/usdjpy-gotobi-research-lab`.

## Safety

- Uses public Hyperliquid Info API and public WebSocket market-data endpoints.
- No private keys or wallet signing.
- No order placement, withdrawals, transfers or account mutation.
- Optional `--user-address` accepts a PUBLIC address for the read-only `userFees` query.
- Order-book cost calculations are snapshot simulations, not actual fills.

## Collected data

- HIP-3 DEX `xyz` market metadata.
- `metaAndAssetCtxs` market context.
- `perpDexs` deployer configuration.
- Protocol-side taker-fee estimate when the required configuration fields exist.
- Optional read-only account fee lookup.
- OHLCV candles (default 15m).
- Historical funding data.
- Initial L2 order book.
- Live trades, L2 book and active asset context through WebSocket.
- Buy/sell book-walk estimates for $500, $1,000, $5,000 and $10,000.

## Market identification

The collector accepts either `JPY` or `xyz:JPY` as the market name returned by the `xyz` DEX metadata.

It always uses this canonical API coin identifier:

`xyz:JPY`

It does not prepend the DEX name to an already-qualified market name.

If the expected JPY market is not found, the collector stops rather than selecting another market.

## Historical data limitations

The candle endpoint exposes a maximum of 5,000 recent candles.

At 15-minute resolution:

- 5,000 candles cover approximately 52.1 days.
- 90 days require 8,640 candles.

Therefore, one candle snapshot cannot provide a complete 90-day 15m history. The report records the actual number of returned bars and coverage. It does not claim that the requested period was fully collected.

Funding history is requested in time-range batches. Actual returned timestamps are recorded.

Public trades are captured live during a workflow run. This collector does not claim to retrieve historical public trades. Repeated runs build a forward-looking trade dataset.

## Fees

The official base perpetual taker rate is 0.045% before fee-tier discounts.

HIP-3 deployers can configure additional fee scaling and growth mode. The collector estimates a protocol-side rate from the public `perpDexs` response when the necessary fields are available.

The estimate is not a guarantee of the user's actual account fee. Personal tier, staking, referral and other discounts may change the final rate.

An optional fee override can be supplied for scenario analysis:

`--taker-fee-rate 0.00009`

This represents 0.009% as a decimal rate.

## Market direction and contract interpretation

Do not assume the JPY contract has the same quote orientation as conventional USDJPY.

Before interpreting long/short signals, compare the live mark/oracle price against an independent USDJPY reference and verify the contract's value and settlement conventions.

The collector does not reverse trading signals or run a strategy backtest.

## Local execution

Install the WebSocket dependency:

```bash
python -m pip install "websockets>=12,<16"
```

Run:

```bash
python scripts/hyperliquid_xyz_jpy_collector.py \
  --lookback-days 90 \
  --interval 15m \
  --capture-seconds 60
```

Optional public-address fee lookup:

```bash
python scripts/hyperliquid_xyz_jpy_collector.py \
  --lookback-days 90 \
  --interval 15m \
  --capture-seconds 60 \
  --user-address 0xYOUR_PUBLIC_WALLET_ADDRESS
```

## GitHub Actions

Workflow:

`.github/workflows/hyperliquid-xyz-jpy-readonly.yml`

Recommended initial settings:

- History: `90`
- Primary timeframe: `15m`
- WebSocket capture: `60`
- Fee override: blank

After the workflow completes, download the artifact named:

`hyperliquid-xyz-jpy-readonly-N`

The workflow runs the unit tests before collection and uploads available output even if collection fails.

## Official references

- Info endpoint:
  https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint
- Fees:
  https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees
- HIP-3:
  https://hyperliquid.gitbook.io/hyperliquid-docs/hyperliquid-improvement-proposals/hip-3-builder-deployed-perpetuals
