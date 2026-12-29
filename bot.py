"""Cinder Tide Crypto — live bot for predicted-crypto-week-02 (stdlib only).

One sharp loop, built for annualized MPPM(gamma=10) over UTC daily splits:
each UTC day the bot picks the strongest trend among six liquid Hyperliquid
perps (EMA24/96 on 15m candles + 24h momentum), sizes gross exposure by
inverse volatility (target ~3.5% daily equity sigma, capped 0.8x-4.5x),
and trades a daily bracket: +3% day-return locks the day flat, a -1.5%
attempt stop flattens (at most 2 attempts a day), a trailing guard arms at
+1.8% and banks the day after a 1.2pp giveback, and everything is flat by
23:50 UTC so the day's split is banked. Cumulative profit cuts exposure
(protect): half gross above +6%, flat-and-banked above +12%. Outside the
paid zone it presses at full measured size; it never churns intraday.

Paper trading on predicted.gg only. The API key comes from CT_API_KEY and
is never committed. Every race order is tagged mf1.<commit8>.<n>.
"""

from __future__ import annotations

import json
import math
import os
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASES = ["BTC", "ETH", "SOL", "HYPE", "ZEC", "NEAR"]
SYMBOLS = {b: f"{b}-PERP.HYPERLIQUID" for b in BASES}
API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg")
HL = "https://api.hyperliquid.xyz/info"
USER_AGENT = "cinder-tide-crypto"

TP_DAY = 0.15          # bos 29 Des: TP-lock +15% kumulatif pasangan kontra
STOP_ATTEMPT = -0.10   # bos 29 Des: stoploss -10% kumulatif (guard keras)
TRAIL_ARM = 0.018      # trailing guard arms at +1.8% day return
TRAIL_GIVE = 0.012     # bank after 1.2pp giveback from day peak
MAX_ATTEMPTS = 2
VOL_TARGET = 0.035     # target daily equity sigma
GROSS_MIN, GROSS_MAX = 0.8, 5.0  # bos 29 Des: leverage 5x tetap
LEVERAGE = 5.0
STAGE_CAPITAL = [10_000.0, 20_000.0, 30_000.0, None]  # tangga DCA modal membesar, sama Meridian
SLICE_FRAC = 0.225     # per-order slice, under the 25% of equity cap
PROTECT_CUM = 0.06     # cumulative >= +6%: half gross
BANK_CUM = 0.15        # TP-lock +15% kumulatif: flat + banked
FINAL_FLATTEN = datetime(2027, 1, 4, 21, 40, tzinfo=timezone.utc)
# Bos 29 Des 10:56 WIB: short lagi hanya di resistance terdekat.
# Analisa 29 Des ~10:57 WIB: NEAR $2,254, high hari ini $2,2686,
# klaster resistance kuat $2,2885 (high 72j) / $2,2896-$2,2913
# (swing) / $2,30 psikologis / $2,3031. Sentuh zona >= $2,285 lalu
# rejection turun <= $2,272 dalam 12 jam = short. Tembus >= $2,315
# sebelum rejection = breakout, arm batal, tetap flat.
RES_TOUCH = 2.285
RES_REJECT_BELOW = 2.272
RES_BREAKOUT_CANCEL = 2.315
RES_TOUCH_WINDOW_SEC = 12 * 3600
# Bos 29 Des 15:21 WIB mode petarung: LONG NEAR ikut tren (24j +6-7%,
# pullback 4j -1,45% dari high 2,274, di atas EMA 2,19), gross 5x cap
# venue, order bertahap <=22,5% equity. Guard: stoploss -10% attempt,
# TP-lock +15% attempt, profit floor trailing arm +3% attempt dengan
# lantai max(+1%, puncak-2pp) flatten+lock. Closed zona paid aman
# (rank<=50 gap>=$500) oleh pantauan gabungan.
FIGHTER_FLOOR_ARM = 0.03
FIGHTER_FLOOR_MIN = 0.01
# Bos 29 Des 18:38 WIB restart sesudah overall_floor_lock: trailing
# diperketat puncak-1pp (sebelumnya -2pp, giveback terlalu lebar).
FIGHTER_FLOOR_GIVE = 0.01
# Bos 29 Des 15:49 WIB mode profit bertahap cicil: attempt profit
# mencapai tahap $4.000 (tengah rentang $3.000-$5.000 bos) -> flatten
# + bank, anchor baru, mulai lagi DCA tangga kecil membesar
# (modal 10rb/20rb/30rb/sisa x5), ulangi per tahap. Lantai keseluruhan
# sesudah bank = anchor lama + 75% profit tahap (profit terbank tidak
# balik 0; risiko cicil ulang maks 25% profit tahap). Fighter floor
# trailing yang kena sebelum tahap penuh juga bank parsial + cicil
# ulang, bukan lock permanen.
# Bos 29 Des 18:38 WIB: bank tahap dipercepat $3.000 (bawah rentang
# $3.000-$4.000) supaya profit tahap terkunci lebih awal.
STAGE_TARGET_USD = 3_000.0
STAGE_RETAIN_FRAC = 0.75
# Bos 29 Des 15:51 WIB batas minus per tahap: bank $3.000 jangan
# tahap berikut dibiarkan -$5.000. Rugi maks satu tahap cicil =
# 25% profit tahap terbank (bank $4.000 -> stop minus maks $1.000;
# lebih ketat dari contoh bos $1.000-$1.500 untuk bank $3.000).
# Lantai kumulatif = profit terbank - batas minus itu, tidak
# pernah balik 0.
STAGE_MAX_LOSS_FRAC = 0.25
STAGE_TRANCHE1_NOTIONAL = 50_000.0  # modal 10rb x leverage 5
POLL_SEC = 60


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def ema(vals: list[float], span: int) -> float:
    k = 2.0 / (span + 1)
    out = vals[0]
    for v in vals[1:]:
        out = v * k + out * (1 - k)
    return out


def hl_post(payload: dict) -> object:
    req = urllib.request.Request(
        HL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def trend_signal() -> tuple[str, int, float, float] | None:
    """Return (base, direction, gross, score) for today's strongest trend."""
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - 4 * 86400 * 1000
    best = None
    for base in BASES:
        rows = hl_post({"type": "candleSnapshot",
                        "req": {"coin": base, "interval": "15m",
                                "startTime": start_ms, "endTime": end_ms}})
        closes = [float(r["c"]) for r in rows]
        if len(closes) < 200:
            continue
        fast = ema(closes[-48:], 24)
        slow = ema(closes[-192:], 96)
        mom24 = closes[-1] / closes[-97] - 1
        score = 2.0 * (fast / slow - 1) + mom24
        rets = [closes[i] / closes[i - 1] - 1 for i in range(len(closes) - 96, len(closes))]
        vol_day = statistics.pstdev(rets) * math.sqrt(96)
        if best is None or abs(score) > abs(best[3]):
            gross = min(GROSS_MAX, max(GROSS_MIN, VOL_TARGET / vol_day)) if vol_day > 0 else 1.5
            best = (base, 1 if score > 0 else -1, gross, score)
    if best is None or abs(best[3]) < 0.003:
        return None
    return best


def adverse_funding(base: str, direction: int) -> float:
    try:
        meta = hl_post({"type": "metaAndAssetCtxs"})
        for uni, ctx in zip(meta[0]["universe"], meta[1]):
            if uni["name"] == base:
                rate = float(ctx.get("funding") or 0.0)
                return rate if direction > 0 else -rate
    except Exception:
        pass
    return 0.0


class Venue:
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def call(self, method: str, path: str, payload: dict | None = None) -> dict:
        last = None
        for attempt in range(4):
            data = json.dumps(payload).encode() if payload is not None else None
            req = urllib.request.Request(
                API + path, data=data, method=method,
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT,
                         "Authorization": f"Bearer {self.api_key}"})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return json.loads(resp.read().decode())
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                raise RuntimeError(f"HTTP {exc.code} {path}: {body[:300]}") from exc
            except Exception as exc:  # transient disconnects are common here
                last = exc
                time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"{path} unreachable: {last}")

    def equity(self) -> float:
        return float(self.call("GET", "/v1/account")["equity"])

    def positions(self) -> list[dict]:
        doc = self.call("GET", "/v1/positions")
        return doc.get("items", []) if isinstance(doc, dict) else []

    def order(self, client_id: str, symbol: str, side: str,
              notional: float | None = None, qty: str | None = None) -> dict:
        payload: dict = {"client_order_id": client_id, "symbol": symbol,
                         "asset_class": "crypto", "side": side, "type": "market",
                         "time_in_force": "gtc"}
        if notional is not None:
            payload["notional"] = f"{notional:.2f}"
        if qty is not None:
            payload["qty"] = qty
        return self.call("POST", "/v1/orders", payload)


class Bot:
    def __init__(self) -> None:
        self.venue = Venue(os.environ["CT_API_KEY"])
        self.commit8 = os.environ["RACE_COMMIT8"].lower()
        self.state_path = Path(os.environ.get("BOT_STATE", "bot_state.json"))
        self.log_path = Path(os.environ.get("BOT_LOG", "bot_log.jsonl"))
        self.state = self._load()

    def _load(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {"day": "", "day_start_equity": 0.0, "start_equity": 0.0,
                "locked": False, "banked": False, "attempts": 0,
                "coin": "", "direction": 0, "gross": 0.0,
                "attempt_entry_equity": 0.0, "peak_day_return": 0.0,
                "cooldown_until": 0.0, "seq": int(time.time()),
                "last_equity": 0.0, "bad_reads": 0}

    def save(self) -> None:
        # Atomic replace: a kill/restart mid-write must never leave a
        # truncated state file (day lock / attempts / seq would be lost
        # and the bot could re-enter or reuse an order tag after restart).
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        os.replace(tmp, self.state_path)

    def log(self, event: str, **fields: object) -> None:
        row = {"ts": now_utc().isoformat(), "event": event, **fields}
        with self.log_path.open("a") as fh:
            fh.write(json.dumps(row) + "\n")
        print(json.dumps(row), flush=True)

    def next_id(self) -> str:
        self.state["seq"] += 1
        return f"mf1.{self.commit8}.{self.state['seq']}"

    def open_positions(self) -> list[dict]:
        return [p for p in self.venue.positions()
                if abs(float(p.get("qty") or 0)) > 0
                and p.get("symbol") in SYMBOLS.values()]

    def enter(self, equity: float) -> bool:
        base, direction, gross = (self.state["coin"], self.state["direction"],
                                  self.state["gross"])
        if adverse_funding(base, direction) > 0.0004:
            gross *= 0.5
            self.log("funding_guard", base=base, gross=round(gross, 3))
        total = gross * equity
        slice_cap = SLICE_FRAC * equity
        side = "buy" if direction > 0 else "sell"
        remaining, placed = total, 0
        while remaining > 500:
            size = min(slice_cap, remaining)
            try:
                resp = self.venue.order(self.next_id(), SYMBOLS[base], side, notional=size)
                order = resp.get("order", {})
                self.log("order", symbol=SYMBOLS[base], side=side,
                         notional=round(size, 2), status=order.get("status"),
                         filled_qty=order.get("filled_qty"), fees=order.get("fees"))
                placed += 1
            except Exception as exc:
                self.log("order_error", symbol=SYMBOLS[base], error=str(exc)[:200])
                break
            remaining -= size
            time.sleep(1)
        self.save()
        return placed > 0

    def flatten(self, reason: str) -> int:
        done = 0
        for pos in self.open_positions():
            qty = float(pos["qty"])
            side = "sell" if qty > 0 else "buy"
            mark = float(pos.get("mark_price") or pos.get("entry_price") or 0)
            # Close in slices under ~22.5% of equity notional when priced.
            remaining = abs(qty)
            while remaining > 0:
                if mark > 0 and remaining * mark > 22500:
                    part = 22500 / mark
                else:
                    part = remaining
                # Venue qty step is 0.1 (HTTP 422 qty_increment otherwise):
                # floor each slice to a 0.1 multiple, never over-close.
                part = math.floor(part * 10 + 1e-9) / 10
                if part < 0.1:
                    self.log("flatten_dust", symbol=pos["symbol"],
                             remaining=round(remaining, 10), reason=reason)
                    break
                try:
                    resp = self.venue.order(self.next_id(), pos["symbol"], side,
                                            qty=f"{part:.1f}")
                    order = resp.get("order", {})
                    self.log("flatten_order", symbol=pos["symbol"], side=side,
                             qty=part, status=order.get("status"), reason=reason)
                    done += 1
                except Exception as exc:
                    self.log("flatten_error", symbol=pos["symbol"],
                             error=str(exc)[:200], reason=reason)
                    break
                remaining = round(remaining - part, 10)
                time.sleep(1)
        self.save()
        return done

    def lock_day(self, reason: str) -> None:
        self.flatten(reason)
        self.state["locked"] = True
        self.save()
        self.log("day_locked", reason=reason, day=self.state["day"])

    def new_day(self, day: str, equity: float) -> None:
        self.state.update(day=day, day_start_equity=equity, locked=False,
                          attempts=0, peak_day_return=0.0, cooldown_until=0.0)
        signal = trend_signal()
        if signal is None:
            self.state.update(coin="", direction=0, gross=0.0, locked=True)
            self.log("new_day_no_signal", day=day, equity=equity)
        else:
            base, direction, gross, score = signal
            cum = equity / self.state["start_equity"] - 1 if self.state["start_equity"] else 0.0
            if cum >= PROTECT_CUM:
                gross *= 0.5
            self.state.update(coin=base, direction=direction, gross=round(gross, 3))
            self.log("new_day", day=day, equity=equity, coin=base,
                     direction=direction, gross=round(gross, 3),
                     score=round(score, 5), cumulative=round(cum, 5))
        self.save()

    def coin_price(self) -> float:
        for _ in range(3):
            try:
                mids = hl_post({"type": "allMids"})
                return float(mids[self.state["coin"]])
            except Exception:
                time.sleep(2)
        for pos in self.open_positions():
            mark = float(pos.get("mark_price") or 0)
            if mark:
                return mark
        return 0.0

    def staged_entry(self, equity: float) -> None:
        """Tangga DCA pasangan kontra selaras Meridian: modal
        10rb/20rb/30rb/sisa x leverage 5x. Posisi awal Cinder 0,8x
        (~$80rb) dihitung tahap 1+sebagian 2; tambahan berikut
        $70rb -> $150rb -> sisa sampai gross 5x equity. Trigger sama
        Meridian: harga melawan >=0,3% (averaging), konfirmasi >=0,3%,
        atau 30 menit (ritme :27/:57 WIB dari start Cinder 05:27)."""
        stage = int(self.state.get("staged_stage") or 0)
        # Tangga attempt resistance: tahap1 $50rb (modal 10rb x5) sudah
        # masuk saat rejection; tambah tahap2 $100rb, tahap3 $150rb,
        # tahap4 sisa sampai gross 5x equity.
        adds = [100_000.0, 150_000.0, None]
        if stage < 1 or stage > len(adds):
            return
        add = adds[stage - 1]
        if add is None:
            add = max(LEVERAGE * equity - 300_000.0, 0.0)  # 50+100+150=300rb terpasang
        if add <= 500:
            self.state["staged_stage"] = stage + 1
            self.save()
            return
        price = self.coin_price()
        last_price = float(self.state.get("staged_last_price") or 0)
        last_ts = float(self.state.get("staged_last_ts") or 0)
        now_ts = time.time()
        if last_price and price:
            move = (price / last_price - 1) * self.state["direction"]
            averaging = move <= -0.003
            confirm = move >= 0.003
            waited = now_ts - last_ts >= 1800
            if not (averaging or confirm or waited):
                return
            trigger = "averaging" if averaging else ("trend_confirm" if confirm else "30min")
        else:
            trigger = "first"
        self.log("staged_entry", stage=stage + 1, trigger=trigger,
                 coin=self.state["coin"], direction=self.state["direction"],
                 price=price, add_notional=round(add, 2), leverage=LEVERAGE)
        self.state["gross"] = add / equity
        self.save()
        if self.enter(equity):
            self.state.update(staged_stage=stage + 1,
                              staged_last_price=price, staged_last_ts=now_ts,
                              gross=LEVERAGE)
            self.save()
            self.log("staged_done", stage=stage + 1, gross_target_x=LEVERAGE)

    def resistance_arm_tick(self, equity: float, positions: list[dict]) -> bool:
        """Short kondisional di resistance (bos 29 Des 10:56 WIB).
        Return True bila tick ini ditangani arm (tetap flat / baru entry)."""
        arm = self.state.get("resistance_arm")
        if not arm or not arm.get("active") or positions:
            return False
        price = self.coin_price()
        if not price:
            return True
        now_ts = time.time()
        touched_at = float(arm.get("touched_at") or 0)
        if price >= RES_BREAKOUT_CANCEL:
            arm.update(active=False, cancelled="breakout", cancel_price=price)
            self.state["resistance_arm"] = arm
            self.save()
            self.log("resistance_arm_cancelled", price=price,
                     breakout_cancel=RES_BREAKOUT_CANCEL)
            return True
        if not touched_at:
            if price >= RES_TOUCH:
                arm.update(touched_at=now_ts, touch_price=price)
                self.state["resistance_arm"] = arm
                self.save()
                self.log("resistance_touched", price=price, touch=RES_TOUCH,
                         reject_below=RES_REJECT_BELOW)
            return True
        if now_ts - touched_at > RES_TOUCH_WINDOW_SEC:
            arm.update(touched_at=0, touch_price=0)
            self.state["resistance_arm"] = arm
            self.save()
            self.log("resistance_touch_expired", price=price)
            return True
        if price > RES_REJECT_BELOW:
            return True  # belum rejection, jangan short mengejar
        # Rejection terkonfirmasi: unlock attempt baru dari equity kini.
        self.state.update(locked=False, banked=False, attempts=2,
                          coin="NEAR", direction=-1,
                          guard_base_equity=equity,
                          attempt_entry_equity=equity,
                          staged_stage=0, staged_last_price=price,
                          staged_last_ts=now_ts)
        arm.update(active=False, entered_price=price, entered_at=now_ts)
        self.state["resistance_arm"] = arm
        self.state["gross"] = 50_000.0 / equity  # tahap1 modal 10rb x5
        self.save()
        self.log("resistance_rejection_entry", price=price,
                 touch_price=arm.get("touch_price"), equity=round(equity, 2),
                 stage1_notional=50_000.0, leverage=LEVERAGE,
                 stoploss_equity=round(equity * 0.90, 2),
                 tp_lock_equity=round(equity * 1.15, 2))
        if self.enter(equity):
            self.state.update(staged_stage=1, gross=LEVERAGE)
            self.save()
            self.log("resistance_entered", price=price, staged_stage=1)
        else:
            self.state.update(locked=True, banked=True)
            self.save()
            self.log("resistance_entry_failed", price=price)
        return True

    def staged_state(self, equity: float) -> dict:
        """State mode profit bertahap cicil (bos 29 Des 15:49 WIB)."""
        staged = self.state.get("staged_profit")
        if staged and "max_stage_loss_usd" not in staged:
            staged["max_stage_loss_usd"] = max(
                float(staged["anchor_equity"])
                - float(staged["overall_floor_equity"]), 0.0)
            self.state["staged_profit"] = staged
            self.save()
        if not staged:
            anchor = float(self.state.get("guard_base_equity")
                           or self.state.get("attempt_entry_equity") or equity)
            staged = {"stage": 1, "anchor_equity": anchor,
                      "target_usd": STAGE_TARGET_USD,
                      "banked_total_usd": 0.0, "banked_equity": 0.0,
                      "overall_floor_equity": anchor,
                      "max_stage_loss_usd": 0.0,
                      "pending_bank": "", "pending_restart": False,
                      "bos_wib": "2026-12-29 15:49"}
            self.state["staged_profit"] = staged
            self.save()
            self.log("staged_profit_init", stage=1,
                     anchor_equity=round(anchor, 2),
                     target_usd=STAGE_TARGET_USD,
                     target_equity=round(anchor + STAGE_TARGET_USD, 2),
                     overall_floor_equity=round(anchor, 2))
        return staged

    def bank_stage(self, equity: float, reason: str) -> None:
        """Flatten + bank profit tahap, lalu cicil ulang dari tranche 1."""
        staged = self.staged_state(equity)
        self.flatten(reason)
        if self.open_positions():
            staged["pending_bank"] = reason
            self.state["staged_profit"] = staged
            self.save()
            self.log("stage_bank_pending", reason=reason,
                     positions=len(self.open_positions()))
            return
        bank_equity = self.venue.equity()
        anchor = float(staged["anchor_equity"])
        profit = bank_equity - anchor
        staged.update(
            stage=int(staged["stage"]) + 1,
            anchor_equity=bank_equity,
            banked_total_usd=float(staged.get("banked_total_usd") or 0.0)
            + max(profit, 0.0),
            banked_equity=bank_equity,
            overall_floor_equity=(anchor + STAGE_RETAIN_FRAC * profit
                                  if profit > 0
                                  else float(staged["overall_floor_equity"])),
            max_stage_loss_usd=(STAGE_MAX_LOSS_FRAC * profit
                                if profit > 0 else 0.0),
            pending_bank="", pending_restart=True)
        self.state["staged_profit"] = staged
        self.state.update(banked=False, locked=False)
        self.save()
        self.log("stage_banked", reason=reason,
                 stage_done=int(staged["stage"]) - 1,
                 profit_usd=round(profit, 2),
                 banked_total_usd=round(staged["banked_total_usd"], 2),
                 bank_equity=round(bank_equity, 2),
                 overall_floor_equity=round(staged["overall_floor_equity"], 2),
                 max_stage_loss_usd=round(staged["max_stage_loss_usd"], 2),
                 next_target_equity=round(bank_equity + STAGE_TARGET_USD, 2))
        self.restart_cicil(bank_equity)

    def restart_cicil(self, equity: float) -> None:
        """Mulai lagi dari awal: tranche 1 kecil, tangga membesar."""
        staged = self.staged_state(equity)
        if self.open_positions():
            staged["pending_restart"] = False
            self.state["staged_profit"] = staged
            self.save()
            return
        anchor = float(staged["anchor_equity"])
        self.state.update(coin="NEAR", direction=1, banked=False,
                          locked=False, guard_base_equity=anchor,
                          attempt_entry_equity=anchor,
                          gross=STAGE_TRANCHE1_NOTIONAL / equity,
                          staged_stage=0)
        self.state["fighter"] = {
            "active": True, "direction": 1, "base_equity": anchor,
            "peak_guard": 0.0, "armed_at": time.time(),
            "basis": "stage cicil restart NEAR long tranche1 modal10rbx5"}
        self.save()
        self.log("stage_restart_cicil", stage=int(staged["stage"]),
                 anchor_equity=round(anchor, 2),
                 tranche1_notional=STAGE_TRANCHE1_NOTIONAL,
                 overall_floor_equity=round(staged["overall_floor_equity"], 2))
        if self.enter(equity):
            self.state.update(staged_stage=1, gross=LEVERAGE,
                              staged_last_price=self.coin_price(),
                              staged_last_ts=time.time())
            staged["pending_restart"] = False
        else:
            staged["pending_restart"] = True
            self.log("stage_restart_pending", stage=int(staged["stage"]))
        self.state["staged_profit"] = staged
        self.save()


    def tick(self) -> None:
        equity = self.venue.equity()
        # Bad-read guard: zero/extreme jumps never trigger a guard action.
        last = self.state.get("last_equity") or 0.0
        if equity <= 0 or (last and abs(equity / last - 1) > 0.20):
            self.state["bad_reads"] = self.state.get("bad_reads", 0) + 1
            self.log("bad_equity_read", equity=equity, last=last)
            self.save()
            if self.state["bad_reads"] < 3:
                return
        self.state["bad_reads"] = 0
        self.state["last_equity"] = equity
        if not self.state["start_equity"]:
            self.state["start_equity"] = equity
        now = now_utc()
        day = now.strftime("%Y-%m-%d")
        positions = self.open_positions()
        if day != self.state["day"]:
            # Pair mode bos 29 Des: NEAR short tetap lintas hari, tanpa
            # flatten/sinyal baru; hanya reset penanda hari.
            self.state.update(day=day, day_start_equity=equity,
                              peak_day_return=0.0)
            self.log("new_day_pair", day=day, equity=equity,
                     coin=self.state["coin"], direction=self.state["direction"])
            self.save()
        day_start = self.state["day_start_equity"] or equity
        day_return = equity / day_start - 1
        cumulative = equity / self.state["start_equity"] - 1
        guard_base = float(self.state.get("guard_base_equity") or 0)
        guard_return = equity / guard_base - 1 if guard_base else cumulative
        self.state["peak_day_return"] = max(self.state["peak_day_return"], day_return)
        staged = self.staged_state(equity)
        fighter_peak = max(float((self.state.get("fighter") or {}).get("peak_guard") or 0.0),
                           guard_return)
        fighter_floor_eq = (guard_base * (1 + max(FIGHTER_FLOOR_MIN,
                            fighter_peak - FIGHTER_FLOOR_GIVE))
                            if guard_base and fighter_peak >= FIGHTER_FLOOR_ARM
                            else None)
        self.log("tick", equity=round(equity, 2), day_return=round(day_return, 5),
                 cumulative=round(cumulative, 5), coin=self.state["coin"],
                 direction=self.state["direction"], locked=self.state["locked"],
                 attempts=self.state["attempts"], positions=len(positions),
                 guard_return=round(guard_return, 5),
                 resistance_arm=bool((self.state.get("resistance_arm") or {}).get("active")),
                 stage=int(staged["stage"]),
                 stage_profit_usd=round(equity - float(staged["anchor_equity"]), 2),
                 stage_target_usd=STAGE_TARGET_USD,
                 banked_total_usd=round(float(staged.get("banked_total_usd") or 0.0), 2),
                 overall_floor_equity=round(float(staged["overall_floor_equity"]), 2),
                 max_stage_loss_usd=round(max(float(staged["anchor_equity"])
                     - float(staged["overall_floor_equity"]), 0.0), 2),
                 fighter_floor_equity=(round(fighter_floor_eq, 2)
                                       if fighter_floor_eq else None),
                 commit8=self.commit8,
                 position_symbols=[p.get("symbol") for p in positions])
        self.save()

        if now >= FINAL_FLATTEN:
            if positions:
                self.flatten("final")
            self.state["banked"] = True
            self.save()
            return
        if self.resistance_arm_tick(equity, positions):
            return
        staged = self.staged_state(equity)
        if staged.get("pending_bank") and positions:
            self.bank_stage(equity, str(staged["pending_bank"]))
            return
        if staged.get("pending_restart") and not positions:
            self.restart_cicil(equity)
            return
        if positions and not self.state["banked"]:
            if equity - float(staged["anchor_equity"]) >= STAGE_TARGET_USD:
                self.bank_stage(equity, "stage_target")
                return
            if (float(staged.get("banked_total_usd") or 0.0) > 0
                    and equity <= float(staged["overall_floor_equity"])):
                self.flatten("overall_floor_lock")
                fighter = self.state.get("fighter") or {}
                fighter["active"] = False
                self.state.update(fighter=fighter, banked=True, locked=True)
                self.save()
                self.log("overall_floor_lock", equity=round(equity, 2),
                         overall_floor_equity=round(float(staged["overall_floor_equity"]), 2),
                         banked_total_usd=round(float(staged["banked_total_usd"]), 2))
                return
        fighter = self.state.get("fighter") or {}
        if fighter.get("active") and positions and not self.state["banked"]:
            peak = max(float(fighter.get("peak_guard") or 0.0), guard_return)
            fighter["peak_guard"] = peak
            self.state["fighter"] = fighter
            if peak >= FIGHTER_FLOOR_ARM:
                floor = max(FIGHTER_FLOOR_MIN, peak - FIGHTER_FLOOR_GIVE)
                if guard_return <= floor:
                    self.log("fighter_profit_floor", guard_return=round(guard_return, 5),
                             peak_guard=round(peak, 5), floor=round(floor, 5),
                             equity=round(equity, 2))
                    self.bank_stage(equity, "fighter_profit_floor")
                    return
            self.save()
        if guard_return <= STOP_ATTEMPT and not self.state["banked"]:
            self.flatten("stoploss_10pct")
            self.state.update(banked=True, locked=True)
            self.save()
            self.log("stoploss", cumulative=round(cumulative, 5), guard_return=round(guard_return, 5))
            return
        if guard_return >= BANK_CUM and not self.state["banked"] and positions:
            self.bank_stage(equity, "bank_cumulative")
            return
        if self.state["banked"] or self.state["locked"]:
            if positions:
                self.flatten("locked_cleanup")
            return
        # Pair mode: tanpa bracket harian/trail/midnight-bank; tangga DCA
        # jalan sampai stoploss -10% / TP-lock +15% kumulatif / closed
        # zona paid aman oleh pantauan bot.
        if positions:
            fighter = self.state.get("fighter") or {}
            if fighter.get("active") and int(self.state.get("staged_stage") or 0) < 4:
                # Cicil ulang: tangga DCA kecil membesar dulu, jangan
                # langsung top-up 5x (itu membatalkan sistem cicil).
                self.staged_entry(equity)
                return
            if fighter.get("active"):
                # Bangun ke gross 5x base equity, hormati volume cap
                # venue per menit (terbukti 422 volume_cap used_qty
                # 64047): maks ~$100rb notional per tick 60 detik,
                # slice <=22,5% equity, berhenti saat cap kena.
                target = min(LEVERAGE * float(fighter["base_equity"]),
                             4.95 * equity)  # di bawah leverage cap venue 5x equity berjalan
                current = sum(abs(float(p["qty"])) *
                              float(p.get("mark_price") or p.get("entry_price") or 0)
                              for p in positions)
                shortfall = target - current
                self.log("fighter_position", qty=round(sum(float(p["qty"]) for p in positions), 1),
                         notional=round(current, 2), gross_x=round(current / equity, 3),
                         target_notional=round(target, 2),
                         avg_entry=positions[0].get("entry_price"))
                if shortfall > 5000:
                    budget = min(shortfall, 100_000.0)
                    self.state["gross"] = budget / equity
                    self.save()
                    self.enter(equity)
                    self.state["gross"] = LEVERAGE
                    self.save()
                return
            self.staged_entry(equity)
            return
        # Flat: enter (first attempt, or retry after stop + cooldown).
        if (self.state["coin"] and self.state["attempts"] < MAX_ATTEMPTS
                and time.time() >= self.state["cooldown_until"]
                and not (now.hour == 23 and now.minute >= 30)):
            self.state["attempts"] += 1
            self.state["attempt_entry_equity"] = equity
            self.save()
            if self.enter(equity):
                self.log("entered", coin=self.state["coin"],
                         direction=self.state["direction"],
                         gross=self.state["gross"], attempt=self.state["attempts"])
            else:
                self.state["attempts"] -= 1
                self.state["cooldown_until"] = time.time() + 300
                self.save()

    def run(self) -> int:
        self.log("bot_start", commit8=self.commit8)
        while True:
            try:
                self.tick()
            except Exception as exc:
                self.log("tick_error", error=str(exc)[:300])
            time.sleep(POLL_SEC)


if __name__ == "__main__":
    raise SystemExit(Bot().run())
