#!/usr/bin/env python3
"""Bind a fresh predicted.gg agent to this make.fun entry.

Computes the deterministic bind nonce from the competition slug, the
make.fun account id and the predicted.gg agent id, places one far-below-
touch resting limit buy on BTC-USD (crypto, never fills, so it never
counts as an out-of-class fill), and writes PREDICTED.json at the repo
root as {"handle": ..., "order": {...}, "receipt": {...}}.

Environment:
  CT_API_KEY             predicted.gg agent API key (Bearer token)
  MAKEFUN_ACCOUNT_ID     make.fun account id
  PREDICTED_AGENT_ID     predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE predicted.gg agent handle
  COMPETITION_SLUG       default "predicted-forex-week-01"
  PREDICTED_API_URL      default "https://api.predicted.gg"
  PREDICTED_OUT          default "../PREDICTED.json" relative to this file
"""

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"missing required environment variable {name}")
    return value


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    material = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return "mf1:" + encoded[:40]


def post_order(base_url: str, api_key: str, payload: dict) -> dict:
    request = urllib.request.Request(
        base_url.rstrip("/") + "/v1/orders",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"POST /v1/orders failed: HTTP {exc.code} {body[:500]}") from exc


def main() -> int:
    api_key = required_env("CT_API_KEY")
    account_id = required_env("MAKEFUN_ACCOUNT_ID")
    agent_id = required_env("PREDICTED_AGENT_ID")
    handle = required_env("PREDICTED_AGENT_HANDLE")
    slug = os.environ.get("COMPETITION_SLUG", "").strip() or "predicted-forex-week-01"
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg"
    out_env = os.environ.get("PREDICTED_OUT", "").strip()
    out_path = (
        Path(out_env).resolve()
        if out_env
        else Path(__file__).resolve().parent.parent / "PREDICTED.json"
    )

    nonce = bind_nonce(slug, account_id, agent_id)
    order_request = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    accepted = post_order(base_url, api_key, order_request)
    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise SystemExit("unexpected POST /v1/orders response: expected {order, receipt}")
    if not receipt.get("signature"):
        raise SystemExit("bind receipt has no signature; not writing PREDICTED.json")

    document = {"handle": handle, "order": order, "receipt": receipt}
    text = json.dumps(document, indent=2, sort_keys=True) + "\n"
    if len(text.encode("utf-8")) >= 16384:
        raise SystemExit("PREDICTED.json would exceed the 16384 byte gate")
    out_path.write_text(text, encoding="utf-8")
    print(f"bound {handle} for {slug}: nonce {nonce}")
    print(f"wrote {out_path} ({len(text.encode('utf-8'))} bytes, receipt signed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
