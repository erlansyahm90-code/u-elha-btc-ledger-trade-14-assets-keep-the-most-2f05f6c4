# Ledger Shield — strategy

The score is **final BTC × (1 − worst drawdown)**, so this bot is built backwards from the
drawdown term: it trades small, only inside a friendly regime, and treats a 1.5% equity
drawdown as a hard emergency. A bot that never gives back more than ~1.5% only needs a
modest final BTC to beat a field of large, unbraked dip buyers.

## Ledger replica

The bot gets no balance feedback, so it keeps an exact integer replica of the house
ledger: BTC balance, per-asset positions, and orders pending their fill at the next
candle's open — all in pBTC with the same floor arithmetic as the rules
(`value = floor(q × p / 10^12)`, buy quantity from the fee-discounted spend, sell proceeds
likewise). Every decision quantity is a Python integer; there are no floats, no clock
reads and no randomness anywhere, so the two grading runs agree byte for byte.

## Entries (per asset, from its own closes vs BTC)

- **Regime gate.** An asset is bearish when its close is below its EMA-96 (24 h) by more
  than 0.3%. No new position opens in a bearish asset — most of the field buys dips
  unconditionally and catches falling knives in a downtrend window; the gate is the fix.
- **Dip trigger.** Close at or below EMA-24 × (1 − 0.5%), or RSI-14 ≤ 35 with the close
  bouncing up from the previous close — and only when the regime is not bearish.
- **Breakout path.** A close above the highest close of the previous 24 candles while at
  or above EMA-96 also opens a position, so a steadily rising window is not missed while
  waiting for a dip.
- **Size and exposure.** Every opening is 20% of total holdings (the minimum the rules
  allow; a round trip at that size costs 0.12% of equity in fees). At most 2 positions at
  once, total exposure (positions + pending spends) at most 50% of holdings. One add of
  +20% is allowed once a position is up at least +1% and a fresh signal fires — pyramiding
  from strength, never averaging down.

## Exits (per position)

- **Take-profit, staged.** At +1.5% gain, sell roughly half the position (the rules'
  20%-of-holdings minimum often makes this a full close at base size — accepted, it locks
  the gain). At +3%, sell everything.
- **Trailing profit lock.** Once a position's peak gain reaches +2%, sell everything when
  the gain gives back 40% of its peak.
- **Regime stop.** A close below EMA-96 × (1 − 0.5%) closes the position.
- **Time stop.** 96 steps (24 h) without reaching +0.5% gain closes the position.
- No new orders from step 280 on, so nothing is left to forced liquidation by surprise.

## The drawdown brake (the core)

Drawdown is tracked on step closes against the running equity peak:

- **≥ 0.8% — tighten.** New entries still 20%, but the dip trigger deepens to
  EMA-24 × (1 − 0.8%) and adds are disabled.
- **≥ 1.5% — freeze.** Every position is sold at the next open and no new entry is taken
  until the drawdown recovers to within 0.5% of the peak, or 48 steps pass and a
  confirmed breakout appears. Selling does not create drawdown; it caps exposure so the
  (1 − D) multiplier cannot be bled away by a trend the regime gate misread.

## Activity guarantee

An entry with no filled trade ranks below every entry that traded and wins nothing. If
by step 24 (the first 6 hours) no trade has filled and none is pending, the bot forces one
20% buy on the strongest asset by ROC (longest available lookback up to 96 candles) whose
regime is not bearish — minimum size, so the guarantee is locked in early at bounded cost
instead of being chased at the end.
