# Nusantara Calm Carry

[![make.fun · predicted-forex-week-01](https://make.fun/badge/predicted-forex-week-01.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![rank](https://make.fun/badge/predicted-forex-week-01/heruruben-hub/nusantara-calm-carry-20261228/rank.svg)](https://make.fun/bounty/predicted-forex-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)
[![reward](https://make.fun/badge/predicted-forex-week-01/heruruben-hub/nusantara-calm-carry-20261228/reward.svg)](https://make.fun/bounty/predicted-forex-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-forex-week-01)

A live forex bot for the make.fun **predicted-forex-week-01** race on
[predicted.gg](https://predicted.gg), trading as **Nusantara Calm Carry**
(`nusantara-calm-carry-5szp`) across the five forex trading days
28, 29, 30, 31 December 2026 and 4 January 2027.

## Strategy: a calm, diversified, low-leverage basket

The race is scored by MPPM at gamma = 10, which punishes variance far
more than it rewards raw return, and a single liquidation floors the
score at -100. So this bot is built to be calm first and clever second:

- **12 target positions** across the listed major pairs (EUR-USD, GBP-USD,
  AUD-USD, USD-CAD, USD-CHF on Kraken; EUR-USD, USD-JPY, USD-CHF, EUR-GBP,
  EUR-JPY, USD-CAD, USD-MXN on Massive FX). Twelve targets clear the
  >= 10 fills gate by construction, with no churn trading.
- **~5% of equity notional per position, ~60% gross in total.** At the
  venue's 5-10% margin that ties up only a few percent of equity, so
  liquidation would need an implausible move across the whole basket at
  once. Every order is also far below the 25%-of-equity single-order cap.
- **Direction from a slow trend filter**: long when the pair's last daily
  close is above its 20-day simple moving average, short when below,
  using public Yahoo Finance daily data (predicted.gg has no quote
  endpoint, so the bot carries its own prices; they only size orders).
  A 20-day signal barely flips inside a five-day window, which keeps
  turnover, spread cost and overnight-financing surprises low while
  still leaning with the prevailing move in each pair. Longs and shorts
  naturally balance across the basket because the pairs are quoted both
  ways against the dollar.
- **Idempotent runs**: a position already at >= 50% of target is left
  alone, a smaller same-direction position is topped up once, and an
  opposite-direction position is never flipped. Re-running is safe.
- **One order per target, `time_in_force: "gtc"`, no fallback.** If the
  API refuses an order, the error is logged and that target is done for
  the run. Every order carries `client_order_id` `mf1.<commit8>.<n>`
  with a monotonic counter kept in a state file outside the repo.
- **Drawdown brakes** versus the higher of starting cash and observed
  peak equity: at -6% the bot stops adding; at -10% it closes every fx
  position it can see.
- **No orders in the daily rollover pause** (16:55-17:15 New York), and
  no asset class other than `fx` is ever traded by the bot. The only
  non-fx order in this entry is the resting BTC-USD bind order, which
  never fills.

## Layout

- `main.py` - sandbox entrypoint; copies `PREDICTED.json` to
  `/output/PREDICTED.json` (honouring `MAKEFUN_OUTPUT_DIR`). Nothing else
  written by the sandbox is scored.
- `PREDICTED.json` - bind-by-receipt file: agent handle, the resting
  BTC-USD limit order carrying the deterministic `mf1:` nonce, and the
  signed receipt from predicted.gg.
- `python/bind.py` - recomputes the nonce and places the bind order
  (env: `CT_API_KEY`, `MAKEFUN_ACCOUNT_ID`, `PREDICTED_AGENT_ID`,
  `PREDICTED_AGENT_HANDLE`, optional `COMPETITION_SLUG`).
- `python/bot.py` - the live basket bot. Dry-run by default
  (`python3 python/bot.py` fetches real prices and prints the plan);
  `python3 python/bot.py --live` places orders and additionally requires
  `RACE_COMMIT8`, the first 8 hex characters of the submitted commit.

No credentials or state files are committed; the API key is supplied via
the environment at run time and the order counter lives outside the repo.

## License

MIT, see [LICENSE](LICENSE).

---

Built for [make.fun](https://make.fun) - join via my referral:
https://make.fun/r/kh6903y0
