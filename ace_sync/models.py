"""Plain data types passed between pipeline steps."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


@dataclass
class Company:
    id: str | None = None
    name: str | None = None
    domain: str | None = None
    website: str | None = None
    industry: str | None = None
    country: str | None = None
    state: str | None = None
    city: str | None = None
    postal_code: str | None = None
    street: str | None = None


@dataclass
class Deal:
    id: str
    name: str
    amount: float | None
    currency: str | None
    close_date: str | None  # YYYY-MM-DD
    stage: str | None       # HubSpot stage ID
    pipeline: str | None
    deal_type: str | None = None
    deal_source: str | None = None
    owner_email: str | None = None
    marketing_originated: bool = False
    sync_flag: bool | None = None
    closed_lost_reason: str | None = None
    next_step: str | None = None
    ace_id: str | None = None  # ACE opportunity ID stored on the deal, if any
    company: Company = field(default_factory=Company)
    notes: list[str] = field(default_factory=list)  # plain-text notes / call summaries


class Tier(str, Enum):
    A = "A"  # written from call notes
    B = "B"  # template with a framework detected
    C = "C"  # generic template


@dataclass
class Context:
    business_problem: str
    tier: Tier
    frameworks: list[str] = field(default_factory=list)
    next_steps: str | None = None


class Action(str, Enum):
    CREATE = "CREATE"
    UPDATE = "UPDATE"
    NOOP = "NOOP"
    HOLD = "HOLD"
    SKIP = "SKIP"


@dataclass
class Decision:
    deal_id: str
    deal_name: str
    action: Action
    reasons: list[str] = field(default_factory=list)   # why HOLD / SKIP
    flags: list[str] = field(default_factory=list)     # non-blocking issues
    tier: Tier | None = None
    ace_id: str | None = None
    involvement: str | None = None
    payload: dict[str, Any] | None = None
    changes: dict[str, Any] = field(default_factory=dict)
