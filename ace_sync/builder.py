"""Build the ACE CreateOpportunity request from a HubSpot deal."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .config import Config
from .models import Context, Deal

# HubSpot's default company "industry" values -> ACE industries.
DEFAULT_INDUSTRY_MAP = {
    "COMPUTER_SOFTWARE": "Software and Internet",
    "INTERNET": "Software and Internet",
    "INFORMATION_TECHNOLOGY_AND_SERVICES": "Software and Internet",
    "COMPUTER_NETWORK_SECURITY": "Software and Internet",
    "COMPUTER_HARDWARE": "Computers and Electronics",
    "CONSUMER_ELECTRONICS": "Computers and Electronics",
    "SEMICONDUCTORS": "Computers and Electronics",
    "HOSPITAL_HEALTH_CARE": "Healthcare",
    "MEDICAL_PRACTICE": "Healthcare",
    "MEDICAL_DEVICES": "Healthcare",
    "HEALTH_WELLNESS_AND_FITNESS": "Healthcare",
    "MENTAL_HEALTH_CARE": "Healthcare",
    "PHARMACEUTICALS": "Life Sciences",
    "BIOTECHNOLOGY": "Life Sciences",
    "FINANCIAL_SERVICES": "Financial Services",
    "BANKING": "Financial Services",
    "INSURANCE": "Financial Services",
    "INVESTMENT_MANAGEMENT": "Financial Services",
    "ACCOUNTING": "Financial Services",
    "CAPITAL_MARKETS": "Financial Services",
    "VENTURE_CAPITAL_PRIVATE_EQUITY": "Financial Services",
    "EDUCATION_MANAGEMENT": "Education",
    "HIGHER_EDUCATION": "Education",
    "PRIMARY_SECONDARY_EDUCATION": "Education",
    "E_LEARNING": "Education",
    "GOVERNMENT_ADMINISTRATION": "Government",
    "DEFENSE_SPACE": "Aerospace",
    "AVIATION_AEROSPACE": "Aerospace",
    "AUTOMOTIVE": "Automotive",
    "TELECOMMUNICATIONS": "Telecommunications",
    "WIRELESS": "Telecommunications",
    "RETAIL": "Retail",
    "CONSUMER_GOODS": "Consumer Goods",
    "FOOD_BEVERAGES": "Consumer Goods",
    "MARKETING_AND_ADVERTISING": "Marketing and Advertising",
    "MEDIA_PRODUCTION": "Media and Entertainment",
    "ENTERTAINMENT": "Media and Entertainment",
    "PUBLISHING": "Media and Entertainment",
    "COMPUTER_GAMES": "Gaming",
    "HOSPITALITY": "Hospitality",
    "LEISURE_TRAVEL_TOURISM": "Travel",
    "LOGISTICS_AND_SUPPLY_CHAIN": "Transportation and Logistics",
    "TRANSPORTATION_TRUCKING_RAILROAD": "Transportation and Logistics",
    "REAL_ESTATE": "Real Estate and Construction",
    "CONSTRUCTION": "Real Estate and Construction",
    "MANUFACTURING": "Manufacturing",
    "MACHINERY": "Manufacturing",
    "OIL_ENERGY": "Energy - Oil and Gas",
    "UTILITIES": "Energy - Power and Utilities",
    "RENEWABLES_ENVIRONMENT": "Energy - Power and Utilities",
    "MINING_METALS": "Mining",
    "FARMING": "Agriculture",
    "NON_PROFIT_ORGANIZATION_MANAGEMENT": "Non-Profit Organization",
    "MANAGEMENT_CONSULTING": "Professional Services",
    "LEGAL_SERVICES": "Professional Services",
    "STAFFING_AND_RECRUITING": "Professional Services",
    "HUMAN_RESOURCES": "Professional Services",
    "WHOLESALE": "Wholesale and Distribution",
}

DEFAULT_CLOSED_LOST_REASON = "Other"


def map_industry(cfg: Config, value: str | None) -> tuple[str, bool]:
    """Return (ACE industry, mapped?)."""
    if not value:
        return cfg.industry_fallback, False
    table = {**DEFAULT_INDUSTRY_MAP, **cfg.industry_map}
    key = value.strip().upper().replace(" ", "_").replace("&", "AND")
    if value in table:
        return table[value], True
    if key in table:
        return table[key], True
    return cfg.industry_fallback, False


def map_country(cfg: Config, value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip()
    if v in cfg.country_map:
        return cfg.country_map[v]
    if len(v) == 2 and v.isalpha():
        return v.upper()
    try:
        import pycountry

        return pycountry.countries.lookup(v).alpha_2
    except (LookupError, ImportError):
        return None


def website_url(domain: str | None, website: str | None) -> str | None:
    raw = (website or domain or "").strip()
    if not raw:
        return None
    raw = re.sub(r"^https?://", "", raw, flags=re.I).strip("/")
    raw = re.sub(r"^www\.", "", raw, flags=re.I)
    return f"https://{raw}" if raw else None


def client_token(deal_id: str) -> str:
    """Stable per deal, so re-running a create never makes a duplicate."""
    return "hubspot-deal-" + hashlib.sha256(deal_id.encode()).hexdigest()[:32]


def ace_stage(cfg: Config, hubspot_stage: str | None) -> str | None:
    if not hubspot_stage:
        return None
    key = cfg.hubspot_stage_aliases.get(hubspot_stage, hubspot_stage)
    return cfg.stage_map.get(key)


def money(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".") if x else "0"


def involvement_for(cfg: Config, deal: Deal) -> str:
    amount = deal.amount or 0
    return "Co-Sell" if amount >= cfg.cosell_cutoff else "For Visibility Only"


def build_create_payload(cfg: Config, deal: Deal, ctx: Context) -> tuple[dict[str, Any], list[str]]:
    """Return (CreateOpportunity kwargs, flags)."""
    flags: list[str] = []
    co = deal.company
    company_name = (co.name or deal.name.split(" - ")[0]).strip()[:120]

    industry, mapped = map_industry(cfg, co.industry)
    if not mapped:
        flags.append(f"industry '{co.industry or ''}' not mapped -> {industry}")

    address: dict[str, Any] = {}
    country = map_country(cfg, co.country)
    if country:
        address["CountryCode"] = country
    if co.state:
        address["StateOrRegion"] = co.state.strip()
    if co.city:
        address["City"] = co.city.strip()[:255]
    if co.street:
        address["StreetAddress"] = co.street.strip()[:255]
    pc = (co.postal_code or "").strip()
    if pc and pc not in cfg.placeholder_postal_codes:
        address["PostalCode"] = pc[:20]
    elif pc:
        flags.append(f"placeholder postal code {pc} not sent")
    else:
        flags.append("no postal code")

    account: dict[str, Any] = {"CompanyName": company_name, "Industry": industry, "Address": address}
    url = website_url(co.domain, co.website)
    if url:
        account["WebsiteUrl"] = url
    else:
        flags.append("no website")

    amount = deal.amount or 0.0
    currency = (deal.currency or cfg.default_currency).upper()
    monthly = amount / cfg.contract_months if cfg.contract_months else amount

    project: dict[str, Any] = {
        "Title": deal.name[:255],
        "CustomerBusinessProblem": ctx.business_problem,
        "CustomerUseCase": cfg.customer_use_case,
        "DeliveryModels": cfg.delivery_models,
        "SalesActivities": ["Customer has shown interest in solution"],
        "ExpectedCustomerSpend": [{
            "Amount": money(monthly),
            "CurrencyCode": currency,
            "Frequency": "Monthly",
            "TargetCompany": cfg.spend_target_company,
        }],
        "ExpectedContractDuration": {"Term": "Months", "Value": str(cfg.contract_months)},
    }
    if ctx.frameworks:
        project["AdditionalComments"] = ("Frameworks: " + ", ".join(ctx.frameworks))[:255]

    life: dict[str, Any] = {}
    stage = ace_stage(cfg, deal.stage)
    if stage:
        life["Stage"] = stage
    else:
        flags.append(f"stage '{deal.stage}' not in stage map")
    if deal.close_date:
        life["TargetCloseDate"] = deal.close_date
    else:
        flags.append("no close date")
    if ctx.next_steps:
        life["NextSteps"] = re.sub(r"\s+", " ", ctx.next_steps)[:255]
    if stage == "Closed Lost":
        life["ClosedLostReason"] = DEFAULT_CLOSED_LOST_REASON

    marketing: dict[str, Any] = {"Source": "Marketing Activity" if deal.marketing_originated else "None"}
    if deal.marketing_originated:
        marketing["Channels"] = cfg.marketing_channels
        marketing["AwsFundingUsed"] = "No"

    payload: dict[str, Any] = {
        "Catalog": cfg.catalog,
        "ClientToken": client_token(deal.id),
        "PartnerOpportunityIdentifier": deal.id[:64],
        "Origin": "Partner Referral",
        "OpportunityType": "Net New Business",
        "NationalSecurity": "No",
        "PrimaryNeedsFromAws": cfg.primary_needs_from_aws,
        "Customer": {"Account": account},
        "Project": project,
        "LifeCycle": life,
        "Marketing": marketing,
        "SoftwareRevenue": {
            "DeliveryModel": "Subscription",
            "Value": {"Amount": money(amount), "CurrencyCode": currency},
        },
    }

    owner = deal.owner_email or cfg.default_owner_email
    if owner:
        payload["OpportunityTeam"] = [{"Email": owner.lower()}]
        if not deal.owner_email:
            flags.append("owner fell back to default owner")
    else:
        flags.append("no owner email")

    return payload, flags
