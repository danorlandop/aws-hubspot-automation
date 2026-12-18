"""The six-step pipeline: select, gather context, build, validate, plan updates, decide.

Then, depending on run mode:
  SHADOW - write the report and the exact payloads; no write calls.
  REVIEW - create new opportunities as unsubmitted drafts for approval.
  LIVE   - create + submit, apply updates, write ACE status back to HubSpot.
"""

from __future__ import annotations

import csv
import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .ace import AceClient, update_payload_from
from .builder import build_create_payload, involvement_for, map_country
from .config import Config, RunMode
from .context import build_context
from .models import Action, Decision, Deal, Tier
from .planner import plan_update
from .validate import validate


# ---------------------------------------------------------------- 1. select
def select(cfg: Config, deal: Deal) -> tuple[bool, str | None]:
    if cfg.sales_pipeline_ids and deal.pipeline not in cfg.sales_pipeline_ids:
        return False, "not in a sales pipeline"
    if (deal.deal_type or "").strip().lower() in {t.lower() for t in cfg.excluded_deal_types}:
        return False, f"deal type '{deal.deal_type}' excluded"
    if not cfg.include_partner_deals and (deal.deal_source or "") in cfg.partner_source_values:
        return False, "partner-sourced (include_partner_deals is off)"
    return True, None


# ---------------------------------------------------------- existing match
class AceIndex:
    def __init__(self, summaries: list[dict[str, Any]]):
        self.by_id = {s["Id"]: s for s in summaries if s.get("Id")}
        self.by_partner_id: dict[str, dict[str, Any]] = {}
        self.by_name: dict[str, list[dict[str, Any]]] = {}
        for s in summaries:
            pid = s.get("PartnerOpportunityIdentifier")
            if pid:
                self.by_partner_id[str(pid)] = s
            name = (((s.get("Customer") or {}).get("Account") or {}).get("CompanyName") or "").strip().lower()
            if name:
                self.by_name.setdefault(name, []).append(s)

    def match(self, deal: Deal) -> tuple[dict[str, Any] | None, str | None]:
        if deal.ace_id and deal.ace_id in self.by_id:
            return self.by_id[deal.ace_id], "ace_id on deal"
        if deal.id in self.by_partner_id:
            return self.by_partner_id[deal.id], "partner opportunity id"
        name = (deal.company.name or "").strip().lower()
        hits = self.by_name.get(name, []) if name else []
        if len(hits) == 1 and not hits[0].get("PartnerOpportunityIdentifier"):
            return hits[0], "company name (check)"
        return None, None


# ------------------------------------------------------- 2-6 for one deal
def decide(cfg: Config, deal: Deal, ace: AceClient | None, index: AceIndex | None) -> Decision:
    ctx = build_context(cfg, deal)                                   # 2. gather context
    d = Decision(deal.id, deal.name, Action.CREATE, tier=ctx.tier,
                 involvement=involvement_for(cfg, deal))
    if deal.sync_flag is False:
        d.flags.append("deal is not flagged for sync in HubSpot")

    existing, how = index.match(deal) if index else (None, None)
    if existing:                                                     # 5. plan updates
        d.ace_id = existing["Id"]
        if how and "check" in how:
            d.flags.append(f"matched ACE record by {how}")
        current = ace.get_opportunity(existing["Id"]) if ace else existing
        changes, notes, resubmit = plan_update(cfg, deal, ctx, current)
        d.flags.extend(notes)
        review = (current.get("LifeCycle") or {}).get("ReviewStatus")
        if review == "Rejected":
            d.action, d.reasons = Action.SKIP, notes
            return d
        if not changes:
            if review == "Action Required":
                d.action, d.reasons = Action.HOLD, notes
            else:
                d.action = Action.NOOP
            return d
        d.action, d.changes = Action.UPDATE, changes
        if resubmit:
            d.flags.append("will resubmit after fixing Action Required")
        if ace:
            d.payload = update_payload_from(current, changes)
            d.payload["Catalog"] = cfg.catalog
            errs = validate("UpdateOpportunity", d.payload)
            if errs:
                d.action, d.reasons = Action.HOLD, errs
        return d

    payload, flags = build_create_payload(cfg, deal, ctx)            # 3. build
    d.payload, d.flags = payload, d.flags + flags
    errs = validate("CreateOpportunity", payload)                    # 4. validate
    reasons: list[str] = []                                          # 6. decide
    if not map_country(cfg, deal.company.country):
        reasons.append("no country in HubSpot")
    if ctx.tier == Tier.C and (deal.amount or 0) >= cfg.hold_threshold:
        reasons.append(f"generic business problem on a deal >= {cfg.hold_threshold:,.0f}")
    reasons.extend(errs)
    if reasons:
        d.action, d.reasons = Action.HOLD, reasons
    return d


# ---------------------------------------------------------------- execute
def execute(cfg: Config, d: Decision, ace: AceClient, hubspot: Any | None) -> str:
    mode = cfg.run_mode
    if mode == RunMode.SHADOW or d.action in (Action.HOLD, Action.SKIP, Action.NOOP):
        return "not sent"
    if d.action == Action.CREATE:
        opp_id = ace.create_opportunity(d.payload or {})
        d.ace_id = opp_id
        if cfg.solution_id:
            ace.associate_solution(opp_id)
        if mode == RunMode.REVIEW:
            return f"draft {opp_id} awaiting approval"
        ace.submit_opportunity(opp_id, d.involvement or "Co-Sell")
        status = f"created + submitted {opp_id}"
    else:
        if mode == RunMode.REVIEW:
            return "update not applied in REVIEW mode"
        ace.update_opportunity(d.payload or {})
        status = f"updated {d.ace_id}"
        if "will resubmit after fixing Action Required" in d.flags:
            ace.submit_opportunity(d.ace_id or "", d.involvement or "Co-Sell")
            status += " + resubmitted"
    if hubspot and mode == RunMode.LIVE:
        write_back(cfg, d, ace, hubspot)
    return status


def write_back(cfg: Config, d: Decision, ace: AceClient, hubspot: Any) -> None:
    p = cfg.hubspot
    if not d.ace_id:
        return
    opp = ace.get_opportunity(d.ace_id)
    life = opp.get("LifeCycle") or {}
    rep = ""
    try:
        team = ace.get_aws_summary(d.ace_id).get("OpportunityTeam") or []
        reps = [t for t in team if t.get("BusinessTitle") in ("AWSSalesRep", "AWSAccountOwner")]
        if reps:
            r = reps[0]
            rep = f"{r.get('FirstName', '')} {r.get('LastName', '')} <{r.get('Email', '')}>".strip()
    except Exception:  # summary is only available once AWS engages
        pass
    hubspot.update_deal(d.deal_id, {
        p.ace_id: d.ace_id,
        p.ace_review_status: life.get("ReviewStatus"),
        p.ace_stage: life.get("Stage"),
        p.ace_aws_rep: rep or None,
        p.ace_last_sync: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    })


# ------------------------------------------------------------------ report
def write_report(cfg: Config, decisions: list[Decision], skipped: list[tuple[str, str, str]],
                 results: dict[str, str]) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(cfg.output_dir) / stamp
    (out / "payloads").mkdir(parents=True, exist_ok=True)

    with open(out / "decisions.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["deal_id", "deal_name", "action", "ace_id", "tier", "involvement",
                    "reasons", "flags", "changes", "result"])
        for d in decisions:
            w.writerow([d.deal_id, d.deal_name, d.action.value, d.ace_id or "",
                        d.tier.value if d.tier else "", d.involvement or "",
                        " | ".join(d.reasons), " | ".join(d.flags),
                        ", ".join(d.changes.keys()), results.get(d.deal_id, "")])
        for deal_id, name, why in skipped:
            w.writerow([deal_id, name, "NOT_SELECTED", "", "", "", why, "", "", ""])

    for d in decisions:
        if d.payload:
            (out / "payloads" / f"{d.deal_id}.json").write_text(
                json.dumps(d.payload, indent=2, default=str), encoding="utf-8")

    counts: dict[str, int] = {}
    for d in decisions:
        counts[d.action.value] = counts.get(d.action.value, 0) + 1
    tiers: dict[str, int] = {}
    for d in decisions:
        if d.tier:
            tiers[d.tier.value] = tiers.get(d.tier.value, 0) + 1
    summary = {
        "run_mode": cfg.run_mode.value,
        "catalog": cfg.catalog,
        "stage_map": cfg.stage_map_name,
        "deals_considered": len(decisions) + len(skipped),
        "not_selected": len(skipped),
        "actions": counts,
        "business_problem_tiers": tiers,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return out


def run(cfg: Config, hubspot: Any, ace: AceClient | None, *, created_after: str | None = None,
        created_before: str | None = None, deal_ids: list[str] | None = None) -> Path:
    raw = hubspot.search_deals(created_after, created_before, deal_ids)
    index = AceIndex(ace.list_opportunities()) if ace else None
    decisions: list[Decision] = []
    skipped: list[tuple[str, str, str]] = []
    results: dict[str, str] = {}
    for r in raw:
        deal = hubspot.to_deal(r, with_context=False)
        ok, why = select(cfg, deal)                                   # 1. select
        if not ok:
            skipped.append((deal.id, deal.name, why or ""))
            continue
        deal = hubspot.to_deal(r, with_context=True)
        d = decide(cfg, deal, ace, index)
        decisions.append(d)
        if ace:
            try:
                results[d.deal_id] = execute(cfg, d, ace, hubspot)
            except Exception as exc:  # keep going; report the failure
                results[d.deal_id] = f"ERROR: {exc}"
    return write_report(cfg, decisions, skipped, results)


def decision_dict(d: Decision) -> dict[str, Any]:
    out = asdict(d)
    out["action"] = d.action.value
    out["tier"] = d.tier.value if d.tier else None
    return out
