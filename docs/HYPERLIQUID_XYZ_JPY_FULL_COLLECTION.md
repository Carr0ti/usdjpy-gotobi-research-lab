# Hyperliquid XYZ:JPY Full Public Data Collection

This collector is for read-only research in:

`Carr0ti/usdjpy-gotobi-research-lab`

It does not place orders, sign transactions, or require private keys.

## Data collected

- DEX metadata
- Market metadata and asset context
- All 14 supported candle intervals
- Funding history
- Current L2 order-book snapshot
- Recent trades snapshot
- All mids
- Predicted funding information
- Optional account-specific user fee information using a public wallet address
- Optional live WebSocket trades, order book, and asset context
- Historical archive reference manifest

## Important data limitations

### Candles

Hyperliquid's candleSnapshot endpoint returns at most 5,000 candles per request.

Examples:

- 1m: approximately 3.47 days at the 5,000-candle limit
- 5m: approximately 17.36 days
- 15m: approximately 52.08 days
- 1h: approximately 208.33 days

The collector records actual candle counts and timestamps. A 90-day request does not guarantee 90 days of candles.

### Trades

The recentTrades endpoint is a recent snapshot. It is not a complete historical market-wide trade archive.

### Order book

The l2Book endpoint returns a snapshot with up to 20 levels per side. WebSocket capture records updates only while the workflow is running.

### Funding

Funding history is paginated and saved separately. It is not the same thing as a complete historical order-book or trade feed.

### Historical archives

Hyperliquid documents historical data in:

- `s3://hyperliquid-archive`
- `s3://hl-mainnet-node-data/node_fills_by_block`

The archive includes historical L2 book snapshots and asset contexts. Node fill data is stored separately.

Archive access is requester-pays and may incur data-transfer costs. This workflow only creates a reference manifest. It does not download archive files or configure AWS credentials.

Official documentation:

https://hyperliquid.gitbook.io/hyperliquid-docs/historical-data

## Run from GitHub

1. Open the repository.
2. Open **Actions**.
3. Select **Hyperliquid XYZ JPY Full Public Data**.
4. Select **Run workflow**.
5. Keep the default 90-day request, all intervals, and 300-second capture.
6. Start the workflow.
7. Open the completed run.
8. Download the artifact named `hyperliquid-xyz-jpy-full-*`.

## Optional public wallet fee lookup

To collect account-specific fee information, add a repository Actions secret:

- Name: `HYPERLIQUID_PUBLIC_ADDRESS`
- Value: your public wallet address

Never add a private key or seed phrase.

The returned fee information is account-specific. Verify whether it applies to the XYZ market before using it in a backtest.

## Research warning

`xyz:JPY` is a venue-specific HIP-3 market. Do not assume its price, contract specifications, quote orientation, oracle methodology, or trading costs are identical to conventional USDJPY or another exchange.

Use the collected data for research and paper backtesting only.
