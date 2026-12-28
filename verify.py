"""Local verification: grader reproduction + strategy/bind wintest.

1. Grader reproduction: run main.py twice into fresh output dirs, require
   byte-identical PREDICTED.json equal to the repo copy.
2. Bind shape: handle, mf1:<40 base32> nonce, signed receipt, <=16384 bytes.
3. Strategy wintest: bracket constants sane, slice under the 25% order cap,
   gross cap under the 5x leverage cap, symbols are crypto perps, MPPM
   sanity (steady +1% days beat one +7% day at gamma=10).
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
    if not ok:
        fails.append(name)


def mppm(rets: list[float]) -> float:
    return 365 / -9 * math.log(sum((1 + r) ** -9 for r in rets) / len(rets))


def main() -> int:
    predicted = ROOT / "PREDICTED.json"
    raw = predicted.read_bytes()
    check("predicted_size", len(raw) <= 16384, f"{len(raw)} bytes")
    doc = json.loads(raw)
    check("handle", bool(doc.get("handle")), str(doc.get("handle")))
    nonce = doc.get("order", {}).get("client_order_id", "")
    check("bind_nonce", bool(re.fullmatch(r"mf1:[a-z2-7]{40}", nonce)), nonce)
    check("receipt_signed", bool(doc.get("receipt", {}).get("signature")))
    check("receipt_agent", bool(doc.get("receipt", {}).get("agent_id")))

    outputs = []
    for _ in range(2):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "MAKEFUN_BOT_DIR": str(ROOT),
                   "MAKEFUN_OUTPUT_DIR": tmp}
            proc = subprocess.run([sys.executable, "-P", "-s", str(ROOT / "main.py")],
                                  env=env, capture_output=True, text=True, timeout=60)
            out = Path(tmp) / "PREDICTED.json"
            outputs.append(out.read_bytes() if out.exists() else b"")
            check("main_exit", proc.returncode == 0, proc.stderr.strip()[:200])
    check("grader_byte_identical", outputs[0] == outputs[1] == raw)

    sys.path.insert(0, str(ROOT))
    import bot  # noqa: E402

    check("slice_under_cap", bot.SLICE_FRAC < 0.25, str(bot.SLICE_FRAC))
    check("gross_under_leverage_cap", bot.GROSS_MAX <= 5.0, str(bot.GROSS_MAX))
    check("bracket_order", bot.STOP_ATTEMPT < 0 < bot.TRAIL_ARM < bot.TP_DAY)
    check("attempts_bounded", 1 <= bot.MAX_ATTEMPTS <= 3)
    check("symbols_crypto_perps",
          all(s.endswith("-PERP.HYPERLIQUID") for s in bot.SYMBOLS.values()))
    check("mppm_steady_beats_spike",
          mppm([0.01] * 8) > mppm([0.07] + [0.0] * 7),
          f"{mppm([0.01] * 8):.3f} vs {mppm([0.07] + [0.0] * 7):.3f}")
    check("mppm_par", abs(mppm([0.0] * 8)) < 1e-9)
    src = (ROOT / "bot.py").read_text() + (ROOT / "main.py").read_text()
    check("no_committed_key", "CT_API_KEY" in src and "agt_" not in src)
    check("atomic_state_save", "os.replace(tmp, self.state_path)" in src)
    check("tick_logs_commit8", "commit8=self.commit8" in src)
    print("FAILS:", fails if fails else "none")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
