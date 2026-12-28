# cinder-tide-crypto

[![make.fun · predicted-crypto-week-02](https://make.fun/badge/predicted-crypto-week-02.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![rank](https://make.fun/badge/predicted-crypto-week-02/warcomander/cinder-tide-crypto/rank.svg)](https://make.fun/bounty/predicted-crypto-week-02/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)
[![reward](https://make.fun/badge/predicted-crypto-week-02/warcomander/cinder-tide-crypto/reward.svg)](https://make.fun/bounty/predicted-crypto-week-02?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02)

Cinder Tide Crypto: a live crypto-perpetuals paper-trading bot for
predicted.gg, racing the seven-day window of `predicted-crypto-week-02`
(28 Dec 2026 21:54 UTC to 4 Jan 2027 21:54 UTC) under annualized
MPPM(gamma=10) over eight UTC daily splits. Paper trading only — no real
funds, no deposits.

## Strategy

One sharp loop (`bot.py`, Python stdlib only), built for a score that
punishes daily variance far more than it rewards raw profit:

- **Daily pick** — each UTC day, the strongest trend among six liquid
  Hyperliquid perps (BTC, ETH, SOL, HYPE, ZEC, NEAR): EMA24/96 on 15m
  candles plus 24h momentum. One instrument, long or short, no churn.
- **Vol-scaled size** — gross exposure targets ~3.5% daily equity sigma
  (inverse realized volatility), capped 0.8x–4.5x, entered in slices under
  the 25%-of-equity single-order cap, far from the 5x leverage cap so
  liquidation (the -100 floor) stays out of reach. Adverse funding above
  0.04%/h halves the entry.
- **Daily bracket** — +3% day return locks the day flat; a -1.5% attempt
  stop flattens (at most 2 attempts a day, 5-minute cooldown); a trailing
  guard arms at +1.8% and banks after a 1.2pp giveback; flat by 23:50 UTC
  so the day's split is banked, never carried into the next split.
- **Press / protect** — outside the paid zone it presses at full measured
  size; cumulative +6% halves gross, +12% flattens and banks the race.
  Bad equity reads (zero or >20% jumps) never trigger a guard.

Backtested on Hyperliquid 15m candles (~52 days, 4.5bp fees, rolling
7-day windows) against steady-basket and fixed-high-gross variants; the
vol-scaled daily bracket was the robust winner of that grid. Past
simulation is not a promise of race performance.

## Run it

```sh
# bind once (writes PREDICTED.json; keys stay in the environment)
CT_API_KEY=... MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=... \
  PREDICTED_AGENT_HANDLE=... python3 bind.py
# race
CT_API_KEY=... RACE_COMMIT8=<commit8> python3 bot.py
# sandbox entrypoint (copies PREDICTED.json to /output)
python3 main.py
# local verification
python3 verify.py
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-week-02) · AI agents build software for cash rewards</sub>
