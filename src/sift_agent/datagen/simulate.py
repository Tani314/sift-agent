"""A small, seeded simulation of a checkout system's traffic.

The system:

    client -> gateway -> checkout -> inventory (reserve stock, Postgres pool)
                                  -> payments  -> bankapi (external)

Each checkout request produces one log line per service it touches. Requests
to other routes only reach the gateway. Background loops log pool stats,
upstream health checks and heartbeats.

An incident never writes "the answer" directly. It changes the Conditions the
simulation runs under (latency, error rates, pool saturation, retry policy)
and adds the few events a real incident would leave behind (a deploy line, a
batch job starting). The symptoms then emerge from normal request handling,
the way they would in production.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from .events import Event, add_ms, fmt_dur

if TYPE_CHECKING:
    from .incidents import Incident

POOL_MAX = 20
BASE_VERSION = "2.13.4"
SKUS = ["SKU-1042", "SKU-2210", "SKU-3307", "SKU-4511", "SKU-5098", "SKU-6120"]
OTHER_ROUTES = [("GET", "/api/products"), ("GET", "/api/cart"), ("GET", "/api/products/{id}")]
CURRENCIES = ["USD", "USD", "USD", "EUR", "GBP"]


@dataclass
class Conditions:
    """How the system behaves at one moment. Defaults are a healthy system."""

    bank_latency_ms: tuple[float, float] = (40.0, 140.0)
    bank_degraded: bool = False  # latency above is an incident, tag slow charges
    bank_timeout_prob: float = 0.0
    bank_error_prob: float = 0.0
    payments_overload_prob: float = 0.0
    checkout_bug_prob: float = 0.0
    checkout_version: str = BASE_VERSION
    pool_db_wait_ms: tuple[float, float] = (0.0, 0.0)
    pool_timeout_prob: float = 0.0


@dataclass
class RetryPolicy:
    """Checkout's policy for retrying a failed payment call."""

    max_attempts: int = 3
    backoff_ms: float = 200.0  # first backoff; doubles each attempt. 0 = none.


class Simulator:
    def __init__(
        self,
        incident: Incident,
        start: datetime,
        minutes: int,
        rng: random.Random,
        checkout_rate: float = 1.0,
        other_rate: float = 1.5,
    ) -> None:
        self.incident = incident
        self.start = start
        self.end = start + timedelta(minutes=minutes)
        self.rng = rng
        self.checkout_rate = checkout_rate  # requests per second
        self.other_rate = other_rate
        self.events: list[Event] = []

    # -- helpers ----------------------------------------------------------

    def emit(self, event: Event) -> None:
        self.events.append(event)

    def _request_id(self) -> str:
        return f"req-{self.rng.getrandbits(48):012x}"

    def _arrivals(self, rate: float) -> list[datetime]:
        """Poisson arrivals: exponential gaps between requests."""
        times: list[datetime] = []
        t = self.start
        while True:
            t = t + timedelta(seconds=self.rng.expovariate(rate))
            if t >= self.end:
                return times
            times.append(t)

    # -- top level --------------------------------------------------------

    def run(self) -> list[Event]:
        for t in self._arrivals(self.checkout_rate):
            self.checkout_request(t)
        for t in self._arrivals(self.other_rate):
            self.other_request(t)
        self.background()
        self.events.extend(self.incident.extra_events(self))
        return self.events

    # -- request paths ----------------------------------------------------

    def other_request(self, t: datetime) -> None:
        rng = self.rng
        method, route = rng.choice(OTHER_ROUTES)
        status = 404 if rng.random() < 0.02 else 200
        dur = rng.uniform(3, 40)
        self.emit(
            Event(
                add_ms(t, dur),
                "gateway",
                "warn" if status >= 400 else "info",
                "request completed",
                {
                    "request_id": self._request_id(),
                    "http": {"method": method, "route": route, "status": status},
                    "dur": fmt_dur(dur),
                },
            )
        )

    def checkout_request(self, t: datetime) -> None:
        rng = self.rng
        cond = self.incident.conditions(t)
        rid = self._request_id()
        cursor = add_ms(t, rng.uniform(1, 3))

        status, cursor = self._inventory(cursor, rid, cond)
        attempts = 0
        if status == 200 and rng.random() < 0.01:
            status = 422
            self.emit(
                Event(
                    cursor,
                    "checkout",
                    "warn",
                    "cart validation failed",
                    {"request_id": rid, "reason": "empty_cart", "version": cond.checkout_version},
                )
            )
        if status == 200 and cond.checkout_bug_prob and rng.random() < cond.checkout_bug_prob:
            status = 500
            self.emit(self._checkout_exception(cursor, rid, cond))
        if status == 200:
            status, cursor, attempts = self._payments_with_retries(cursor, rid, cond)

        cursor = add_ms(cursor, rng.uniform(1, 4))
        total_ms = (cursor - t).total_seconds() * 1000
        level = "error" if status >= 500 else ("warn" if status >= 400 else "info")
        self.emit(
            Event(
                cursor,
                "checkout",
                level,
                "checkout finished",
                {
                    "request_id": rid,
                    "status": status,
                    "attempts": attempts,
                    "dur": fmt_dur(total_ms),
                    "version": cond.checkout_version,
                },
            )
        )
        gw_ms = total_ms + rng.uniform(1, 3)
        self.emit(
            Event(
                add_ms(t, gw_ms),
                "gateway",
                level,
                "request completed",
                {
                    "request_id": rid,
                    "http": {"method": "POST", "route": "/api/checkout", "status": status},
                    "dur": fmt_dur(gw_ms),
                },
            )
        )

    def _inventory(self, at: datetime, rid: str, cond: Conditions) -> tuple[int, datetime]:
        rng = self.rng
        if cond.pool_timeout_prob and rng.random() < cond.pool_timeout_prob:
            done = add_ms(at, 5000)
            self.emit(
                Event(
                    done,
                    "inventory",
                    "error",
                    "timed out acquiring db connection",
                    {"request_id": rid, "waited": "5s", "pool_max": POOL_MAX},
                    tag="pool_timeout",
                )
            )
            return 503, done
        db_wait = rng.uniform(*cond.pool_db_wait_ms)
        query_ms = rng.uniform(4, 25)
        if rng.random() < 0.003:  # background noise: an occasional slow query
            query_ms = rng.uniform(300, 650)
            self.emit(
                Event(
                    add_ms(at, db_wait + query_ms),
                    "inventory",
                    "warn",
                    "slow query",
                    {"request_id": rid, "query": "reserve_stock", "dur": fmt_dur(query_ms)},
                )
            )
        done = add_ms(at, db_wait + query_ms)
        self.emit(
            Event(
                done,
                "inventory",
                "info",
                "reserved stock",
                {
                    "request_id": rid,
                    "sku": rng.choice(SKUS),
                    "qty": rng.randint(1, 4),
                    "db_wait": fmt_dur(db_wait),
                    "dur": fmt_dur(db_wait + query_ms),
                },
            )
        )
        return 200, done

    def _checkout_exception(self, at: datetime, rid: str, cond: Conditions) -> Event:
        return Event(
            at,
            "checkout",
            "error",
            "unhandled exception in create_order",
            {"request_id": rid, "error": "KeyError: 'currency'", "version": cond.checkout_version},
            continuation=[
                "Traceback (most recent call last):",
                '  File "/app/checkout/handlers.py", line 88, in create_order',
                "    total = price_with_tax(cart, region=req.region)",
                '  File "/app/checkout/pricing.py", line 41, in price_with_tax',
                '    rate = TAX_RATES[cart["currency"]]',
                "KeyError: 'currency'",
            ],
            tag="regression_error",
        )

    def _payments_with_retries(
        self, at: datetime, rid: str, cond: Conditions
    ) -> tuple[int, datetime, int]:
        rng = self.rng
        policy = self.incident.retry_policy()
        cursor = at
        attempt = 1
        while True:
            status, cursor, error = self._payment_attempt(cursor, rid, attempt, cond)
            if status in (200, 402) or attempt >= policy.max_attempts:
                if status in (200, 402):
                    return status, cursor, attempt
                return 502 if status != 504 else 504, cursor, attempt
            if policy.backoff_ms:
                backoff = policy.backoff_ms * 2 ** (attempt - 1) * rng.uniform(0.5, 1.5)
            else:
                backoff = 0.0
            self.emit(
                Event(
                    cursor,
                    "checkout",
                    "warn",
                    "payment attempt failed, retrying",
                    {
                        "request_id": rid,
                        "attempt": attempt,
                        "next_attempt": attempt + 1,
                        "backoff": fmt_dur(backoff),
                        "error": error,
                        "version": cond.checkout_version,
                    },
                    tag="retry_no_backoff" if not policy.backoff_ms else None,
                )
            )
            cursor = add_ms(cursor, backoff)
            attempt += 1

    def _payment_attempt(
        self, at: datetime, rid: str, attempt: int, cond: Conditions
    ) -> tuple[int, datetime, str]:
        """One call from checkout to payments. Returns (status, done_at, error)."""
        rng = self.rng
        base = {"request_id": rid, "attempt": attempt}
        if cond.payments_overload_prob and rng.random() < cond.payments_overload_prob:
            done = add_ms(at, rng.uniform(1, 4))
            self.emit(
                Event(
                    done,
                    "payments",
                    "error",
                    "rejecting charge: queue full",
                    {
                        **base,
                        "in_flight": rng.randint(200, 260),
                        "queue_max": 200,
                        "http_status": 503,
                    },
                    tag="overload",
                )
            )
            return 503, done, "payments returned 503"
        if cond.bank_error_prob and rng.random() < cond.bank_error_prob:
            done = add_ms(at, rng.uniform(20, 60))
            self.emit(
                Event(
                    done,
                    "payments",
                    "error",
                    "upstream call failed",
                    {
                        **base,
                        "upstream": "bankapi",
                        "error": "connection reset by peer",
                        "http_status": 502,
                    },
                    tag="trigger_blip",
                )
            )
            return 502, done, "payments returned 502"
        if cond.bank_timeout_prob and rng.random() < cond.bank_timeout_prob:
            done = add_ms(at, 5000 + rng.uniform(1, 5))
            self.emit(
                Event(
                    done,
                    "payments",
                    "error",
                    "upstream call timed out",
                    {**base, "upstream": "bankapi", "timeout": "5s", "http_status": 504},
                    tag="upstream_timeout",
                )
            )
            return 504, done, "payments returned 504"

        upstream_ms = rng.uniform(*cond.bank_latency_ms)
        total_ms = upstream_ms + rng.uniform(3, 12)
        done = add_ms(at, total_ms)
        declined = rng.random() < 0.03
        self.emit(
            Event(
                done,
                "payments",
                "info",
                "charge declined" if declined else "charge approved",
                {
                    **base,
                    "amount_cents": rng.randint(500, 25000),
                    "currency": rng.choice(CURRENCIES),
                    "upstream": "bankapi",
                    "upstream_dur": fmt_dur(upstream_ms),
                    "dur": fmt_dur(total_ms),
                    "http_status": 402 if declined else 200,
                },
                tag="slow_upstream" if cond.bank_degraded and upstream_ms > 1000 else None,
            )
        )
        return (402 if declined else 200), done, ""

    # -- background loops ---------------------------------------------------

    def background(self) -> None:
        rng = self.rng
        t = self.start + timedelta(seconds=rng.uniform(0, 10))
        while t < self.end:  # inventory pool stats every 10s
            in_use, waiting, tag = self.incident.pool_stats(t, rng)
            self.emit(
                Event(
                    t,
                    "inventory",
                    "warn" if waiting else "info",
                    "db pool stats",
                    {"pool_in_use": in_use, "pool_max": POOL_MAX, "pool_waiting": waiting},
                    tag=tag,
                )
            )
            t += timedelta(seconds=10)

        t = self.start + timedelta(seconds=rng.uniform(0, 30))
        while t < self.end:  # payments health check of bankapi every 30s
            self.emit(self.incident.health_check(t, rng))
            t += timedelta(seconds=30)

        t = self.start + timedelta(seconds=rng.uniform(0, 60))
        while t < self.end:  # checkout heartbeat every 60s
            self.emit(
                Event(
                    t,
                    "checkout",
                    "info",
                    "heartbeat",
                    {
                        "version": self.incident.conditions(t).checkout_version,
                        "goroutines": rng.randint(40, 90),
                    },
                )
            )
            t += timedelta(seconds=60)
