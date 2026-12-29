# AGENT.md: cinder-tide-crypto-y6f7 (predicted-crypto-week-02, fresh agent)

- `main.py` is the sandbox entrypoint: offline, no secrets, copies
  `PREDICTED.json` to `/output/PREDICTED.json` byte for byte.
- `bot.py` is the live bot on the entrant's machine against
  `https://api.predicted.gg` with `CT_API_KEY` + `RACE_COMMIT8` from the
  environment. Never commit keys. Every race order is tagged
  `mf1.<commit8>.<n>`; crypto perps only (`<BASE>-PERP.HYPERLIQUID`).
- `bind.py` writes `PREDICTED.json` from the far-below-touch resting
  BTC-USD bind order carrying the deterministic `mf1:<base32>` nonce.
- Strategy: strongest-trend perp (NEAR long at fresh-agent restart),
  staged-profit banking: bank each +$3,000 stage, trailing floor at
  peak-1pp, max stage loss $1,250, overall floor anchor-$1,250; DCA
  ladder tranches of growing capital at fixed leverage.
- Tag discipline (hard gate): every order on this fresh agent carries
  this final commit's commit8 tag for the whole race. No new commits
  or restarts under another tag after submission — the tagged_orders
  gate (>=80%) is scored against the submitted commit.
- Verify with `python3 verify.py` before any submission.
