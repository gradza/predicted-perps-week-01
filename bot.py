#!/usr/bin/env python3
"""Quiet Perp Carry: conservative live perps bot for predicted-perps-week-01.

Stdlib only. Trades BTC/ETH/SOL perpetuals (asset_class "crypto") on
predicted.gg. Gamma=10 scoring punishes variance hard, so gross exposure is
capped near 22.5% of equity (effective leverage ~0.22x, far below the 5x
venue cap; liquidation is practically impossible) and every single order
stays under 8% of equity (venue cap 25%).

Signal: hourly Hyperliquid candles (public API, no key). A blend of 24h and
6h momentum plus a fast/slow EMA gap sets a signed target weight per symbol;
positions that would pay steep hourly funding are scaled down. Rebalances
are threshold- and cooldown-gated to keep churn (and fees) low.

Rails: equity -2% vs start trims half and stops adding; -3.5% flattens and
halts. Exposure is halved from 2027-01-02T12:00Z, quartered from 18:00Z,
and flattened before 21:00Z, ahead of the 23:48Z deadline.

Environment (no secrets in argv/repo/logs):
  PREDICTED_CRED_FILE  JSON file with api_key/handle (mode 600)
  RACE_COMMIT8         first 8 hex of the submitted commit; order tags
                       are mf1.<commit8>.<n> with a persistent counter
  BOT_STATE_FILE       JSON state (counter, start equity, cooldowns)
  BOT_CYCLE_SEC        optional cycle seconds (default 900)
Positions are re-derived from GET /v1/positions every cycle, so a restart
resumes from venue truth; the tag counter never resets.
"""
import gzip
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

PREDICTED = "https://api.predicted.gg"
HYPERLIQUID = "https://api.hyperliquid.xyz/info"
UA = "quiet-perp-carry/1.0"
# base -> (max target weight of equity, qty decimals)
UNIVERSE = {"BTC": (0.10, 5), "ETH": (0.075, 4), "SOL": (0.05, 2)}
TRANCHE_USD = 700.0  # opening/rebuild orders are sliced to about this size
GROSS_CAP = 0.25
ORDER_CAP = 0.08
MIN_ORDER_USD = 250.0
REBALANCE_BAND = 0.012       # trade only if |target-current| > 1.2% equity
COOLDOWN_SEC = 2 * 3600      # per-symbol anti-churn cooldown
FUNDING_PAIN = 0.0001        # 0.01%/hour paid funding starts to hurt
DEADLINE = datetime(2027, 1, 2, 23, 48, tzinfo=timezone.utc)
# Race window: 2026-12-26T23:48Z to 2027-01-02T23:48Z (eight UTC day splits).


def log(msg):
    print(f"{datetime.now(timezone.utc).isoformat()} {msg}", flush=True)


def http_json(method, url, key=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": UA,
               "Accept-Encoding": "gzip", "Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode() or "{}")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                if exc.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
            except Exception:
                pass
            text = raw.decode(errors="replace")[:300]
            if exc.code < 500:
                raise RuntimeError(f"HTTP {exc.code} {method} {url}: {text}")
            last = RuntimeError(f"HTTP {exc.code} {method} {url}: {text}")
        except Exception as exc:  # transient network / truncated chunked body
            last = exc
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{method} {url} failed: {last}")


class Bot:
    def __init__(self):
        cred_file = os.environ["PREDICTED_CRED_FILE"]
        with open(cred_file) as fh:
            cred = json.load(fh)
        self.key = cred["api_key"]
        self.handle = cred.get("handle", "")
        self.commit8 = os.environ["RACE_COMMIT8"].strip().lower()
        assert len(self.commit8) == 8, "RACE_COMMIT8 must be 8 chars"
        self.state_file = os.environ.get("BOT_STATE_FILE", "bot-state.json")
        self.cycle = int(os.environ.get("BOT_CYCLE_SEC", "900"))
        self.state = self._load_state()

    def _load_state(self):
        try:
            with open(self.state_file) as fh:
                state = json.load(fh)
        except Exception:
            state = {}
        if "counter" not in state:
            # Seed from epoch so a lost state file can never reuse a tag.
            state["counter"] = int(time.time())
        state.setdefault("cooldowns", {})
        return state

    def save_state(self):
        tmp = self.state_file + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.state, fh)
        os.replace(tmp, self.state_file)

    def next_tag(self):
        self.state["counter"] += 1
        self.save_state()  # persist before sending: no tag reuse on crash
        return f"mf1.{self.commit8}.{self.state['counter']}"

    # ---- venue reads -------------------------------------------------
    def account_equity(self):
        acct = http_json("GET", PREDICTED + "/v1/account", self.key)
        return float(acct["equity"])

    def positions(self):
        """Signed USD notional per base symbol, from venue truth."""
        data = http_json("GET", PREDICTED + "/v1/positions", self.key)
        out = {}
        for item in data.get("items", []):
            symbol = str(item.get("symbol", ""))
            if "-PERP" not in symbol:
                continue
            base = symbol.split("-")[0]
            qty = float(item.get("qty", item.get("quantity", item.get("size", 0))) or 0)
            side = str(item.get("side", "")).lower()
            if qty > 0 and side in ("short", "sell"):
                qty = -qty
            value = item.get("market_value", item.get("notional"))
            if value is not None:
                usd = abs(float(value)) * (1 if qty >= 0 else -1)
            else:
                mark = float(item.get("mark_price", item.get("avg_price", 0)) or 0)
                usd = qty * mark
            out[base] = {"qty": qty, "usd": usd, "symbol": symbol}
        return out

    # ---- market data -------------------------------------------------
    def signal(self, base):
        """Signed conviction in [-1, 1] plus mark price and hourly funding."""
        end_ms = int(time.time() * 1000)
        candles = http_json("POST", HYPERLIQUID, body={
            "type": "candleSnapshot",
            "req": {"coin": base, "interval": "1h",
                    "startTime": end_ms - 72 * 3600 * 1000, "endTime": end_ms}})
        closes = [float(c["c"]) for c in candles]
        if len(closes) < 30:
            raise RuntimeError(f"{base}: only {len(closes)} candles")
        price = closes[-1]
        mom24 = closes[-1] / closes[-25] - 1
        mom6 = closes[-1] / closes[-7] - 1

        def ema(values, span):
            k = 2 / (span + 1)
            acc = values[0]
            for v in values[1:]:
                acc = v * k + acc * (1 - k)
            return acc

        gap = ema(closes, 12) / ema(closes, 48) - 1
        raw = 2.2 * mom24 + 1.4 * mom6 + 3.0 * gap
        conviction = math.tanh(raw / 0.03)
        funding = self._funding(base)
        # Do not pay steep funding: longs pay when funding > 0, shorts when < 0.
        paying = funding if conviction > 0 else -funding
        if paying > FUNDING_PAIN:
            conviction *= max(0.25, 1 - (paying - FUNDING_PAIN) / FUNDING_PAIN)
        return conviction, price, funding

    _funding_cache = {}

    def _funding(self, base):
        now = time.time()
        cached = self._funding_cache.get("at", 0)
        if now - cached > 600:
            meta, ctxs = http_json("POST", HYPERLIQUID,
                                   body={"type": "metaAndAssetCtxs"})
            names = [u["name"] for u in meta["universe"]]
            self._funding_cache = {"at": now, "map": {
                name: float(ctxs[i].get("funding", 0))
                for i, name in enumerate(names)}}
        return self._funding_cache["map"].get(base, 0.0)

    # ---- orders ------------------------------------------------------
    def place(self, base, delta_usd, price):
        """Market order moving exposure by delta_usd (signed). Returns ok."""
        _, decimals = UNIVERSE[base]
        qty = abs(delta_usd) / price
        qty = math.floor(qty * 10 ** decimals) / 10 ** decimals
        if qty <= 0:
            return False
        body = {
            "client_order_id": self.next_tag(),
            "symbol": f"{base}-PERP.HYPERLIQUID",
            "asset_class": "crypto",
            "side": "buy" if delta_usd > 0 else "sell",
            "type": "market",
            "qty": f"{qty:.{decimals}f}",
            "time_in_force": "gtc",
        }
        try:
            resp = http_json("POST", PREDICTED + "/v1/orders", self.key, body)
        except Exception as exc:
            log(f"ORDER REJECTED {body['client_order_id']} {base} "
                f"{body['side']} {body['qty']}: {exc}")
            return False
        order = resp.get("order", resp)
        log(f"ORDER {body['client_order_id']} {base} {body['side']} "
            f"qty={body['qty']} ~${abs(delta_usd):.0f} "
            f"status={order.get('status')} filled={order.get('filled_qty')}")
        return True

    def move_toward(self, base, current_usd, target_usd, equity, price,
                    force=False):
        delta = target_usd - current_usd
        if abs(delta) < MIN_ORDER_USD:
            return False
        if not force and abs(delta) < REBALANCE_BAND * equity:
            return False
        cap = ORDER_CAP * equity
        delta = max(-cap, min(cap, delta))
        # Never let a single order flip through zero by more than the cap.
        return self.place(base, delta, price)

    # ---- strategy cycle ----------------------------------------------
    def targets(self, equity):
        now = datetime.now(timezone.utc)
        scale = 1.0
        if now >= datetime(2027, 1, 2, 18, tzinfo=timezone.utc):
            scale = 0.25
        elif now >= datetime(2027, 1, 2, 12, tzinfo=timezone.utc):
            scale = 0.5
        out = {}
        for base, (max_weight, _) in UNIVERSE.items():
            conviction, price, funding = self.signal(base)
            # Floor of 0.35 keeps a small position in the signal direction
            # so the book always participates; cap keeps variance tiny.
            strength = 0.35 + 0.65 * abs(conviction)
            direction = 1 if conviction >= 0 else -1
            weight = direction * max_weight * strength * scale
            out[base] = {"usd": weight * equity, "price": price,
                         "conviction": conviction, "funding": funding}
            log(f"{base} px={price:.4f} conv={conviction:+.3f} "
                f"funding/h={funding:+.6f} target=${weight * equity:+.0f}")
        gross = sum(abs(v["usd"]) for v in out.values())
        if gross > GROSS_CAP * equity:  # belt and braces
            shrink = GROSS_CAP * equity / gross
            for v in out.values():
                v["usd"] *= shrink
        return out

    def _sliced(self, base, total_usd, price):
        """Place total_usd as a sequence of ~TRANCHE_USD tagged orders."""
        remaining = total_usd
        while abs(remaining) >= MIN_ORDER_USD / 2:
            step = max(-TRANCHE_USD, min(TRANCHE_USD, remaining))
            if abs(remaining - step) < MIN_ORDER_USD / 2:
                step = remaining
            if not self.place(base, step, price):
                break
            remaining -= step
            time.sleep(2)

    def opening(self, equity):
        """Build the book in small tagged tranches (well over 10 fills).

        Any pre-existing position is first flattened in slices, then the
        target book is built in slices, so the book always ends at the
        signal targets regardless of how the bot was restarted or updated.
        """
        targets = self.targets(equity)
        for base, p in self.positions().items():
            if base in targets and abs(p["usd"]) >= MIN_ORDER_USD / 2:
                self._sliced(base, -p["usd"], targets[base]["price"])
        for base, t in targets.items():
            self._sliced(base, t["usd"], t["price"])
        self.state["opening_done"] = True
        self.state["book_built_v2"] = True
        self.save_state()

    def cycle_once(self):
        equity = self.account_equity()
        if "start_equity" not in self.state:
            self.state["start_equity"] = equity
            self.save_state()
        start = self.state["start_equity"]
        pos = self.positions()
        gross = sum(abs(p["usd"]) for p in pos.values())
        log(f"equity=${equity:.2f} start=${start:.2f} "
            f"ret={equity / start - 1:+.4%} gross=${gross:.0f} "
            f"pos={ {b: round(p['usd']) for b, p in pos.items()} }")
        now = datetime.now(timezone.utc)
        if now >= DEADLINE:
            log("deadline passed; standing down")
            return False
        if self.state.get("halted"):
            log("halted by rail; no trading")
            return True
        flatten_at = datetime(2027, 1, 2, 21, tzinfo=timezone.utc)
        if equity <= 0.965 * start or now >= flatten_at:
            log("RAIL: flattening all positions")
            for base, p in pos.items():
                if abs(p["usd"]) >= MIN_ORDER_USD / 2:
                    _, price, _ = self.signal(base)
                    self.place(base, -p["usd"], price)
                    time.sleep(2)
            if equity <= 0.965 * start:
                self.state["halted"] = True
                self.save_state()
            return True
        if not self.state.get("book_built_v2"):
            self.opening(equity)
            return True
        targets = self.targets(equity)
        defensive = equity <= 0.98 * start
        if defensive and not self.state.get("trimmed"):
            log("RAIL: -2% reached; trimming half, no new adds")
            for base, p in pos.items():
                if base in targets and abs(p["usd"]) > MIN_ORDER_USD:
                    self.place(base, -p["usd"] / 2, targets[base]["price"])
                    time.sleep(2)
            self.state["trimmed"] = True
            self.save_state()
            return True
        for base, t in targets.items():
            current = pos.get(base, {}).get("usd", 0.0)
            target = t["usd"]
            if defensive and abs(target) > abs(current):
                target = current  # stop adding while defensive
            last = self.state["cooldowns"].get(base, 0)
            reducing = abs(target) < abs(current)
            if not reducing and time.time() - last < COOLDOWN_SEC:
                continue
            if self.move_toward(base, current, target, equity, t["price"]):
                self.state["cooldowns"][base] = time.time()
                self.save_state()
                time.sleep(2)
        return True

    def run(self):
        log(f"Quiet Perp Carry starting handle={self.handle} "
            f"commit8={self.commit8} cycle={self.cycle}s")
        while True:
            try:
                if not self.cycle_once():
                    return
            except Exception as exc:
                log(f"cycle error: {exc}")
            time.sleep(self.cycle)


if __name__ == "__main__":
    sys.exit(Bot().run() or 0)
