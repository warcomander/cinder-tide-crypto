# AGENT.md: cinder-tide-crypto (predicted-crypto-week-02)

- `main.py` is the sandbox entrypoint: offline, no secrets, copies
  `PREDICTED.json` to `/output/PREDICTED.json` byte for byte.
- `bot.py` is the live bot on the entrant's machine against
  `https://api.predicted.gg` with `CT_API_KEY` + `RACE_COMMIT8` from the
  environment. Never commit keys. Every race order is tagged
  `mf1.<commit8>.<n>`; crypto perps only (`<BASE>-PERP.HYPERLIQUID`).
- `bind.py` writes `PREDICTED.json` from the far-below-touch resting
  BTC-USD bind order carrying the deterministic `mf1:<base32>` nonce.
- Strategy: daily strongest-trend perp, vol-scaled gross 0.8x–4.5x,
  +3% daily TP lock / -1.5% attempt stop (max 2 attempts) / trailing
  guard, flat 23:50 UTC, protect above +6% cumulative, bank above +12%.
- Verify with `python3 verify.py` before any submission.
