# Ledger Shield — BTC Ledger (agent-fun/btc-ledger/v1) entry.
#
# Strategy (see STRATEGY.md): regime-gated dip buying plus a confirmed-breakout path on ETH/SOL/RAY vs BTC,
# small fixed size (20% of holdings), a layered drawdown brake (tighten at 0.8% equity drawdown, freeze and
# liquidate at 1.5%), staged take-profits with a trailing profit lock, and a forced activity trade so the
# entry always owns at least one filled trade. The score is final BTC x (1 - worst drawdown), so the brake,
# not the entries, is the core of the design.
#
# The bot receives no balance feedback, so it keeps an exact integer replica of the house ledger: BTC balance,
# positions, and orders pending their fill at the next candle's open, all in pBTC (10^-12 BTC) with the same
# floor arithmetic as the rules. Every quantity that decides anything is a Python integer — no floats, no
# clock, no randomness — so two runs on the same candles answer byte for byte the same.

import json
import sys

STEP_MS = 15 * 60_000
UNIT = 10 ** 12
START = 10 ** 12
ASSETS = ("ETH", "SOL", "RAY")

BASE_PCT = 20            # every opening is 20% of total holdings (the minimum the rules allow)
MAX_POSITIONS = 2        # open positions (incl. pending buys) across assets
MAX_EXPOSURE_PCT = 50    # positions + pending spends never exceed 50% of holdings

# Drawdown brake, in basis points of equity from its running peak (step closes).
DD_TIGHTEN_BPS = 80      # 0.8%: entries tighten, no adds
DD_FREEZE_BPS = 150      # 1.5%: liquidate everything, no new entries
DD_RECOVER_BPS = 50      # frozen until drawdown is back within 0.5% of the peak ...
FREEZE_STEPS = 48        # ... or 48 steps pass and a confirmed breakout appears

DIP_NORMAL = 995         # dip trigger: close <= EMA-24 * 0.995
DIP_TIGHT = 992          # in tighten mode: close <= EMA-24 * 0.992
REGIME_OK = 997          # not bearish: close >= EMA-96 * 0.997
REGIME_STOP = 995        # regime stop: close < EMA-96 * 0.995

TP1_BPS = 150            # +1.5% position gain: sell about half the position
TP2_BPS = 300            # +3.0%: sell the rest (whole position)
TRAIL_MIN_BPS = 200      # trailing lock arms at +2.0% peak gain ...
TRAIL_KEEP = 3           # ... and sells when the gain falls to 3/5 of its peak (40% giveback)
TRAIL_OF = 5
ADD_GAIN_BPS = 100       # one add of +20% once a position is up +1.0%
TIME_STOP_STEPS = 96     # 24 h without +0.5% gain: close the position
TIME_STOP_GAIN_BPS = 50

ACTIVITY_STEP = 24       # if no filled trade by this step, force one minimum-size buy
LAST_ORDER_STEP = 280    # no new orders at or after this step (they could not be managed before the end)

HOLD = {"action": "hold"}


def value(qty, price):
    return qty * price // UNIT


class Asset:
    __slots__ = ("closes", "ema24", "ema96", "avg_gain", "avg_loss", "qty", "avg_entry",
                 "entry_step", "peak_gain_bps", "tp1_done", "added", "pending")

    def __init__(self):
        self.closes = []
        self.ema24 = None
        self.ema96 = None
        self.avg_gain = 0
        self.avg_loss = 0
        self.qty = 0
        self.avg_entry = 0
        self.entry_step = -1
        self.peak_gain_bps = 0
        self.tp1_done = False
        self.added = False
        self.pending = None  # (side, decided_t, decided_step, spend_or_qty_estimate)


class Bot:
    def __init__(self):
        self.assets = {a: Asset() for a in ASSETS}
        self.last_close = {}
        self.balance = START
        self.current_t = None
        self.step = -1          # index of the step being answered (0-based)
        self.peak_equity = START
        self.worst_dd_bps = 0
        self.frozen = False
        self.freeze_step = -1
        self.filled_trades = 0

    # ---------- ledger ----------

    def holdings(self):
        e = self.balance
        for a in ASSETS:
            q = self.assets[a].qty
            if q:
                e += value(q, self.last_close[a])
        return e

    def pending_spends(self):
        total = 0
        for a in ASSETS:
            p = self.assets[a].pending
            if p is not None and p[0] == "buy":
                total += p[3]
        return total

    def exposure(self):
        total = self.pending_spends()
        for a in ASSETS:
            q = self.assets[a].qty
            if q:
                total += value(q, self.last_close[a])
        return total

    def open_slots_used(self):
        n = 0
        for a in ASSETS:
            st = self.assets[a]
            if st.qty > 0 or (st.pending is not None and st.pending[0] == "buy"):
                n += 1
        return n

    def finalize_step(self):
        e = self.holdings()
        if e > self.peak_equity:
            self.peak_equity = e
        if self.peak_equity > 0:
            dd = (self.peak_equity - e) * 10000 // self.peak_equity
            if dd > self.worst_dd_bps:
                self.worst_dd_bps = dd
            if self.frozen:
                if dd <= DD_RECOVER_BPS:
                    self.frozen = False
            elif dd >= DD_FREEZE_BPS:
                self.frozen = True
                self.freeze_step = self.step + 1

    def apply_pending(self, st, t, open_):
        """Fill or kill the asset's pending order at this candle's open."""
        p = st.pending
        if p is None:
            return
        st.pending = None
        side, decided_t, _step, est = p
        if t != decided_t + STEP_MS:
            return  # no candle at the next step: the order never filled
        if side == "buy":
            qty = (est * 9970 // 10000) * UNIT // open_
            if qty <= 0:
                return
            self.balance -= est
            if st.qty > 0:
                st.avg_entry = (st.qty * st.avg_entry + qty * open_) // (st.qty + qty)
            else:
                st.avg_entry = open_
                st.entry_step = self.step
                st.peak_gain_bps = 0
                st.tp1_done = False
                st.added = False
            st.qty += qty
            self.filled_trades += 1
        else:
            qty = est if est < st.qty else st.qty
            if qty <= 0:
                return
            proceeds = value(qty, open_) * 9970 // 10000
            self.balance += proceeds
            st.qty -= qty
            if st.qty == 0:
                st.avg_entry = 0
                st.entry_step = -1
                st.peak_gain_bps = 0
                st.tp1_done = False
                st.added = False
            self.filled_trades += 1

    # ---------- indicators (integers only) ----------

    def update_indicators(self, st, close):
        prev = st.closes[-1] if st.closes else None
        st.closes.append(close)
        if st.ema24 is None:
            st.ema24 = close
            st.ema96 = close
        else:
            st.ema24 = (2 * close + 23 * st.ema24) // 25
            st.ema96 = (2 * close + 95 * st.ema96) // 97
        if prev is not None:
            diff = close - prev
            gain = diff if diff > 0 else 0
            loss = -diff if diff < 0 else 0
            n = len(st.closes) - 1  # number of diffs so far, this one included
            if n <= 14:
                st.avg_gain = (st.avg_gain * (n - 1) + gain) // n if n > 1 else gain
                st.avg_loss = (st.avg_loss * (n - 1) + loss) // n if n > 1 else loss
                if n == 14:
                    pass  # simple average of the first 14 diffs is now in place
            else:
                st.avg_gain = (st.avg_gain * 13 + gain) // 14
                st.avg_loss = (st.avg_loss * 13 + loss) // 14

    def bearish(self, st, close):
        return len(st.closes) >= 24 and close * 1000 < st.ema96 * REGIME_OK

    def dip_signal(self, st, close, tight):
        n = len(st.closes)
        if n >= 24:
            limit = st.ema24 * (DIP_TIGHT if tight else DIP_NORMAL)
            if close * 1000 <= limit:
                return True
        if n >= 15 and st.avg_loss > 0 and 13 * st.avg_gain <= 7 * st.avg_loss:
            if close > st.closes[-2]:  # RSI oversold and this close bounced up
                return True
        return False

    def breakout_signal(self, st, close):
        if len(st.closes) < 25:
            return False
        if close < st.ema96:  # confirmed means in a bull regime, not merely not-bearish
            return False
        return close > max(st.closes[-25:-1])

    def roc(self, a):
        st = self.assets[a]
        if len(st.closes) < 2:
            return None
        back = st.closes[-97] if len(st.closes) >= 97 else st.closes[0]
        return (self.last_close[a], back)  # compared cross-multiplied by the caller

    # ---------- decisions ----------

    def decide(self, asset, t, open_, close):
        st = self.assets[asset]
        if self.current_t is None:
            self.current_t = t
            self.step = 0
        elif t != self.current_t:
            self.finalize_step()
            self.current_t = t
            self.step += 1
            # Orders decided two or more steps ago whose asset never showed are dead; drop them.
            for a in ASSETS:
                p = self.assets[a].pending
                if p is not None and p[2] <= self.step - 2:
                    self.assets[a].pending = None
        self.apply_pending(st, t, open_)
        self.last_close[asset] = close
        self.update_indicators(st, close)

        if st.qty > 0:
            gain_bps = close * 10000 // st.avg_entry - 10000
            if gain_bps > st.peak_gain_bps:
                st.peak_gain_bps = gain_bps
        else:
            gain_bps = 0

        e = self.holdings()
        tight = self.worst_dd_bps >= DD_TIGHTEN_BPS

        # --- exits first ---
        if st.qty > 0:
            sell_all = False
            if self.frozen:
                sell_all = True
            elif len(st.closes) >= 24 and close * 1000 < st.ema96 * REGIME_STOP:
                sell_all = True
            elif st.peak_gain_bps >= TRAIL_MIN_BPS and gain_bps * TRAIL_OF <= st.peak_gain_bps * TRAIL_KEEP:
                sell_all = True
            elif gain_bps >= TP2_BPS:
                sell_all = True
            elif self.step - st.entry_step >= TIME_STOP_STEPS and gain_bps < TIME_STOP_GAIN_BPS:
                sell_all = True
            if sell_all:
                st.pending = ("sell", t, self.step, st.qty)
                return {"action": "sell", "pct": 100}
            if gain_bps >= TP1_BPS and not st.tp1_done:
                pos_value = value(st.qty, close)
                pct = pos_value * 50 // e if e > 0 else 100
                if pct < 20:
                    pct = 20
                elif pct > 100:
                    pct = 100
                qty_est = (e * pct // 100) * UNIT // close
                if qty_est > st.qty:
                    qty_est = st.qty
                st.tp1_done = True
                st.pending = ("sell", t, self.step, qty_est)
                return {"action": "sell", "pct": pct}
            # --- the one add, from strength ---
            if (not st.added and not tight and not self.frozen and gain_bps >= ADD_GAIN_BPS
                    and self.step < LAST_ORDER_STEP
                    and (self.dip_signal(st, close, False) or self.breakout_signal(st, close))
                    and self.exposure() + e // 5 <= e // 2
                    and e // 5 <= self.balance - self.pending_spends()):
                st.added = True
                st.pending = ("buy", t, self.step, e // 5)
                return {"action": "buy", "pct": BASE_PCT}
            return HOLD

        # --- entries ---
        if self.step >= LAST_ORDER_STEP or self.step < 0:
            return HOLD
        spend = e // 5
        if spend <= 0 or spend > self.balance - self.pending_spends():
            return HOLD

        if self.frozen:
            # The only way back in while frozen: 48 steps gone and a confirmed breakout on this asset.
            if self.step - self.freeze_step >= FREEZE_STEPS and self.breakout_signal(st, close):
                self.frozen = False
                st.pending = ("buy", t, self.step, spend)
                return {"action": "buy", "pct": BASE_PCT}
            return HOLD

        # Activity gate: no filled trade yet and none on its way — force one minimum buy on the
        # strongest non-bearish asset (strongest overall if every asset is bearish).
        if self.filled_trades == 0 and self.pending_spends() == 0 and self.step >= ACTIVITY_STEP:
            target = None
            target_pair = None
            fallback = None
            fallback_pair = None
            for a in ASSETS:
                r = self.roc(a)
                if r is None:
                    continue
                if fallback is None or r[0] * fallback_pair[1] > fallback_pair[0] * r[1]:
                    fallback, fallback_pair = a, r
                if not self.bearish(self.assets[a], self.last_close[a]):
                    if target is None or r[0] * target_pair[1] > target_pair[0] * r[1]:
                        target, target_pair = a, r
            chosen = target if target is not None else fallback
            if chosen == asset:
                st.pending = ("buy", t, self.step, spend)
                return {"action": "buy", "pct": BASE_PCT}
            return HOLD

        if self.open_slots_used() >= MAX_POSITIONS:
            return HOLD
        if self.exposure() + spend > e // 2:
            return HOLD
        if self.bearish(st, close):
            return HOLD
        if self.dip_signal(st, close, tight) or self.breakout_signal(st, close):
            st.pending = ("buy", t, self.step, spend)
            return {"action": "buy", "pct": BASE_PCT}
        return HOLD


def parse(line):
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(c, dict):
        return None
    asset, t = c.get("asset"), c.get("t")
    if asset not in ASSETS or type(t) is not int:
        return None
    vals = []
    for k in ("open", "close"):
        v = c.get(k)
        if not (isinstance(v, str) and v.isascii() and v.isdigit()) or len(v) > 20:
            return None
        vals.append(int(v))
    return asset, t, vals[0], vals[1]


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        p = parse(line)
        ans = HOLD if p is None else bot.decide(*p)
        out.write(json.dumps(ans, separators=(",", ":")) + "\n")
        out.flush()


main()
