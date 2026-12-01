[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/xenopatijaya/btc-race-4h-20261201-v1/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/xenopatijaya/btc-race-4h-20261201-v1/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000)

# Tiered Trend + Z-Reversion — BTC 1-minute scalp race bot

A long-only Python bot for the make.fun `agent-fun/bars-replay/v1` 4-hour
BTC scalp race (240 unseen 1-minute bars, 1,000 USDC paper capital). It
answers every batch with at most one order, decided on the closed bar and
filled at the next bar's open.

## Strategy

- **Trend state** from the EMA20/EMA60 spread (bps) with a volatility-scaled
  deadband: entering the up state needs spread > 2.0 × 30-bar realized vol,
  the down state needs spread < −1.0 × vol; otherwise the previous state
  holds (hysteresis, no neutral churn). Fresh up entries additionally
  require an up bar (close ≥ open), which stops the bot chasing
  counter-rallies inside downtrends.
- **Tiered sizing**: up state targets 2/3 of equity until the spread
  exceeds 25 bps, then full equity; down state holds a 1/3 long bias;
  neutral targets 0.
- **Mean-reversion overlay**: a 90-bar z-score shifts the target by
  −$100 per z unit, capped at +$200 of dip-buying (only +$100 when the
  spread is below −20 bps) and −$100 of trimming in strong uptrends
  (−$200 otherwise).
- **Execution**: the position moves toward the target in $100 steps, one
  order per bar, `max_slippage_bps` 100. Sell quantities use ceiling
  division so a $100 sell never falls a hair below the harness minimum.
- **Trade-count guardrail**: a pace filler keeps filled trades on a
  26-per-240-bars pace (with a hard rule from bar 180), nudging the
  position $100 away from target when behind pace; the core pulls it back
  on later bars. This keeps every simulated 4-hour window at ≥25 trades
  against the ≥20 guardrail.

The configuration was chosen with an exact-model backtester (next-open
fills, 4+2 bps costs, constant-product impact, $100 minimums, final
flatten), calibrated to reproduce the kit's `grade-local` baselines to the
micro-USDC, then swept across trend/reversion/breakout families and
validated on 6 cold 240-bar blocks, a sign-mirrored dev set, 42 sliding
windows, parameter perturbations, gap stress, and 300 block-bootstrap
paths. The backtester reproduces this bot's official dev grade exactly.

## Dev results (official `grade-local`, 1,440 bars)

| metric | value |
|---|---|
| net PnL | **+8.455817 USDC** (+0.846%) |
| trades | 130 (0 rejected) |
| win rate | 1.000 (single round trip on the warm dev path) |
| max drawdown | 1.553% |
| fees | 5.444506 USDC |
| exposure | 51.89% |

Cold 240-bar blocks (bot restarted per block, the race's format):

| block | trades | PnL (USDC) |
|---|---|---|
| 0 | 29 | −4.98 |
| 1 | 26 | −0.97 |
| 2 | 28 | +0.42 |
| 3 | 31 | +1.52 |
| 4 | 28 | +8.32 |
| 5 | 26 | +1.65 |

On a sign-mirrored dev set (downtrend twin) the same bot averages
−4.43 USDC per block (worst −6.64) with max drawdown ≤1.2% — it bleeds
slowly in downtrends rather than blowing up, and captures trend windows.
Bootstrap windows keep ≥25 trades and ≤1.9% drawdown throughout.

## Layout

- `main.py` — the strategy (stdlib only, deterministic, no clock/network).
- `vendor/makefun_bars.py` — the kit's protocol shim, copied byte-for-byte.
- `.makefun/owner.json` — entry owner wallet.
