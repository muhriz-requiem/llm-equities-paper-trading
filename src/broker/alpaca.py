"""Alpaca paper-trading broker client."""
from __future__ import annotations

import math
import time
from collections import deque
from decimal import ROUND_DOWN, Decimal
from typing import Any, Callable

from src.agents.models import OrderPlan

PAPER_BASE_URL = "https://paper-api.alpaca.markets"

_WINDOW_SECONDS = 60.0


class RateLimiter:
    """Rolling 60-second-window rate limiter with injectable clock."""

    def __init__(self, max_per_minute: int = 200, clock: Callable[[], float] = time.monotonic):
        self.max_per_minute = max_per_minute
        self.clock = clock
        self._timestamps: deque[float] = deque()

    def acquire(self) -> float:
        now = self.clock()
        while self._timestamps and now - self._timestamps[0] >= _WINDOW_SECONDS:
            self._timestamps.popleft()
        if len(self._timestamps) >= self.max_per_minute:
            return _WINDOW_SECONDS - (now - self._timestamps[0])
        self._timestamps.append(now)
        return 0.0


class AlpacaClient:
    """Client locked to Alpaca paper trading only."""

    def __init__(self, key: str, secret: str, paper_only: bool = True):
        if not paper_only:
            raise ValueError("live trading is disabled in this system version")
        self.key = key
        self.secret = secret
        self.base_url = PAPER_BASE_URL
        self.rate_limiter = RateLimiter()

    # Transport seams -------------------------------------------------

    def _post(self, path: str, payload: dict) -> dict:
        import httpx

        self.rate_limiter.acquire()
        headers = {
            "APCA-API-KEY-ID": self.key,
            "APCA-API-SECRET-KEY": self.secret,
        }
        response = httpx.post(
            f"{self.base_url}{path}", json=payload, headers=headers, timeout=30.0
        )
        self._raise_or_pass(response, "POST", path)
        return response.json()

    def _get(self, path: str) -> list:
        import httpx

        self.rate_limiter.acquire()
        headers = {
            "APCA-API-KEY-ID": self.key,
            "APCA-API-SECRET-KEY": self.secret,
        }
        response = httpx.get(
            f"{self.base_url}{path}", headers=headers, timeout=30.0
        )
        self._raise_or_pass(response, "GET", path)
        return response.json()

    @staticmethod
    def _raise_or_pass(response: Any, method: str, path: str) -> None:
        """Re-raise HTTP errors WITH the response body attached to the log.

        ``raise_for_status()`` alone discards the body -- the one place the
        broker states WHY a request was refused (observed 2026-11-14..20:
        five straight days of 403 Forbidden on /v2/orders with the reason
        invisible, because the body never reached the log).
        """
        try:
            response.raise_for_status()
        except Exception:
            body = ""
            try:
                body = (response.text or "").strip()[:300]
            except Exception:
                pass
            print(f"broker {method} {path} -> HTTP {response.status_code}: "
                  f"{body}", flush=True)
            raise

    # Public API ------------------------------------------------------

    def submit_limit_orders(self, orders: list[OrderPlan]) -> list[dict]:
        for order in orders:
            if not isinstance(order, OrderPlan):
                raise ValueError("orders must be OrderPlan instances")
        responses = []
        for order in orders:
            if order.side == "buy":
                # Notional (dollar-amount) order: Alpaca fills exactly
                # this dollar value at market, so actual spend always
                # equals the planned budget -- a qty order would drift
                # with the price between sizing (last close) and
                # execution and could breach the cumulative equity cap.
                # Ceil to the cent so flooring can never land below the
                # Alpaca minimum notional.
                notional = math.ceil(order.quantity * order.limit_price * 100.0) / 100.0
                payload = {
                    "symbol": order.ticker,
                    "notional": f"{notional:.2f}",
                    "side": order.side,
                    "type": "market",
                    "time_in_force": order.time_in_force,
                }
            else:
                # SELLs stay quantity-based: exits must flatten the exact
                # held position, which a stale-price notional cannot
                # guarantee (a dollar sell could leave a residual or
                # oversell when the price moved since sizing).
                #
                # Fractional holdings carry up to 9 decimals, and the
                # quantity must never round UP past what is held: six
                # decimal places turned a 0.018868792 SPY position into
                # a 0.018869 request, which the broker rejected with
                # ``403 insufficient qty available`` on every run from
                # 2026-11-16 to 2026-12-02 -- and because that POST
                # raises, it aborted the entry cycle too.  Truncate
                # (never round) at Alpaca's 9-decimal limit, then print
                # the plain decimal form.
                qty = format(
                    Decimal(str(order.quantity)).quantize(
                        Decimal("0.000000001"), rounding=ROUND_DOWN
                    ).normalize(),
                    "f",
                )
                payload = {
                    "symbol": order.ticker,
                    "qty": qty,
                    "side": order.side,
                    "type": "market",
                    "time_in_force": order.time_in_force,
                }
            responses.append(self._post("/v2/orders", payload))
        return responses

    def get_account(self) -> dict:
        return self._get("/v2/account")

    def get_positions(self) -> list:
        return self._get("/v2/positions")

    def get_clock(self) -> dict:
        """Market clock: ``is_open``, ``next_open``, ``next_close``."""
        return self._get("/v2/clock")

    def get_open_orders(self) -> list:
        """Open (unfilled) orders — used to avoid duplicate submissions."""
        return self._get("/v2/orders?status=open")
