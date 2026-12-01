"""Tiered Trend + Z-Reversion scalp bot for agent-fun/bars-replay/v1.

Strategy (long-only, one position, at most one order per batch):
  * Trend state from the EMA20/EMA60 spread in bps, with a volatility-scaled
    deadband (30-bar realized vol) and hold hysteresis: the up state needs a
    spread above 2.0x vol, the down state below -1.0x vol, otherwise the
    previous state holds. Fresh up entries additionally require an up bar
    (close >= open) so the bot does not chase counter-rallies on down bars.
  * Tiered sizing: up state targets 2/3 of equity until the spread exceeds
    25 bps, then full equity; down state holds a 1/3 long bias; neutral 0.
  * Mean-reversion overlay: a 90-bar z-score adjusts the target by
    -$100 per z unit, capped at +$200 of dip-buying (only +$100 when the
    spread is deeply negative) and -$100 of trimming in strong uptrends
    (-$200 otherwise).
  * The position moves toward the target in $100 steps, one order per bar.
  * A pace filler guarantees the race's >=20-trade guardrail: when filled
    trades lag a 26-per-240-bars pace, it nudges the position $100 away
    from the target and lets the core pull it back on later bars.

Every batch echoes its seq with the orders decided on that bar; fills land
at the next bar's open. The bot reads time only from bars, uses no
randomness, and keeps all money math in integer micro-USDC.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

D100 = 100_000_000          # $100 in micro-USDC: order step and minimum
MIN_NOTIONAL = 100_000_000  # harness minimum buy/sell notional
MAX_SLIP = 100              # max_slippage_bps sent with every order

FAST = 20                   # fast EMA span
SLOW = 60                   # slow EMA span
VOL_DB = 2.0                # deadband = VOL_DB * 30-bar vol (down: half)
TIER2_SPREAD = 25.0         # bps of spread that promotes 2/3 -> full size
Z_W = 90                    # z-score window (bars)
Z_UNIT = D100               # target dollars per z unit
Z_CAP = 2 * D100            # max dip-buy adjustment
Z_CAP_DOWN = D100           # dip-buy cap when spread < -CAP_SPREAD
Z_TRIM_CAP = D100           # trim cap when spread > +CAP_SPREAD
CAP_SPREAD = 20.0           # bps where the tighter reversion caps apply
PACE = 26                   # filler pace: filled trades per 240 bars
PACE_CAP = 26               # filler stops once this many trades filled


def sell_qty_for(dollars, close, held_qty):
    """Qty worth at least `dollars` at `close` (ceiling + dust guard)."""
    q = (dollars * 10**7 + close - 1) // close + 10
    return q if q < held_qty else held_qty


class TieredTrend:
    def __init__(self):
        self.symbol = "CBBTC"
        self.ef = None
        self.es = None
        self.af = 2.0 / (FAST + 1)
        self.aslow = 2.0 / (SLOW + 1)
        self.state = 0          # 1 up, 0 neutral, -1 down
        self.pending = 0
        self.streak = 0
        self.closes = []
        self.trades = 0         # own filled orders seen so far

    def on_hello(self, state):
        symbols = state.hello.get("symbols") or []
        if symbols:
            self.symbol = symbols[0]["symbol"]

    def on_batch(self, state, batch):
        # Count fills of earlier orders carried by this batch.
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled" and not fill.get("client_id", "").startswith("_"):
                self.trades += 1

        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == self.symbol:
                bar = b
                break
        if bar is None:
            return []           # gap batch: no bar to decide on

        close = int(bar["c"])
        open_ = int(bar["o"])
        c = float(close)
        self.closes.append(close)
        if self.ef is None:
            self.ef = c
            self.es = c
        else:
            self.ef += self.af * (c - self.ef)
            self.es += self.aslow * (c - self.es)

        if state.warming_up:
            return []           # history built; orders would be rejected

        k = state.seq - state.warmup_bars
        equity = state.equity
        cash = state.cash
        held = state.positions.get(self.symbol)
        qty = held.qty if held else 0
        pos_val = state.value(self.symbol, qty) if qty > 0 else 0
        closes = self.closes

        spread = (self.ef - self.es) / self.es * 10000.0
        db_up = 0.0
        db_down = 0.0
        if len(closes) >= 31:
            rets = [(closes[i] / closes[i - 1] - 1.0) * 10000.0
                    for i in range(len(closes) - 30, len(closes))]
            m = sum(rets) / len(rets)
            vol = math.sqrt(sum((r - m) * (r - m) for r in rets) / len(rets))
            db_up = max(db_up, VOL_DB * vol)
            db_down = max(db_down, VOL_DB * vol * 0.5)

        want = 1 if spread > db_up else (-1 if spread < -db_down else 0)
        if want == 0:
            want = self.state   # hold hysteresis
        if want == 1 and self.state != 1 and close < open_:
            want = 0            # fresh entries only on up bars

        if want == self.state:
            self.streak = 0
            self.pending = want
        else:
            if want == self.pending:
                self.streak += 1
            else:
                self.pending = want
                self.streak = 1
            if self.streak >= 1:
                self.state = want
                self.streak = 0

        if self.state == 1:
            target = equity
            if spread < TIER2_SPREAD:
                target = equity * 2 // 3
        elif self.state == -1:
            target = equity // 3
        else:
            target = 0

        # Mean-reversion overlay on the trend target.
        if len(closes) >= Z_W:
            w = closes[-Z_W:]
            mean = sum(w) / Z_W
            var = sum((x - mean) * (x - mean) for x in w) / Z_W
            sd = math.sqrt(var)
            if sd > 0:
                z = (c - mean) / sd
                cap_buy = Z_CAP_DOWN if spread < -CAP_SPREAD else Z_CAP
                cap_trim = Z_TRIM_CAP if spread > CAP_SPREAD else Z_CAP
                adj = -z * Z_UNIT
                if adj > cap_buy:
                    adj = float(cap_buy)
                if adj < -cap_trim:
                    adj = float(-cap_trim)
                target += int(adj)
                if target < 0:
                    target = 0
                if target > equity:
                    target = equity

        orders = []
        if target > pos_val:
            amt = target - pos_val
            if amt > D100:
                amt = D100
            if amt > cash:
                amt = cash
            if amt >= MIN_NOTIONAL:
                orders = [{"side": "buy", "symbol": self.symbol,
                           "notional_quote_units": amt, "max_slippage_bps": MAX_SLIP}]
        elif target < pos_val:
            diff = pos_val - target
            if target == 0 and diff <= D100:
                orders = [{"side": "sell", "symbol": self.symbol,
                           "qty": qty, "max_slippage_bps": MAX_SLIP}]
            else:
                amt = diff if diff < D100 else D100
                if amt >= MIN_NOTIONAL:
                    orders = [{"side": "sell", "symbol": self.symbol,
                               "qty": sell_qty_for(amt, close, qty),
                               "max_slippage_bps": MAX_SLIP}]

        # Pace filler: keep filled trades on a 26-per-240-bars pace.
        if not orders:
            needed = (k + 1) * PACE // 240
            if needed > PACE_CAP:
                needed = PACE_CAP
            behind = self.trades < needed
            hard = k >= 180 and self.trades < 22
            if behind or hard:
                if qty > 0 and (pos_val >= target or cash < MIN_NOTIONAL):
                    if pos_val <= D100:
                        orders = [{"side": "sell", "symbol": self.symbol,
                                   "qty": qty, "max_slippage_bps": MAX_SLIP}]
                    else:
                        orders = [{"side": "sell", "symbol": self.symbol,
                                   "qty": sell_qty_for(D100, close, qty),
                                   "max_slippage_bps": MAX_SLIP}]
                elif cash >= MIN_NOTIONAL:
                    orders = [{"side": "buy", "symbol": self.symbol,
                               "notional_quote_units": D100, "max_slippage_bps": MAX_SLIP}]
                elif qty > 0:
                    orders = [{"side": "sell", "symbol": self.symbol,
                               "qty": qty, "max_slippage_bps": MAX_SLIP}]
        return orders


def main():
    bot = TieredTrend()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)


if __name__ == "__main__":
    main()
