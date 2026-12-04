#!/usr/bin/env python3
"""Starlight Ledger — BTC Ledger trading bot (make.fun bounty
u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4).

Strategy (see STRATEGY.md for the full reasoning):
  * Trend filter: EMA(4) vs EMA(16) of each asset's BTC-quoted close, plus a
    rising slow EMA (8-candle slope). Enter only on a cross-up while the slow
    EMA is rising — a cross against a falling slow EMA is a bounce, not a trend.
  * Full conviction: the first asset to signal gets 100% of holdings in ONE
    order (one 0.3% fee). The dev window is a smooth grind; splitting the
    entry across assets or scaling in only adds fees and whipsaw.
  * One trailing stop: sell everything if the close falls 2% below the peak
    close since entry. After the first stop-out the bot never sells on the
    trail again (max one trail sell per window) — repeated stop-outs in a
    choppy window are what bleed a ledger dry; the second position rides.
  * Safety net: a 6% equity drawdown guard liquidates and cools off for 48
    steps (12h). It is the only exit that can fire after the trail is spent.
  * Eligibility fallback: if nothing has ever traded by step 240, take one
    small 20% position so the entry is prize-eligible.
  * No new buys after step 272 (the last 16 steps): a late buy would fill
    near the end and be force-sold for a fee with no time to recover.

Ledger discipline: the bot tracks its own BTC balance, quantities, pending
orders and latest closes with exact integer arithmetic (pBTC), mirroring the
house engine, so every size it asks for is a size that can fill. Pending
orders resolve at the next step's open for their asset, or are dropped if
their asset has no candle at that step (exactly as the engine rejects them).
Everything is deterministic: no randomness, no clock, no network, no floats
in any money decision (EMAs are floats but only used for signals).

Protocol: read one JSON candle line per stdin line, print exactly one JSON
decision per line, flush after each. Unknown/malformed input -> hold.
"""
import json
import sys

UNIVERSE = ("ETH", "SOL", "RAY")
PBTC = 10 ** 12
FEE_NUM = 9970
FEE_DEN = 10000

# Strategy parameters (chosen by backtesting on the dev window and on
# reversed / detrended / up-then-down / down-then-up / block-shuffled
# variants; the neighbourhood around these values moves the score by
# less than a point, i.e. the design is not overfit to one window).
FAST_N = 4
SLOW_N = 16
SLOPE_LOOKBACK = 8
BUY_PCT = 100
TRAIL_PCT = 2            # sell if close < peak_close * (100 - 2) / 100
MAX_TRAIL_SELLS = 1
DD_GUARD_PCT = 6         # equity guard: liquidate if equity < peak * 94/100
DD_COOLDOWN = 48         # steps (12h) before re-entering after a guard trip
BUY_UNTIL_STEP = 272     # no new buys after this step (288 steps total)
FALLBACK_STEP = 240      # eligibility fallback if nothing ever traded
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
        self.ema_f = {}
        self.ema_s = {}
        self.prev_f = {}
        self.prev_s = {}
        self.slow_hist = {a: [] for a in UNIVERSE}
        self.held = {a: False for a in UNIVERSE}
        self.peak_close = {a: 0 for a in UNIVERSE}
        self.peak_equity = PBTC
        self.cool_until = -1
        self.n_trail_sells = 0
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

    # -- signals --------------------------------------------------------
    def _ema(self, prev, price, n):
        if prev is None:
            return float(price)
        k = 2.0 / (n + 1)
        return prev + k * (price - prev)

    def _sell_all(self, asset):
        if self.record_sell(asset, 100):
            self.held[asset] = False
            self.peak_close[asset] = 0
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

        pf = self.prev_f.get(asset)
        ps = self.prev_s.get(asset)
        ef = self._ema(pf, price, FAST_N)
        es = self._ema(ps, price, SLOW_N)
        cross_up = pf is not None and ps is not None and pf <= ps and ef > es
        self.prev_f[asset] = ef
        self.prev_s[asset] = es
        hist = self.slow_hist[asset]
        hist.append(es)
        if len(hist) > SLOPE_LOOKBACK + 1:
            hist.pop(0)
        slow_rising = len(hist) > SLOPE_LOOKBACK and hist[-1] > hist[0]

        eq = self.equity()
        if eq > self.peak_equity:
            self.peak_equity = eq

        # Equity drawdown guard (safety net, integer math).
        if (eq * 100 < self.peak_equity * (100 - DD_GUARD_PCT)
                and self.step > self.cool_until):
            if self.held[asset]:
                if self._sell_all(asset):
                    self.cool_until = self.step + DD_COOLDOWN
                    return '{"action":"sell","pct":100}'
            self.cool_until = max(self.cool_until, self.step + DD_COOLDOWN)
            return '{"action":"hold"}'

        if self.held[asset]:
            if price > self.peak_close[asset]:
                self.peak_close[asset] = price
            trail_hit = (self.peak_close[asset] > 0
                         and price * 100 < self.peak_close[asset] * (100 - TRAIL_PCT)
                         and self.n_trail_sells < MAX_TRAIL_SELLS)
            if trail_hit and self._sell_all(asset):
                self.n_trail_sells += 1
                return '{"action":"sell","pct":100}'
            return '{"action":"hold"}'

        # Not holding this asset: consider entering.
        if self.step >= BUY_UNTIL_STEP or self.step <= self.cool_until:
            return '{"action":"hold"}'

        # Eligibility fallback: one small trade if nothing ever filled.
        # Deliberately UNCONDITIONAL on trend: in a steady downtrend the
        # entry filter may never fire, and a 20% position (trail-capped at
        # ~2% loss, ~0.5% of equity) is far cheaper than ending with zero
        # trades, which ranks below every traded entry and takes no prize
        # even in a tiny field. The check runs per line, so it takes the
        # first asset line of the step.
        if (not self.ever_traded and self.step >= FALLBACK_STEP
                and self.step < BUY_UNTIL_STEP):
            if self.record_buy(asset, FALLBACK_PCT):
                self.held[asset] = True
                self.peak_close[asset] = price
                self.ever_traded = True
                return '{"action":"buy","pct":%d}' % FALLBACK_PCT

        if cross_up and slow_rising:
            if self.record_buy(asset, BUY_PCT):
                self.held[asset] = True
                self.peak_close[asset] = price
                self.ever_traded = True
                return '{"action":"buy","pct":%d}' % BUY_PCT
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
