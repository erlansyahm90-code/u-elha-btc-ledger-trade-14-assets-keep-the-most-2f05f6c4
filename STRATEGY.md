# Ledger Shield — strategy

The score is **final BTC × (1 − worst drawdown)**, so this bot is built backwards from the
drawdown term: it trades small, only inside a friendly regime, and treats drawdown as a
hard emergency. A bot that never gives back more than ~1.5% only needs a modest final BTC
to beat a field of large, unbraked dip buyers.

## Ledger replica

The bot gets no balance feedback, so it keeps an exact integer replica of the house
ledger: BTC balance, per-asset positions, and orders pending their fill at the next
candle's open — all in pBTC with the same floor arithmetic as the rules
(`value = floor(q × p / 10^12)`, buy quantity from the fee-discounted spend, sell proceeds
likewise). Every decision quantity is a Python integer; there are no floats, no clock
reads and no randomness anywhere, so the two grading runs agree byte for byte.

## Entries (per asset, from its own closes vs BTC)

- **Regime gate.** An asset is bearish when its close is below its EMA-96 (24 h). No new
  position opens in a bearish asset — most of the field buys dips unconditionally and
  catches falling knives in a downtrend window; the gate is the fix. (A 0.3% tolerance
  band was tested and removed: it let slow bleeds through.)
- **Dip trigger.** Close at or below EMA-24 × (1 − 0.5%), or RSI-14 ≤ 35 with the close
  bouncing up from the previous close — and only when the regime is not bearish.
- **No breakout path.** A confirmed-breakout entry (close above the 24-candle high in a
  bull regime) was implemented, backtested, and removed: on the practice window it was
  the largest single source of loss — it buys local highs that reverse — and it tripled
  the drawdown. Dip entries inside a non-bearish regime are the only entries.
- **Size and exposure.** Every opening is 20% of total holdings (the minimum the rules
  allow; a round trip at that size costs 0.12% of equity in fees). At most 2 positions at
  once, total exposure (positions + pending spends) at most 50% of holdings. One add of
  +20% is allowed once a position is up at least +1% and a fresh dip signal fires —
  pyramiding from strength, never averaging down.

## Exits (per position)

- **Hard stop.** A position down 0.8% from its average entry is closed.
- **Take-profit, staged.** At +1.5% gain, sell roughly half the position (the rules'
  20%-of-holdings minimum often makes this a full close at base size — accepted, it locks
  the gain). At +3%, sell everything.
- **Trailing profit lock.** Once a position's peak gain reaches +2%, sell everything when
  the gain gives back 25% of its peak. (40% giveback was backtested head-to-head at the
  real 0.3%-per-side fee: 25% scored better — the looser lock churned positions back
  through the fee band.)
- **Regime stop.** A close below EMA-96 × (1 − 0.5%) closes the position.
- **Time stop.** 96 steps (24 h) without reaching +0.5% gain closes the position.
- No new orders from step 280 on, so nothing is left to forced liquidation by surprise.

## The drawdown brake (the core)

The brake does **not** read the close-only drawdown. It marks open positions at each
candle's **low** — the widest the ratio was inside the candle — because the close-only
reading understates the excursion, and a liquidation decided now fills at the *next*
open, which can gap. On the practice window the close-only measure read 1.58% where the
low-marked excursion was 1.83%.

- **≥ 0.8% (low-marked) — tighten.** New entries still 20%, but the dip trigger deepens
  to EMA-24 × (1 − 0.8%) and adds are disabled.
- **≥ 1.2% (low-marked) — freeze.** Every position is sold at the next open and no new
  entry is taken until the close-based drawdown recovers to within 0.5% of the peak.
  Freezing at 1.2% on the low reading is what keeps the realized close-based drawdown —
  the one the score uses — at or under 1.5% after the fill gap. Selling does not create
  drawdown; it caps exposure so the (1 − D) multiplier cannot be bled away by a trend the
  regime gate misread.

## Activity guarantee

An entry with no filled trade ranks below every entry that traded and wins nothing. If
by step 24 (the first 6 hours) no trade has filled and none is pending, the bot forces
one 20% buy — but only on the strongest asset by relative strength (ROC over the longest
available lookback up to 96 candles; prices are quoted in BTC, so the ROC *is* the
strength vs BTC), only when that asset's regime is not bearish, and **only when its
EMA-96 is not in a steep downtrend** (down ≥ 0.8% over 24 candles). If every candidate is
steep, the forced buy waits for a later step rather than taking falling-knife exposure
with no signal behind it; only after step 48 does it fall back to the strongest
non-bearish asset regardless of slope. The gate is an engagement gate for the strategy,
not a last-step compliance trade.
