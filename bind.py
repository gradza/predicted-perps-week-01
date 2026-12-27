#!/usr/bin/env python3
"""Bind-by-receipt helper for predicted-perps-week-01 (stdlib only).

Computes the deterministic bind nonce
  mf1: + base32(sha256("makefun predicted bind v1\\n<slug>\\n<account>\\n<agent>"))[:40]
places one far-below-touch resting BTC-USD limit buy (asset_class crypto,
qty 0.0001, limit 1, gtc) that never fills, and writes PREDICTED.json
{handle, order, receipt} beside this file.

Environment (never commit keys):
  PREDICTED_CRED_FILE   JSON with api_key/handle/agent_id (mode 600)
  MAKEFUN_CRED_FILE     make.fun credentials JSON (default ~/.makefun/credentials);
                        the account id is read in-process, never printed
  COMPETITION_SLUG      default predicted-perps-week-01
"""
import base64
import gzip
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

BASE = "https://api.predicted.gg"  # bind orders are excluded from tag ratio
UA = "quiet-perp-carry-bind/1.0"


def nonce(slug, account_id, agent_id):
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode()).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def makefun_account_id():
    path = os.environ.get("MAKEFUN_CRED_FILE",
                          os.path.expanduser("~/.makefun/credentials"))
    with open(path) as fh:
        cred = json.load(fh)
    entry = cred["keys"]["https://make.fun"]
    return entry["user_id"]


def post_order(api_key, body):
    req = urllib.request.Request(
        BASE + "/v1/orders", data=json.dumps(body).encode(), method="POST",
        headers={"Accept": "application/json", "User-Agent": UA,
                 "Accept-Encoding": "gzip",
                 "Content-Type": "application/json",
                 "Authorization": "Bearer " + api_key})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            if resp.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            return json.loads(raw.decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        raise RuntimeError(
            f"HTTP {exc.code}: {raw.decode(errors='replace')[:300]}")


def main():
    with open(os.environ["PREDICTED_CRED_FILE"]) as fh:
        cred = json.load(fh)
    slug = os.environ.get("COMPETITION_SLUG", "predicted-perps-week-01")
    tag = nonce(slug, makefun_account_id(), cred["agent_id"])
    accepted = post_order(cred["api_key"], {
        "client_order_id": tag,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    })
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError("unexpected bind response shape")
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "PREDICTED.json")
    with open(out, "w") as fh:
        json.dump({"handle": cred["handle"], "order": order,
                   "receipt": receipt}, fh, indent=2)
        fh.write("\n")
    print(f"bind ok handle={cred['handle']} nonce={tag} "
          f"bytes={os.path.getsize(out)}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
