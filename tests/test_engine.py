"""Tests with synthetic data only (no network, no real customer data)."""

from __future__ import annotations

import json

import pytest

from ace_sync.ace import AceClient, update_payload_from
from ace_sync.builder import build_create_payload, client_token, map_country, map_industry
from ace_sync.config import Config, RunMode
from ace_sync.context import build_context, scrub
from ace_sync.engine import AceIndex, decide, run, select
from ace_sync.models import Action, Company, Deal, Tier
from ace_sync.planner import plan_update
from ace_sync.validate import validate


def cfg(**kw) -> Config:
    c = Config(sales_pipeline_ids=["sales"], default_owner_email="owner@example.com",
               solution_id="S-0000001")
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def deal(**kw) -> Deal:
    base = dict(
        id="1001", name="Acme Widgets - New Deal", amount=12000.0, currency="USD",
        close_date="2027-03-31", stage="sqo", pipeline="sales", deal_type="newbusiness",
        deal_source="Inbound", owner_email="ae@example.com",
        company=Company(name="Acme Widgets", domain="acme.example", industry="COMPUTER_SOFTWARE",
                        country="United States", state="CA", city="San Francisco",
                        postal_code="94105"),
    )
    base.update(kw)
    return Deal(**base)


NOTES = [
    "Discovery call. Acme needs SOC 2 Type II by Q2 because two enterprise customers asked for "
    "the report in their security questionnaire. Today they track controls manually in a "
    "spreadsheet. Contact jane@acme.example or +1 415 555 0100."
]


# -------------------------------------------------------------- selection
def test_select_rules():
    c = cfg()
    assert select(c, deal())[0]
    assert not select(c, deal(pipeline="other"))[0]
    assert not select(c, deal(deal_type="Expansion"))[0]
    assert not select(c, deal(deal_source="Partnerships"))[0]
    assert select(cfg(include_partner_deals=True), deal(deal_source="Partnerships"))[0]


# ---------------------------------------------------------------- context
def test_tier_a_from_notes_is_scrubbed():
    ctx = build_context(cfg(), deal(notes=NOTES))
    assert ctx.tier == Tier.A
    assert "SOC 2" in ctx.business_problem
    assert "@" not in ctx.business_problem and "555" not in ctx.business_problem
    assert 20 <= len(ctx.business_problem) <= 2000


def test_tier_b_from_deal_name():
    ctx = build_context(cfg(), deal(name="Acme - ISO 27001 + HIPAA"))
    assert ctx.tier == Tier.B
    assert ctx.frameworks == ["ISO 27001", "HIPAA"]
    assert "ISO 27001 and HIPAA" in ctx.business_problem


def test_tier_c_generic():
    ctx = build_context(cfg(), deal())
    assert ctx.tier == Tier.C and ctx.business_problem.startswith("Acme Widgets")


def test_scrub():
    assert scrub("mail a@b.co now") == "mail [redacted] now"


# ---------------------------------------------------------------- builder
def test_payload_is_valid_against_aws_model():
    c = cfg()
    d = deal(notes=NOTES, marketing_originated=True)
    payload, flags = build_create_payload(c, d, build_context(c, d))
    assert validate("CreateOpportunity", payload) == []
    assert payload["PartnerOpportunityIdentifier"] == "1001"
    assert payload["ClientToken"] == client_token("1001")
    assert payload["Customer"]["Account"]["Address"]["CountryCode"] == "US"
    assert payload["Project"]["ExpectedCustomerSpend"][0]["Amount"] == "1000"
    assert payload["SoftwareRevenue"]["Value"]["Amount"] == "12000"
    assert payload["Marketing"]["Source"] == "Marketing Activity"
    assert payload["LifeCycle"]["Stage"] == "Prospect"
    assert payload["OpportunityTeam"] == [{"Email": "ae@example.com"}]
    assert flags == []


def test_placeholder_postal_code_refused():
    c = cfg()
    d = deal(company=Company(name="X Co", country="IN", postal_code="110001"))
    payload, flags = build_create_payload(c, d, build_context(c, d))
    assert "PostalCode" not in payload["Customer"]["Account"]["Address"]
    assert any("placeholder" in f for f in flags)


def test_maps():
    c = cfg()
    assert map_industry(c, "HOSPITAL_HEALTH_CARE") == ("Healthcare", True)
    assert map_industry(c, "Something Odd") == ("Software and Internet", False)
    assert map_country(c, "Germany") == "DE"
    assert map_country(c, "gb") == "GB"
    assert map_country(c, None) is None


def test_validator_catches_bad_values():
    errs = validate("CreateOpportunity", {"Catalog": "AWS", "ClientToken": "t",
                                          "Customer": {"Account": {"CompanyName": "A",
                                                                   "Industry": "Nope"}}})
    assert any("Industry" in e for e in errs)


# ---------------------------------------------------------------- decide
def test_hold_rules():
    c = cfg()
    assert decide(c, deal(), None, None).action == Action.CREATE
    big = decide(c, deal(amount=20000.0), None, None)
    assert big.action == Action.HOLD and "generic" in big.reasons[0]
    no_country = decide(c, deal(company=Company(name="Y")), None, None)
    assert no_country.action == Action.HOLD


def test_involvement_cutoff():
    assert decide(cfg(cosell_cutoff=15000), deal(), None, None).involvement == "For Visibility Only"
    assert decide(cfg(), deal(), None, None).involvement == "Co-Sell"


# ---------------------------------------------------------------- planner
def current(stage="Prospect", review="Approved", close="2027-01-31"):
    return {
        "Id": "O1234567", "Arn": "arn:x", "Catalog": "AWS", "CreatedDate": "x",
        "LastModifiedDate": "2026-12-01T00:00:00Z", "RelatedEntityIdentifiers": {},
        "LifeCycle": {"Stage": stage, "ReviewStatus": review, "TargetCloseDate": close},
        "Project": {"ExpectedCustomerSpend": [{"Amount": "1000", "CurrencyCode": "USD",
                                               "Frequency": "Monthly", "TargetCompany": "AWS"}]},
        "SoftwareRevenue": {"Value": {"Amount": "12000", "CurrencyCode": "USD"}},
    }


def test_planner_forward_only_and_close_date():
    c = cfg()
    d = deal(stage="negotiation")
    ch, _, _ = plan_update(c, d, build_context(c, d), current())
    assert ch == {"LifeCycle.Stage": "Business Validation", "LifeCycle.TargetCloseDate": "2027-03-31"}
    back = deal(stage="sqo", close_date="2027-01-31")
    ch, notes, _ = plan_update(c, back, build_context(c, back), current(stage="Committed"))
    assert ch == {} and "not moved back" in notes[0]


def test_planner_rejected_and_action_required():
    c = cfg()
    d = deal(close_date="2027-01-31")
    assert plan_update(c, d, build_context(c, d), current(review="Rejected"))[0] == {}
    dn = deal(close_date="2027-01-31", notes=NOTES)
    ch, _, resubmit = plan_update(c, dn, build_context(c, dn), current(review="Action Required"))
    assert resubmit and "Project.CustomerBusinessProblem" in ch


def test_proposed_stage_map():
    c = cfg(stage_map_name="proposed")
    d = deal(stage="negotiation")
    ch, _, _ = plan_update(c, d, build_context(c, d), current())
    assert ch["LifeCycle.Stage"] == "Committed"


def test_update_payload_strips_read_only():
    p = update_payload_from(current(), {"LifeCycle.Stage": "Committed"})
    assert p["Identifier"] == "O1234567" and "Id" not in p and "Arn" not in p
    assert "ReviewStatus" not in p["LifeCycle"] and p["LifeCycle"]["Stage"] == "Committed"


# ------------------------------------------------------------ safety rails
class FakeBoto:
    def __init__(self):
        self.writes = []

    def list_opportunities(self, **kw):
        return {"OpportunitySummaries": [{"Id": "O1234567", "PartnerOpportunityIdentifier": "2002"}]}

    def get_opportunity(self, **kw):
        return current()

    def __getattr__(self, name):
        def write(**kw):
            self.writes.append(name)
            return {"Id": "O7654321"}
        return write


def test_shadow_mode_blocks_writes():
    ace = AceClient(cfg(run_mode=RunMode.SHADOW), client=FakeBoto())
    for call in (lambda: ace.create_opportunity({}), lambda: ace.update_opportunity({}),
                 lambda: ace.submit_opportunity("O1", "Co-Sell"), lambda: ace.associate_solution("O1")):
        with pytest.raises(PermissionError):
            call()
    assert ace.c.writes == []


def test_review_mode_cannot_submit_or_update():
    ace = AceClient(cfg(run_mode=RunMode.REVIEW), client=FakeBoto())
    ace.create_opportunity({})
    with pytest.raises(PermissionError):
        ace.submit_opportunity("O1", "Co-Sell")
    with pytest.raises(PermissionError):
        ace.update_opportunity({})


class FakeHubSpot:
    def __init__(self, deals):
        self.deals = deals

    def search_deals(self, *a, **k):
        return [{"id": d.id} for d in self.deals]

    def to_deal(self, raw, with_context=True):
        return next(d for d in self.deals if d.id == raw["id"])

    def update_deal(self, *a, **k):
        raise AssertionError("no HubSpot writes in shadow")


def test_end_to_end_shadow(tmp_path):
    c = cfg(output_dir=str(tmp_path))
    fake = FakeBoto()
    deals = [deal(), deal(id="2002", stage="negotiation"), deal(id="3003", pipeline="other")]
    out = run(c, FakeHubSpot(deals), AceClient(c, client=fake))
    summary = json.loads((out / "summary.json").read_text())
    assert summary["actions"] == {"CREATE": 1, "UPDATE": 1}
    assert summary["not_selected"] == 1
    assert (out / "payloads" / "1001.json").exists()
    assert fake.writes == []


def test_index_matching():
    idx = AceIndex([{"Id": "O1", "PartnerOpportunityIdentifier": "1001"},
                    {"Id": "O2", "Customer": {"Account": {"CompanyName": "Beta LLC"}}}])
    assert idx.match(deal())[0]["Id"] == "O1"
    m, how = idx.match(deal(id="9", company=Company(name="Beta LLC")))
    assert m["Id"] == "O2" and "check" in how
