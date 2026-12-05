# Daybreak Ledger — strategy

A trading bot for the BTC Ledger bounty (`btc-ledger/v1`). It starts with
1.0 BTC of paper money and answers each 15-minute candle line (ETH, SOL or
RAY quoted in BTC) with `hold`, `buy` or `sell`. Score = final BTC x
(1 - worst drawdown), so the design optimises for keeping BTC, not for
trading often. Every trade pays a 0.3% fee and must be at least 20% of
total holdings. This entry replaces the earlier "Starlight Ledger"
(EMA trend bot, dev score 1.0652); it is a different strategy, not a
re-tune of it.

## Why the leaderboard leaders cannot be copied

On 5 Dec 2026 the top 5 dev entries all scored ~1.4295 BTC (final
~1.4372 BTC, drawdown 0.5312%, 49–64 trades). That convergence is the
tell. An exact dynamic-programming oracle over the dev window — perfect
foresight, switching between cash/ETH/SOL/RAY with the 0.3% fee, fills at
the next step's open — finishes at **1.4404 BTC with 0.59% drawdown and
47 switches**. The leaders sit within 0.2% of that oracle. No causal
strategy can do this: the best possible *causal* rotation tested scores
~0.98, and buy-and-hold of the best asset scores 1.069. The leaders all
found the same thing — the dev window's optimal *schedule* — which means
their entries are fitted to the dev window's exact price path (a
hardcoded or DP-derived trade schedule). The final phase (11–14 Dec)
replays **fresh** data, so a dev-fitted schedule is arbitrary timing
there: ~50 fee-paying switches against random moves. It will not
survive the final.

The honest target is therefore different: maximise the *expected final
score on unseen data*, not the dev score. Everything below is chosen
for out-of-sample robustness, and the dev score (1.0689) is reported
as what it is — just above the buy-and-hold ceiling — not as the goal.

## What the dev data actually says

The practice window (1–4 Dec 2026, 288 steps) is flat for two days,
then a rip on day 3: ETH +9.5%, SOL +7.1%, RAY +9.9% against BTC.
Per-asset 15-minute returns: ETH mean +0.032%/step, sd 0.31%; SOL
+0.024%, sd 0.37%; RAY +0.033%, sd 0.46%. Cross-correlations are high
(ETH–SOL +0.78, SOL–RAY +0.60, ETH–RAY +0.49). Two structural facts
drive the design:

1. **15-minute returns mean-revert slightly.** Lag-1 autocorrelation
   is about −0.13 (ETH), −0.16 (SOL), −0.17 (SOL→ETH cross). A move in
   one step is slightly *less* likely to continue in the next. Any
   strategy that trades on each candle's direction pays the 0.3% fee
   to chase a signal that points the wrong way on average — the kit's
   momentum baseline scores 0.62 on this data with 440 trades.
2. **There is no exploitable calendar or cross-sectional pattern.**
   Hourly mean returns show no seasonality; the close's position
   inside its high–low range does not predict the next return
   (correlation −0.18 to +0.05); the open/close gap does not predict
   the next move (correlation −0.07 to +0.03). The oracle's edge is
   pure foresight, not a learnable pattern.

## Rules

- **Enter at once — buy 100% ETH on the first ETH line (step 0).**
  No information exists before step 0, so waiting for a trend signal
  can only cost drift. Verified, not assumed: in Monte Carlo (100
  paths per regime, calibrated to the dev window's drift, volatility,
  correlations and −0.15 mean reversion) an EMA-entry bot scores
  0.03–0.05 *worse* than immediate entry in **every** regime
  (+10%/+5%/0%/−5%/−10% drift). ETH is the step-0 asset because it
  has the lowest 15-minute volatility (0.31%) at essentially the best
  drift, so its trailing stop fires least often on noise: step-0 SOL
  scores 0.9550 and step-0 RAY 0.9425 on the dev window (both stopped
  out during the flat days and missed the day-3 rip), against 1.0689
  for ETH. If the opening ETH candles are missing, the bot buys 100%
  of the first line seen at step 5 instead.
- **One exit, then done — sell everything if the close falls 2% below
  the peak close since entry, and never buy again.** Re-entry was
  tested four ways and every variant loses to never re-entering:
  EMA-cross re-entry (Monte Carlo equal-weight mean 0.9589 vs 0.9772
  for no re-entry; reversed window 0.9422 vs 0.9543), 48-step
  breakout re-entry (0.9542; reversed 0.9326), a single second chance
  (0.9620), and a second chance only after an early (first-day) exit
  (0.9681; detrended window 0.8948 vs 0.9536). The mean reversion in
  fact 1 is why: re-entry signals are mostly whipsaw that pays the
  fee. The oracle sits in cash for 114 of 288 steps; the causal
  approximation of that is not clever re-entry, it is refusing to
  churn after the exit.
- **Safety net — equity drawdown guard.** If total equity falls 6%
  below its peak, liquidate everything (also terminal). The 2% trail
  normally fires first; the guard only matters on a gap move that
  jumps past the trail in one step.
- **No late buys.** No new positions after step 272 (of 288): a buy
  that late would fill near the end and be force-sold for a fee with
  no time to recover.
- **Eligibility fallback.** If nothing has ever traded by step 240,
  take one small 20% position. An entry with zero filled trades
  ranks below every traded entry and takes no prize, even in a tiny
  field; a 20% position is far cheaper than ineligibility.

## Ledger discipline

The bot tracks its own BTC balance, quantities, pending orders and
latest closes with exact integer arithmetic (pBTC), mirroring the
house engine, so every size it asks for is a size that can fill.
Pending orders resolve at the next step's open for their asset, or
are dropped if their asset has no candle at that step (exactly as the
engine rejects them). All money decisions use integer math. Everything
is deterministic: no randomness, no clock, no network. There are no
signal indicators at all — no EMAs, no breakout detector — because
the evidence says they cost more than they earn here; the code that
used them was deleted, not left dead.

## Backtest results (local replay of the house engine, exact integers)

| Window | Score | Final BTC | Worst DD | Trades |
|---|---|---|---|---|
| Dev window (1–4 Dec) | **1.0689** | 1.0886 | 1.81% | 1 |
| First half (144 steps) | 0.9789 | 0.9946 | 1.58% | 1 |
| Second half (144 steps) | 1.0678 | 1.0875 | 1.81% | 1 |
| Time-reversed (steady downtrend) | 0.9543 | 0.9787 | 2.49% | 2 |
| Detrended (sideways) | 0.9536 | 0.9772 | 2.41% | 2 |
| Block-shuffled (24-step blocks) | 0.8873 | 0.9861 | 10.02% | 2 |

Monte Carlo (100 fresh paths per regime, same generator for every
candidate; equal-weight mean across regimes):

| Regime (72h drift) | Daybreak | Old EMA entry | EMA re-entry |
|---|---|---|---|
| +10% | 1.0170 | 0.9885 | 1.0147 |
| +5% | 0.9865 | 0.9612 | 0.9765 |
| 0% (flat) | 0.9647 | 0.9315 | 0.9452 |
| −5% | 0.9611 | 0.9105 | 0.9350 |
| −10% | 0.9568 | 0.9050 | 0.9230 |
| **Equal-weight mean** | **0.9772** | **0.9393** | **0.9589** |

The new design beats the old entry in every regime and on the dev
window, with the tightest downside (10th percentile 0.947–0.954 in
every regime, vs 0.874–0.922 for the old entry). It also beats the
dev leaderboard's premise rather than its numbers: a dev-fitted
1.43 schedule is expected to score ~0.85–0.95 on fresh data (50
switches × 0.3% fee against random moves), below this entry's
0.96–0.98 band in flat-to-down regimes.

Parameter neighbourhood: trail 2.5% is identical to 2% on all real
windows and in Monte Carlo (pullbacks are either under 2% or well
over it); trail 3% gains a little in uptrends (+10% regime: 1.033)
but loses in downtrends (−10%: 0.937) and on the reversed/detrended
windows, so 2% is kept as the balanced choice; trail 1.5% fires on
ordinary noise and forfeits the rip (dev 0.9786). The 6% guard and
the step-0 asset choice are likewise flat or decided by the evidence
above, not tuned to the dev window's exact path.

Verified end-to-end with the kit's own CLI (`grade-local --driver
process`): see STATUS.md for the exact reproduced score.

## Files

- `main.py` — the bot (stdlib only; `python3 main.py`, reads candle
  lines on stdin, writes one JSON decision per line).
- `STRATEGY.md` — this file.
