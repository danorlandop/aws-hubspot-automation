"""Work out what should change on an ACE record that already exists.

Rules:
- Rejected records are never touched (AWS allows no edits).
- Stage only moves forward; Closed Lost always gets a reason.
- Close date and expected spend follow HubSpot.
- Action Required records get a rewritten business problem and are resubmitted,
  but only when we have something better than a generic template.
"""

from __future__ import annotations

from typing import Any

from .builder import DEFAULT_CLOSED_LOST_REASON, ace_stage, money
from .config import Config
from .models import Context, Deal, Tier

STAGE_ORDER = ["Prospect", "Qualified", "Technical Validation", "Business Validation",
               "Committed", "Launched"]
TERMINAL = {"Launched", "Closed Lost"}


def _rank(stage: str | None) -> int:
    return STAGE_ORDER.index(stage) if stage in STAGE_ORDER else -1


def plan_update(cfg: Config, deal: Deal, ctx: Context, current: dict[str, Any]) -> tuple[dict[str, Any], list[str], bool]:
    """Return (changes as dotted paths, notes, resubmit?)."""
    life = current.get("LifeCycle") or {}
    review = life.get("ReviewStatus")
    notes: list[str] = []
    changes: dict[str, Any] = {}
    resubmit = False

    if review == "Rejected":
        return {}, ["Rejected in ACE: AWS allows no edits"], False

    # stage
    cur_stage = life.get("Stage")
    new_stage = ace_stage(cfg, deal.stage)
    if new_stage and new_stage != cur_stage and cur_stage not in TERMINAL:
        if new_stage == "Closed Lost":
            changes["LifeCycle.Stage"] = "Closed Lost"
            changes["LifeCycle.ClosedLostReason"] = DEFAULT_CLOSED_LOST_REASON
        elif _rank(new_stage) > _rank(cur_stage):
            changes["LifeCycle.Stage"] = new_stage
        else:
            notes.append(f"HubSpot stage maps to {new_stage}, behind ACE {cur_stage}; not moved back")

    # close date
    if deal.close_date and deal.close_date != life.get("TargetCloseDate") and cur_stage not in TERMINAL:
        changes["LifeCycle.TargetCloseDate"] = deal.close_date

    # spend / value
    if deal.amount is not None:
        monthly = money(deal.amount / cfg.contract_months if cfg.contract_months else deal.amount)
        spend = (current.get("Project") or {}).get("ExpectedCustomerSpend") or []
        if spend and spend[0].get("Amount") != monthly:
            new_spend = [dict(spend[0], Amount=monthly)] + list(spend[1:])
            changes["Project.ExpectedCustomerSpend"] = new_spend
        sw = (current.get("SoftwareRevenue") or {}).get("Value") or {}
        if sw and sw.get("Amount") != money(deal.amount):
            changes["SoftwareRevenue.Value"] = dict(sw, Amount=money(deal.amount))

    # Action Required: rewrite the problem and resubmit
    if review == "Action Required":
        if ctx.tier in (Tier.A, Tier.B):
            changes["Project.CustomerBusinessProblem"] = ctx.business_problem
            resubmit = True
        else:
            notes.append("Action Required, no notes to write a real problem: AE must add context")

    return changes, notes, resubmit
