#!/usr/bin/env python3
"""Daybreak Ledger — BTC Ledger trading bot (make.fun bounty
u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4).

Strategy (see STRATEGY.md for the full reasoning and evidence):
  * Enter at once: buy 100% ETH on the first ETH line (step 0). No
    information exists before step 0, and every trend filter tested
    (EMA cross, breakout) only forfeits early drift: in Monte Carlo
    (100 paths per regime) waiting costs 0.03-0.05 score in EVERY
    regime, up or down. ETH is the step-0 asset because it has the
    lowest 15-minute volatility of the three (0.31% vs 0.37% SOL,
    0.46% RAY) at essentially the best drift, so its 2% trailing stop
    fires least often on noise.
  * One exit, then done: sell everything if the close falls 2% below
    the peak close since entry, and never buy again. Re-entry was
    tested four ways (EMA cross, 48-step breakout, one second chance,
    second chance only after an early exit) and every variant LOSES
    to never re-entering — about 0.02 mean score in Monte Carlo and
    worse on the time-reversed window — because 15-minute returns
    mean-revert slightly (lag-1 autocorrelation about -0.15), so
    re-entry signals are mostly whipsaw that pays the 0.3% fee.
  * Safety net: a 6% equity drawdown guard liquidates everything
    (also terminal). It only matters on a gap move that jumps past
    the trail in one step.
  * Eligibility fallback: if nothing has ever traded by step 240
    (e.g. the opening ETH candles were missing), take one small 20%
    position so the entry is prize-eligible.
  * No new buys after step 272 (the last 16 steps): a buy that late
    would fill near the end and be force-sold for a fee with no time
    to recover.

Ledger discipline: the bot tracks its own BTC balance, quantities,
pending orders and latest closes with exact integer arithmetic
(pBTC), mirroring the house engine, so every size it asks for is a
size that can fill. Pending orders resolve at the next step's open
for their asset, or are dropped if their asset has no candle at that
step (exactly as the engine rejects them). All money decisions use
integer math. Everything is deterministic: no randomness, no clock,
no network.

Protocol: read one JSON candle line per stdin line, print exactly one
JSON decision per line, flush after each. Unknown/malformed input
-> hold.
"""
import json
import sys

UNIVERSE = ("ETH", "SOL", "RAY")
PBTC = 10 ** 12
FEE_NUM = 9970
FEE_DEN = 10000

# Strategy parameters (chosen by backtesting on the dev window, on
# reversed / detrended / block-shuffled variants, and on 500 Monte
# Carlo paths across five drift regimes; see STRATEGY.md).
STEP0_ASSET = "ETH"
STEP0_LAST_STEP = 4     # buy the step-0 asset on its first line, steps 0-4
STEP0_ANY_STEP = 5      # if it never showed, buy 100% of the first line at step 5
BUY_PCT = 100
TRAIL_PCT = 2           # sell if close < peak_close * (100 - 2) / 100
DD_GUARD_PCT = 6        # equity guard: liquidate if equity < peak * 94/100
BUY_UNTIL_STEP = 272    # no new buys after this step (288 steps total)
FALLBACK_STEP = 240     # eligibility fallback if nothing ever traded
FALLBACK_PCT = 20


def after_fee(x):
    return (x * FEE_NUM) // FEE_DEN


def value(qty, price):
    return (qty * price) // PBTC


class Bot:
    def __init__(self):
        self.btc = PBTC
        self.qty = {a: 0 for a in UNIVERSE}
        self.latest = {}
        self.pending = []  # dicts: asset, side, amount, step
        self.step = -1
        self.last_t = None
        self.held_asset = None
        self.peak_close = 0
        self.peak_equity = PBTC
        self.done = False        # True once any sell has been decided
        self.ever_traded = False

    # -- ledger ---------------------------------------------------------
    def note_line(self, asset, t, close):
        if self.last_t is None or t != self.last_t:
            # New step. Any pending order decided two or more steps ago is
            # dead: the engine rejects an order whose asset has no candle at
            # the very next step, so it can never fill now.
            self.step += 1
            self.last_t = t
            self.pending = [p for p in self.pending if p["step"] >= self.step - 1]
        self.latest[asset] = close

    def fill_for(self, asset, open_):
        remaining = []
        for p in self.pending:
            if p["asset"] != asset:
                remaining.append(p)
                continue
            if p["side"] == "buy":
                q = (after_fee(p["amount"]) * PBTC) // open_
                if q > 0:
                    self.btc -= p["amount"]
                    self.qty[asset] += q
                # q == 0: rejected at the fill, no BTC moves.
            else:
                gross = value(p["amount"], open_)
                self.btc += after_fee(gross)
                self.qty[asset] -= p["amount"]
        self.pending = remaining

    def equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += value(q, self.latest[a])
        return e

    def record_buy(self, asset, pct):
        want = (self.equity() * pct) // 100
        waiting = sum(p["amount"] for p in self.pending if p["side"] == "buy")
        if want > self.btc - waiting:
            return False
        self.pending.append({"asset": asset, "side": "buy",
                             "amount": want, "step": self.step})
        return True

    def record_sell(self, asset, pct):
        want = (self.equity() * pct) // 100
        selling = sum(p["amount"] for p in self.pending
                      if p["side"] == "sell" and p["asset"] == asset)
        left = self.qty[asset] - selling
        if left <= 0:
            return False
        q = (want * PBTC) // self.latest[asset]
        if q == 0:
            return False
        self.pending.append({"asset": asset, "side": "sell",
                             "amount": left if q >= left else q,
                             "step": self.step})
        return True

    def _sell_all(self, asset):
        if self.record_sell(asset, 100):
            self.held_asset = None
            self.peak_close = 0
            self.done = True
            return True
        return False

    # -- one decision ---------------------------------------------------
    def decide(self, line):
        try:
            c = json.loads(line)
            asset = c["asset"]
            if asset not in UNIVERSE:
                return '{"action":"hold"}'
            t = int(c["t"])
            o = int(c["open"])
            close = int(c["close"])
        except Exception:
            return '{"action":"hold"}'

        self.note_line(asset, t, close)
        self.fill_for(asset, o)
        price = close

        eq = self.equity()
        if eq > self.peak_equity:
            self.peak_equity = eq

        # Step-0 entry: buy 100% of ETH on its first line. If the opening
        # ETH candles are missing, buy 100% of the first line seen at
        # step 5 instead (still early enough to capture the drift).
        # This runs before the exits because at step 0 nothing is held.
        if not self.ever_traded and not self.done and self.held_asset is None:
            if self.step <= STEP0_LAST_STEP and asset == STEP0_ASSET:
                if self.record_buy(asset, BUY_PCT):
                    self.held_asset = asset
                    self.peak_close = price
                    self.ever_traded = True
                    return '{"action":"buy","pct":%d}' % BUY_PCT
                return '{"action":"hold"}'
            if self.step == STEP0_ANY_STEP:
                if self.record_buy(asset, BUY_PCT):
                    self.held_asset = asset
                    self.peak_close = price
                    self.ever_traded = True
                    return '{"action":"buy","pct":%d}' % BUY_PCT
                return '{"action":"hold"}'

        # Equity drawdown guard (safety net, integer math). Terminal:
        # once it fires the bot never buys again.
        if (self.held_asset == asset and eq * 100 < self.peak_equity * (100 - DD_GUARD_PCT)):
            if self._sell_all(asset):
                return '{"action":"sell","pct":100}'
            return '{"action":"hold"}'

        if self.held_asset == asset:
            if price > self.peak_close:
                self.peak_close = price
            if self.peak_close > 0 and price * 100 < self.peak_close * (100 - TRAIL_PCT):
                if self._sell_all(asset):
                    return '{"action":"sell","pct":100}'
            return '{"action":"hold"}'

        # Not holding anything and not done: only the eligibility
        # fallback can still buy. (After any sell, self.done is True
        # and the bot holds cash to the end of the window.)
        if self.done or self.step >= BUY_UNTIL_STEP:
            return '{"action":"hold"}'
        if (not self.ever_traded and self.step >= FALLBACK_STEP
                and self.step < BUY_UNTIL_STEP):
            if self.record_buy(asset, FALLBACK_PCT):
                self.held_asset = asset
                self.peak_close = price
                self.ever_traded = True
                return '{"action":"buy","pct":%d}' % FALLBACK_PCT
        return '{"action":"hold"}'


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        out.write(bot.decide(line) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
