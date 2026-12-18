"""Incident types the generator can plant.

Each Incident says three things:
  1. how the system behaves over time (conditions, retry policy, pool stats),
  2. which extra events a real incident would leave behind,
  3. the ground truth: the root cause and which tagged events are the key
     evidence an investigator should find.

`Incident` itself is the healthy baseline, so a subclass only overrides what
its incident actually changes.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from .events import Event, fmt_dur
from .simulate import BASE_VERSION, POOL_MAX, Conditions, RetryPolicy

if TYPE_CHECKING:
    from .simulate import Simulator


@dataclass
class RootCause:
    category: str  # one of INCIDENT_TYPES
    service: str  # the service where the cause lives
    summary: str
    keywords: list[str]  # terms a correct answer is expected to mention


class Incident:
    incident_type = "none"
    # Tags whose first occurrence is "key evidence", with why it matters.
    key_tags: dict[str, str] = {}

    def __init__(self, start: datetime, duration_min: int) -> None:
        self.start = start
        self.end = start + timedelta(minutes=duration_min)

    def active(self, t: datetime) -> bool:
        return self.start <= t < self.end

    # -- behaviour hooks (healthy defaults) --------------------------------

    def conditions(self, t: datetime) -> Conditions:
        return Conditions()

    def retry_policy(self) -> RetryPolicy:
        return RetryPolicy()

    def pool_stats(self, t: datetime, rng: random.Random) -> tuple[int, int, str | None]:
        return rng.randint(2, 6), 0, None

    def health_check(self, t: datetime, rng: random.Random) -> Event:
        return Event(
            t,
            "payments",
            "info",
            "upstream health check",
            {
                "upstream": "bankapi",
                "status": "ok",
                "p50": fmt_dur(rng.uniform(60, 100)),
                "p99": fmt_dur(rng.uniform(150, 260)),
            },
        )

    def extra_events(self, sim: Simulator) -> list[Event]:
        return []

    # -- ground truth -------------------------------------------------------

    def root_cause(self) -> RootCause:
        raise NotImplementedError

    def default_question(self) -> str:
        raise NotImplementedError

    def hhmm(self) -> str:
        return self.start.strftime("%H:%M")


class SlowDependency(Incident):
    """The external bank API slows down; payments, then checkout, get slow."""

    incident_type = "slow_dependency"
    key_tags = {
        "upstream_degraded": "payments' health check reports bankapi degraded",
        "slow_upstream": "charges where the bankapi call itself took over a second",
        "upstream_timeout": "payments timing out on bankapi after 5s",
    }

    def conditions(self, t: datetime) -> Conditions:
        if not self.active(t):
            return Conditions()
        return Conditions(
            bank_latency_ms=(1500.0, 4500.0), bank_degraded=True, bank_timeout_prob=0.12
        )

    def health_check(self, t: datetime, rng: random.Random) -> Event:
        if not self.active(t):
            return super().health_check(t, rng)
        return Event(
            t,
            "payments",
            "warn",
            "upstream health check",
            {
                "upstream": "bankapi",
                "status": "degraded",
                "p50": fmt_dur(rng.uniform(2000, 3200)),
                "p99": fmt_dur(rng.uniform(4500, 5000)),
            },
            tag="upstream_degraded",
        )

    def extra_events(self, sim: Simulator) -> list[Event]:
        # Red herring: an unrelated certificate warning just before the incident.
        return [
            Event(
                self.start - timedelta(seconds=40),
                "gateway",
                "warn",
                "tls certificate expires soon",
                {"cert": "api.shop.example", "days_left": 12},
                tag="herring:cert_expiry",
            )
        ]

    def root_cause(self) -> RootCause:
        return RootCause(
            "slow_dependency",
            "payments",
            "The external bank API (bankapi) that payments calls became slow and started "
            "timing out, so payment calls and therefore checkout requests became slow.",
            ["bankapi", "payments", "latency"],
        )

    def default_question(self) -> str:
        return f"Why did checkout latency spike around {self.hhmm()}?"


class BadDeploy(Incident):
    """A new checkout version throws on some orders until it is rolled back."""

    incident_type = "bad_deploy"
    new_version = "2.14.0"
    key_tags = {
        "deploy": "checkout deployed a new version right when errors began",
        "regression_error": "the new version raising KeyError in create_order",
        "rollback": "errors stopped after rolling back to the old version",
    }

    def conditions(self, t: datetime) -> Conditions:
        if not self.active(t):
            return Conditions()
        return Conditions(checkout_bug_prob=0.3, checkout_version=self.new_version)

    def extra_events(self, sim: Simulator) -> list[Event]:
        return [
            Event(
                self.start - timedelta(seconds=5),
                "checkout",
                "info",
                "deploy started",
                {"version": self.new_version, "previous": BASE_VERSION, "actor": "ci-pipeline"},
                tag="deploy",
            ),
            Event(
                self.start,
                "checkout",
                "info",
                "service started",
                {"version": self.new_version, "commit": "9f3c2ab"},
                tag="deploy",
            ),
            Event(
                self.end - timedelta(seconds=5),
                "checkout",
                "info",
                "deploy started",
                {
                    "version": BASE_VERSION,
                    "previous": self.new_version,
                    "actor": "oncall",
                    "reason": "rollback",
                },
                tag="rollback",
            ),
            # Red herring: a harmless payments deploy well before the incident.
            Event(
                self.start - timedelta(minutes=12),
                "payments",
                "info",
                "deploy started",
                {"version": "4.2.1", "previous": "4.2.0", "actor": "ci-pipeline"},
                tag="herring:other_deploy",
            ),
        ]

    def root_cause(self) -> RootCause:
        return RootCause(
            "bad_deploy",
            "checkout",
            f"Checkout version {self.new_version} introduced a bug (KeyError: 'currency' in "
            f"create_order) that made some checkout requests fail with 500 until it was "
            f"rolled back to {BASE_VERSION}.",
            ["deploy", self.new_version, "checkout", "KeyError"],
        )

    def default_question(self) -> str:
        return f"Why did checkout start returning 500 errors around {self.hhmm()}?"


class PoolExhaustion(Incident):
    """A batch job holds most inventory DB connections; requests queue and time out."""

    incident_type = "pool_exhaustion"
    key_tags = {
        "batch_start": "a batch job started on inventory when the trouble began",
        "pool_saturated": "inventory's db pool fully in use with requests waiting",
        "pool_timeout": "inventory requests timing out waiting for a db connection",
    }

    def conditions(self, t: datetime) -> Conditions:
        if not self.active(t):
            return Conditions()
        return Conditions(pool_db_wait_ms=(800.0, 4500.0), pool_timeout_prob=0.35)

    def pool_stats(self, t: datetime, rng: random.Random) -> tuple[int, int, str | None]:
        if not self.active(t):
            return super().pool_stats(t, rng)
        return POOL_MAX, rng.randint(8, 40), "pool_saturated"

    def extra_events(self, sim: Simulator) -> list[Event]:
        return [
            Event(
                self.start - timedelta(seconds=3),
                "inventory",
                "info",
                "batch job started",
                {"job": "stock-reconcile", "workers": 18, "trigger": "cron"},
                tag="batch_start",
            ),
            Event(
                self.end,
                "inventory",
                "info",
                "batch job finished",
                {
                    "job": "stock-reconcile",
                    "rows": 1843311,
                    "dur": fmt_dur((self.end - self.start).total_seconds() * 1000),
                },
                tag="batch_end",
            ),
            # Red herring: a feature-flag refresh failure in checkout.
            Event(
                self.start + timedelta(seconds=20),
                "checkout",
                "warn",
                "feature flag refresh failed, using cached flags",
                {"error": "flagsvc: context deadline exceeded"},
                tag="herring:flag_refresh",
            ),
        ]

    def root_cause(self) -> RootCause:
        return RootCause(
            "pool_exhaustion",
            "inventory",
            "A stock-reconcile batch job on inventory held most of the database connection "
            f"pool ({POOL_MAX} connections), so checkout's stock reservations waited for a "
            "connection and many timed out, returning 503.",
            ["inventory", "connection pool", "stock-reconcile"],
        )

    def default_question(self) -> str:
        return f"Why are checkout requests failing with 503 errors since about {self.hhmm()}?"


class RetryStorm(Incident):
    """A short bank blip, amplified by checkout retrying with no backoff."""

    incident_type = "retry_storm"
    blip_seconds = 20
    key_tags = {
        "trigger_blip": "the brief bankapi failure that started it",
        "retry_no_backoff": "checkout retrying payments immediately, with no backoff",
        "overload": "payments rejecting charges because its queue is full",
    }

    def retry_policy(self) -> RetryPolicy:
        # A latent misconfiguration: harmless until something fails.
        return RetryPolicy(max_attempts=5, backoff_ms=0.0)

    def conditions(self, t: datetime) -> Conditions:
        if not self.active(t):
            return Conditions()
        if t < self.start + timedelta(seconds=self.blip_seconds):
            return Conditions(bank_error_prob=1.0)
        return Conditions(payments_overload_prob=0.85)

    def extra_events(self, sim: Simulator) -> list[Event]:
        # Red herring: a few slow queries on inventory shortly before.
        rng = sim.rng
        return [
            Event(
                self.start - timedelta(seconds=120 - 7 * i),
                "inventory",
                "warn",
                "slow query",
                {"query": "list_low_stock", "dur": fmt_dur(rng.uniform(700, 1400))},
                tag="herring:slow_query",
            )
            for i in range(3)
        ]

    def root_cause(self) -> RootCause:
        return RootCause(
            "retry_storm",
            "checkout",
            f"A brief (~{self.blip_seconds}s) bankapi failure made payments calls fail; checkout "
            "retries failed payments up to 5 times with no backoff, multiplying load until "
            "payments' queue was full, so failures continued long after bankapi recovered.",
            ["retry", "backoff", "payments", "queue full"],
        )

    def default_question(self) -> str:
        return (
            f"Payment errors spiked around {self.hhmm()} and stayed high for about ten "
            "minutes, even though the bank API was only down briefly. Why?"
        )


INCIDENT_TYPES: dict[str, type[Incident]] = {
    cls.incident_type: cls for cls in (SlowDependency, BadDeploy, PoolExhaustion, RetryStorm)
}
