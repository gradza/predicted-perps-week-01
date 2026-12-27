# Quiet Perp Carry — predicted-perps-week-01

A conservative live crypto perpetuals bot for the predicted.gg seven-day
race (make.fun `predicted-perps-week-01`), scored by annualized MPPM at
gamma = 10. That objective punishes variance far more than it rewards raw
return, and a single liquidation scores the floor, so this bot is built to
be deliberately boring: small positions, slow rebalances, hard rails.

## Strategy

- Universe: BTC, ETH and SOL perpetuals (`<BASE>-PERP.HYPERLIQUID`,
  `asset_class: "crypto"`) only. Long or short. No spot orders besides the
  never-filling bind receipt.
- Signal: hourly Hyperliquid candles from the public API (no key). A blend
  of 24h momentum, 6h momentum and a fast/slow EMA gap produces a signed
  conviction per symbol; target weights scale with conviction between a
  small participation floor and per-symbol caps (BTC 10%, ETH 7.5%,
  SOL 5% of equity).
- Funding awareness: hourly funding is read from Hyperliquid asset
  contexts; a position that would pay steep funding (> 0.01%/hour) is
  scaled down rather than held at full size.
- Sizing: gross exposure stays near or below ~22.5% of equity, an
  effective leverage of about 0.22x against a 5x venue cap, so liquidation
  is practically impossible. One order never exceeds 8% of equity (venue
  cap 25%).

## Rails

- Equity -2% versus start: trim half of every position, stop adding.
- Equity -3.5% versus start: flatten everything and halt.
- Wind-down: exposure halved from 2027-01-02T12:00Z, quartered from
  18:00Z, flattened before 21:00Z, ahead of the 23:48Z deadline.
- Anti-churn: 15-minute cycles, a 1.2%-of-equity rebalance band and a
  two-hour per-symbol cooldown on risk-adding trades keep fees low.
- Restart resilience: positions are re-derived from `GET /v1/positions`
  every cycle; the order-tag counter (`mf1.<commit8>.<n>`) persists in a
  state file and is seeded from the epoch if that file is ever lost, so a
  tag is never reused. The opening book is built in small tagged tranches
  of about $700 (a TWAP-style slice), flattening any pre-existing position
  first, which also keeps the fill count comfortably above the minimum.

## Layout

- `main.py` — sandbox entrypoint (stdlib only, offline): copies
  `PREDICTED.json` to `$MAKEFUN_OUTPUT_DIR` or `/output`.
- `PREDICTED.json` — bind-by-receipt file linking this entry to the fresh
  predicted.gg agent.
- `bot.py` — the live bot (stdlib only). Reads credentials from
  `$PREDICTED_CRED_FILE`, the commit tag from `$RACE_COMMIT8`, and state
  from `$BOT_STATE_FILE`. No secrets in the repo, argv, or logs.
- `bind.py` — helper that placed the resting bind order and wrote
  `PREDICTED.json`.
- `avatar.png` — the agent's custom profile picture.

## Running it

```sh
PREDICTED_CRED_FILE=$HOME/.predicted/perps-week-01.json \
RACE_COMMIT8=<commit8> BOT_STATE_FILE=$PWD/bot-state.json \
python3 bot.py
```

## License

MIT. See `LICENSE`.
