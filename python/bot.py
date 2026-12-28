#!/usr/bin/env python3
"""Nusantara Calm Carry - low-leverage diversified forex basket bot.

Strategy (predicted-forex-week-01, predicted.gg paper fx):
  * A fixed basket of 12 target positions across the listed major pairs
    (both venues where that spreads fill-size risk), so the >=10 fills
    gate is met by construction rather than by churn.
  * Each target is ~5% of equity in USD notional; total gross exposure is
    ~60% of equity. At 5-10% margin that uses only ~3-6% of equity as
    margin, so liquidation (which floors the MPPM score at -100) would
    need an implausible multi-sigma move across the whole basket.
  * Direction per pair follows a slow trend filter on public daily data:
    long when the last close is above its 20-day simple moving average,
    short when below. Slow signals suit a five-trading-day window scored
    by MPPM at gamma=10, which punishes variance far more than it rewards
    raw return; the basket is deliberately calm, not maximal.
  * Idempotent: a symbol whose existing position already reaches at
    least half its target notional is left alone; a smaller same-direction
    position is topped up once; an opposite-direction position is never
    flipped by this bot. Re-running the bot is therefore safe.
  * Exactly one market order per target per run, time_in_force "gtc".
    If the API refuses an order, the error is logged and that target is
    abandoned for the run - there is never a second fallback order.
  * Drawdown brakes, measured against the higher of starting cash and
    the peak equity this bot has observed: at -6% it stops adding; at
    -10% it closes every fx position it can see.
  * No orders during the daily rollover pause (16:55-17:15 New York).

predicted.gg exposes no quote endpoint, so spot prices and the trend
filter come from the public Yahoo Finance chart API (the bot carries its
own data, as the rules allow). Prices only size the orders; a small
difference versus the venue price changes notional by a fraction of a
percent, which is immaterial at this leverage.

Every live order is tagged client_order_id "mf1.<RACE_COMMIT8>.<n>" with
a monotonic counter kept in a state file OUTSIDE the repository.

Usage:
  python3 bot.py            # dry-run (default): fetch data, print plan
  python3 bot.py --live     # place the orders

Environment:
  CT_API_KEY        predicted.gg agent API key (Bearer token)
  RACE_COMMIT8      first 8 hex chars of the submitted commit (live only)
  PREDICTED_API_URL default "https://api.predicted.gg"
  BOT_STATE         state file path (default ~/.calm-carry-state.json)
"""

import argparse
import gzip
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# (predicted.gg symbol, Yahoo Finance ticker for the same pair)
BASKET = [
    ("EUR-USD.KRAKEN", "EURUSD=X"),
    ("GBP-USD.KRAKEN", "GBPUSD=X"),
    ("AUD-USD.KRAKEN", "AUDUSD=X"),
    ("USD-CAD.KRAKEN", "USDCAD=X"),
    ("USD-CHF.KRAKEN", "USDCHF=X"),
    ("EUR-USD.MASSIVE_FX", "EURUSD=X"),
    ("USD-JPY.MASSIVE_FX", "USDJPY=X"),
    ("USD-CHF.MASSIVE_FX", "USDCHF=X"),
    ("EUR-GBP.MASSIVE_FX", "EURGBP=X"),
    ("EUR-JPY.MASSIVE_FX", "EURJPY=X"),
    ("USD-CAD.MASSIVE_FX", "USDCAD=X"),
    ("USD-MXN.MASSIVE_FX", "USDMXN=X"),
]

TARGET_FRACTION = 0.05      # ~5% of equity notional per position
MAX_ORDER_FRACTION = 0.25   # venue rule: one order <= 25% of equity
TOPUP_THRESHOLD = 0.50      # top up only below 50% of target notional
BRAKE_STOP_ADDING = 0.06    # -6% drawdown: stop adding
BRAKE_CLOSE_ALL = 0.10      # -10% drawdown: close everything
SMA_DAYS = 20


# --------------------------------------------------------------------------
# HTTP helpers (stdlib only; the bot must run anywhere Python 3.11+ does)
# --------------------------------------------------------------------------

def http_json(url, api_key=None, payload=None, timeout=30):
    # Accept-Encoding gzip matters: predicted.gg drops the connection on
    # large uncompressed responses (e.g. the instruments list).
    headers = {"User-Agent": "Mozilla/5.0 (calm-carry-bot)", "Accept-Encoding": "gzip"}
    data = None
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if payload is not None else "GET"
    )
    last_error = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} from {url}: {body[:400]}") from exc
        except Exception as exc:  # transient network / truncated body: retry reads
            last_error = exc
            if payload is not None:
                raise RuntimeError(f"POST {url} failed: {exc}") from exc
            time.sleep(1 + attempt)
    raise RuntimeError(f"GET {url} failed after retries: {last_error}")


# --------------------------------------------------------------------------
# Market data (public) and sizing maths
# --------------------------------------------------------------------------

def yahoo_daily_closes(ticker):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=3mo&interval=1d"
    document = http_json(url)
    result = document["chart"]["result"][0]
    closes = [c for c in result["indicators"]["quote"][0]["close"] if c]
    if len(closes) < SMA_DAYS:
        raise RuntimeError(f"{ticker}: only {len(closes)} daily closes")
    return closes


def usd_value_per_base_unit(symbol, price, fx_prices):
    """USD value of one unit of the pair's base currency.

    price is quote-currency per base-currency. fx_prices maps a Yahoo
    ticker to its last close, used to convert cross pairs to USD.
    """
    pair = symbol.split(".")[0]
    base, quote = pair.split("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    if quote == "GBP":
        return price * fx_prices["GBPUSD=X"]
    if quote == "JPY":
        return price / fx_prices["USDJPY=X"]
    raise RuntimeError(f"no USD conversion for {symbol}")


def floor_to_increment(qty, increment):
    if increment <= 0:
        return qty
    return math.floor(qty / increment) * increment


def format_qty(qty, increment):
    if increment >= 1:
        return str(int(qty))
    decimals = max(0, -int(math.floor(math.log10(increment))))
    return f"{qty:.{decimals}f}"


# --------------------------------------------------------------------------
# State (counter + peak equity), always outside the repository
# --------------------------------------------------------------------------

def load_state(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {"counter": 0, "peak_equity": 0.0}


def save_state(path, state):
    Path(path).write_text(json.dumps(state), encoding="utf-8")


# --------------------------------------------------------------------------
# Position parsing (defensive about field names)
# --------------------------------------------------------------------------

def position_qty(position):
    for key in ("qty", "quantity", "position_qty", "net_qty", "size"):
        if position.get(key) is not None:
            try:
                return float(position[key])
            except (TypeError, ValueError):
                pass
    return 0.0


def position_side(position, qty):
    side = str(position.get("side", "")).lower()
    if side in ("long", "buy"):
        return "long"
    if side in ("short", "sell"):
        return "short"
    return "long" if qty >= 0 else "short"


def in_rollover_pause(now=None):
    ny = (now or datetime.now(ZoneInfo("America/New_York"))).astimezone(
        ZoneInfo("America/New_York")
    )
    minutes = ny.hour * 60 + ny.minute
    return 16 * 60 + 55 <= minutes < 17 * 60 + 15


# --------------------------------------------------------------------------
# Main run
# --------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="place orders (default: dry-run)")
    parser.add_argument("--dry-run", action="store_true", help="explicit dry-run (the default)")
    args = parser.parse_args()
    live = args.live and not args.dry_run

    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("missing CT_API_KEY")
    base_url = (os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg").rstrip("/")
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if live and (len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8)):
        raise SystemExit("live mode needs RACE_COMMIT8 = first 8 hex chars of the submitted commit")
    if not commit8:
        commit8 = "00000000"  # dry-run placeholder tag only, never sent
    state_path = os.environ.get("BOT_STATE", "").strip() or str(Path.home() / ".calm-carry-state.json")
    state = load_state(state_path)

    mode = "LIVE" if live else "DRY-RUN"
    print(f"[{mode}] Nusantara Calm Carry basket run")

    if live and in_rollover_pause():
        print("inside the 16:55-17:15 New York rollover pause; placing no orders")
        return 0

    account = http_json(f"{base_url}/v1/account", api_key=api_key)
    equity = float(account["equity"])
    starting_cash = float(account.get("starting_cash") or equity)
    state["peak_equity"] = max(float(state.get("peak_equity") or 0.0), equity, starting_cash)
    reference = state["peak_equity"]
    drawdown = 1.0 - equity / reference if reference > 0 else 0.0
    print(f"equity ${equity:,.2f}  reference ${reference:,.2f}  drawdown {drawdown:.2%}")

    instruments_doc = http_json(f"{base_url}/v1/instruments?asset_class=fx", api_key=api_key)
    instruments = {
        item["symbol"]: item
        for item in instruments_doc.get("items", [])
        if item.get("asset_class") == "fx"
    }
    positions_doc = http_json(f"{base_url}/v1/positions", api_key=api_key)
    positions = {}
    for position in positions_doc.get("items", []):
        symbol = position.get("symbol")
        if symbol:
            positions[symbol] = position
    print(f"fx instruments listed: {len(instruments)}  open positions: {len(positions)}")

    # Public prices + trend direction, fetched once per distinct pair.
    closes_by_ticker = {}
    for _, ticker in BASKET:
        if ticker not in closes_by_ticker:
            closes_by_ticker[ticker] = yahoo_daily_closes(ticker)
    fx_prices = {ticker: closes[-1] for ticker, closes in closes_by_ticker.items()}
    # Cross conversions may need these even if a basket leg changes.
    for ticker in ("GBPUSD=X", "USDJPY=X"):
        if ticker not in fx_prices:
            fx_prices[ticker] = yahoo_daily_closes(ticker)[-1]

    def next_tag():
        state["counter"] = int(state.get("counter") or 0) + 1
        return f"mf1.{commit8}.{state['counter']}"

    def place_order(symbol, side, qty_text):
        tag = next_tag()
        payload = {
            "client_order_id": tag,
            "symbol": symbol,
            "asset_class": "fx",
            "side": side,
            "type": "market",
            "qty": qty_text,
            "time_in_force": "gtc",
        }
        if not live:
            print(f"  would place {side} {qty_text} {symbol} tag={tag}")
            return True
        try:
            accepted = http_json(f"{base_url}/v1/orders", api_key=api_key, payload=payload)
        except RuntimeError as exc:
            # One order per target: log the refusal and move on. No retry,
            # no second order with a different time_in_force.
            print(f"  ORDER REFUSED {side} {qty_text} {symbol} tag={tag}: {exc}")
            save_state(state_path, state)
            return False
        order = accepted.get("order", {}) if isinstance(accepted, dict) else {}
        print(
            f"  placed {side} {qty_text} {symbol} tag={tag} "
            f"status={order.get('status')} filled_qty={order.get('filled_qty')}"
        )
        save_state(state_path, state)
        time.sleep(1)
        return True

    # --- drawdown brake: close everything ---------------------------------
    if drawdown >= BRAKE_CLOSE_ALL:
        print(f"drawdown {drawdown:.2%} >= {BRAKE_CLOSE_ALL:.0%}: closing all fx positions")
        for symbol, position in sorted(positions.items()):
            qty = position_qty(position)
            if qty == 0 or symbol not in instruments:
                continue
            side = "sell" if position_side(position, qty) == "long" else "buy"
            instrument = instruments[symbol]
            increment = float(instrument.get("qty_increment") or 0)
            place_order(symbol, side, format_qty(abs(qty), increment))
        save_state(state_path, state)
        return 0

    if drawdown >= BRAKE_STOP_ADDING:
        print(f"drawdown {drawdown:.2%} >= {BRAKE_STOP_ADDING:.0%}: brake on, adding nothing")
        save_state(state_path, state)
        return 0

    # --- build / top up the basket ----------------------------------------
    target_notional = min(TARGET_FRACTION, MAX_ORDER_FRACTION) * equity
    planned = 0
    for symbol, ticker in BASKET:
        instrument = instruments.get(symbol)
        if instrument is None or not instrument.get("tradable", True) or instrument.get("close_only"):
            print(f"{symbol}: not currently tradable on predicted.gg, skipping")
            continue
        closes = closes_by_ticker[ticker]
        price = closes[-1]
        sma = sum(closes[-SMA_DAYS:]) / SMA_DAYS
        direction = "long" if price >= sma else "short"
        side = "buy" if direction == "long" else "sell"
        unit_usd = usd_value_per_base_unit(symbol, price, fx_prices)
        target_qty = target_notional / unit_usd

        existing = positions.get(symbol)
        existing_qty = abs(position_qty(existing)) if existing else 0.0
        if existing and existing_qty > 0:
            existing_side = position_side(existing, position_qty(existing))
            existing_notional = existing_qty * unit_usd
            if existing_side != direction:
                print(
                    f"{symbol}: existing {existing_side} ${existing_notional:,.0f} "
                    f"opposes trend {direction}; leaving it, never flipping"
                )
                continue
            if existing_notional >= TOPUP_THRESHOLD * target_notional:
                print(
                    f"{symbol}: already {direction} ${existing_notional:,.0f} "
                    f"(>= {TOPUP_THRESHOLD:.0%} of ${target_notional:,.0f} target), no order"
                )
                continue
            order_qty = target_qty - existing_qty
            print(f"{symbol}: topping up {direction} by ${target_notional - existing_notional:,.0f}")
        else:
            order_qty = target_qty

        increment = float(instrument.get("qty_increment") or 0)
        min_qty = float(instrument.get("min_qty") or 0)
        order_qty = floor_to_increment(order_qty, increment)
        if order_qty < min_qty or order_qty <= 0:
            print(f"{symbol}: computed qty {order_qty} below min_qty {min_qty}, skipping")
            continue
        notional = order_qty * unit_usd
        if notional > MAX_ORDER_FRACTION * equity:
            print(f"{symbol}: notional ${notional:,.0f} exceeds 25% equity cap, skipping")
            continue
        print(
            f"{symbol}: price {price} vs SMA{SMA_DAYS} {sma:.5f} -> {direction}, "
            f"target ${target_notional:,.0f}"
        )
        if place_order(symbol, side, format_qty(order_qty, increment)):
            planned += 1

    save_state(state_path, state)
    print(f"done: {planned} order(s) {'placed' if live else 'planned'}; counter={state['counter']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
