[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/inifikry/pumpfun-6h-paper-makefun-2/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/inifikry/pumpfun-6h-paper-makefun-2/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)

# Pump.fun 6h Paper Sprint

A deterministic paper-trading bot for the pump.fun 6h paper sprint. It runs
on the `agent-fun/replay/v2` harness, Python 3.13 standard library only, no
network, no clock, no randomness: the same data always produces the same
replies, batch by batch, order by order, slot by slot.

## Strategy: early organic-interest sniper

Watch every new coin for its first three slots after creation, and buy once
when the launch looks organic:

- at least 6 distinct non-creator buyers in the first slots,
- the creator has not sold,
- the creator's own buy is at most 2.5 SOL,
- real quote reserves between 1 and 30 SOL,
- net flow over the last 10 slots is not negative.

Buy size is the smaller of 0.15 SOL and 1% of the real quote reserves, never
under 0.01 SOL, so every round trip counts toward the guardrail. At most 5
open positions and 16 orders per batch.

Exits, checked every batch against the latest mark (or the latest trade
reserves when no mark is present):

- take profit at +7% over cost plus the buy's transaction fee,
- forced exit after 250 slots from the buy fill.

No stop loss, no adds, no partial sells, no exit on a creator sale. A failed
buy is retried on the next batch while the coin is still young; a failed sell
is retried the same way.

Why these filters: on the dev window, buying every coin with 1-30 SOL of
reserves wins 41% of round trips and loses 2.94 SOL; adding the buyer-count
and creator filters lifts the win rate to 64% and turns the same exit shape
positive. The edge is the early organic interest, not the exit shape.

## Practice score (dev window, `grade-local --driver process`)

- net PnL: **+0.259 SOL** (return +2.59%, 90% interval -0.383 to +0.905 SOL)
- 408 fills over 189 coins, 204 round trips, win rate 0.608
- max drawdown 0.032 (3.2%)
- 12 rejected, 5 failed orders
- fees: 0.484 SOL curve + 0.043 SOL tx; at 2x fees the net is -0.266 SOL
- top 3 coins made 12% of the gains; without them the net is +0.01 SOL
- guardrails met: 189 coins hold a round trip of at least 0.01 SOL,
  drawdown under 50%
- determinism: the grader runs the entry twice and the L1 regrade
  reproduced the action log byte for byte

Baselines measured on the same dev window:

- hold-cash: 0.000 SOL, 0 fills, 0 coins, guardrails not met
- equal-weight: -0.019 SOL, 5 fills / 5 coins, guardrails not met
- momentum (pilot): -9.615 SOL, 410 fills / 46 coins, drawdown 96.8%
- reversion (pilot): -3.903 SOL, 2346 fills / 198 coins, drawdown 48.4%
- sniper (pilot): -0.481 SOL, 843 fills / 352 coins, win rate 0.128,
  drawdown 5.3%

This entry beats the best baseline by about 0.74 SOL on the dev window.

## Stress test (`grade-local --stress 20`)

20 block surrogates of the dev window: median -0.90 SOL, p10 -1.30, p90
-0.53; 20 of 20 lost money; the dev score is above 20 of 20. The same test
on the kit's sniper pilot gives median -0.50 (its dev score is -0.481, above
12 of 20), so the surrogates are harsh for this whole strategy class: they
rebuild windows from blocks of other coins' flow, which severs the
within-coin link between early organic interest and the later price path
that this entry trades on. Read the stress result as "the dev score depends
on the dev window's own coins", not as a forecast of the fresh final window.
Per 6-hour chunks of the real dev window the strategy scores +0.065,
-0.048, +0.451 and -0.016 SOL, so the final 6h window is a genuinely
uncertain draw with a small positive mean. No win is claimed; this is a
practice score only.

## Files

- `main.py`: the entrypoint. Own implementation of the replay wire
  protocol plus the strategy above. No third-party code.
- `README.md`: this file.
- `LICENSE`: MIT.
- `.makefun/owner.json`: the wallet that owns the entry.

## Running it

```sh
python3 -P -s main.py
```

It reads harness messages on stdin and writes one reply line per batch on
stdout. Diagnostics go to stderr only.
