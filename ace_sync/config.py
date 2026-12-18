"""Configuration loading.

Everything specific to one company (pipeline IDs, property names, owner
emails, solution ID) lives in a local config.yaml that is NOT committed.
Secrets (HubSpot token, AWS credentials, LLM key) come from environment
variables only.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import yaml


class RunMode(str, Enum):
    SHADOW = "SHADOW"  # read-only: decide, build, validate, write files
    REVIEW = "REVIEW"  # create ACE drafts (not submitted); no updates to existing records
    LIVE = "LIVE"      # create + submit + update + HubSpot write-back


# Conservative stage map (matches what common co-sell sync tools send) (HubSpot stage key -> ACE stage).
DEFAULT_STAGE_MAP_CONSERVATIVE = {
    "sqo": "Prospect",
    "poc": "Prospect",
    "proposal": "Technical Validation",
    "negotiation": "Business Validation",
    "closedwon": "Launched",
    "closedlost": "Closed Lost",
}

# Finer map that uses more of ACE's stages.
DEFAULT_STAGE_MAP_PROPOSED = {
    "sqo": "Qualified",
    "poc": "Technical Validation",
    "proposal": "Business Validation",
    "negotiation": "Committed",
    "closedwon": "Launched",
    "closedlost": "Closed Lost",
}

DEFAULT_PLACEHOLDER_POSTAL_CODES = ["99999", "00000", "110001", "560001", "20001"]


@dataclass
class HubSpotProps:
    """Names of HubSpot properties the engine reads or writes."""

    # deal properties (read)
    deal_name: str = "dealname"
    amount: str = "amount"
    close_date: str = "closedate"
    stage: str = "dealstage"
    pipeline: str = "pipeline"
    deal_type: str = "dealtype"
    deal_source: str = "deal_source"
    owner_id: str = "hubspot_owner_id"
    currency: str = "deal_currency_code"
    sync_flag: str | None = None            # e.g. a boolean "push to ACE" property
    marketing_originated: str | None = None  # boolean; Yes -> Marketing Activity
    owner_email_override: str | None = None  # explicit AE email property, if any
    closed_lost_reason: str | None = "closed_lost_reason"
    next_step: str | None = "hs_next_step"
    # company properties (read)
    company_name: str = "name"
    company_domain: str = "domain"
    company_website: str = "website"
    company_industry: str = "industry"
    company_country: str = "country"
    company_state: str = "state"
    company_city: str = "city"
    company_zip: str = "zip"
    company_street: str = "address"
    # deal properties (write-back, LIVE only)
    ace_id: str | None = None
    ace_review_status: str | None = None
    ace_stage: str | None = None
    ace_aws_rep: str | None = None
    ace_last_sync: str | None = None


@dataclass
class LLMSettings:
    enabled: bool = False
    model: str = "claude-sonnet-5-5"
    max_tokens: int = 600


@dataclass
class Config:
    run_mode: RunMode = RunMode.SHADOW
    catalog: str = "AWS"  # "Sandbox" for testing against the ACE sandbox
    aws_region: str = "us-east-1"
    solution_id: str | None = None  # your ACE solution ID (S-...)

    sales_pipeline_ids: list[str] = field(default_factory=list)
    include_partner_deals: bool = False
    partner_source_values: list[str] = field(default_factory=lambda: ["Partnerships"])
    excluded_deal_types: list[str] = field(default_factory=lambda: ["expansion"])

    stage_map_name: str = "conservative"  # "conservative" | "proposed"
    stage_maps: dict[str, dict[str, str]] = field(
        default_factory=lambda: {
            "conservative": dict(DEFAULT_STAGE_MAP_CONSERVATIVE),
            "proposed": dict(DEFAULT_STAGE_MAP_PROPOSED),
        }
    )
    # HubSpot internal stage IDs -> the stage keys used in stage maps
    hubspot_stage_aliases: dict[str, str] = field(default_factory=dict)

    hold_threshold: float = 15000.0       # generic (tier C) problem at/above this -> HOLD
    cosell_cutoff: float = 0.0            # below -> "For Visibility Only"; 0 = always Co-Sell
    default_owner_email: str | None = None
    default_currency: str = "USD"
    contract_months: int = 12
    spend_target_company: str = "AWS"
    delivery_models: list[str] = field(default_factory=lambda: ["SaaS or PaaS"])
    customer_use_case: str = "Security & Compliance"
    primary_needs_from_aws: list[str] = field(default_factory=lambda: ["Co-Sell - Deal Support"])
    marketing_channels: list[str] = field(default_factory=lambda: ["Email", "Live Event", "Search"])
    placeholder_postal_codes: list[str] = field(
        default_factory=lambda: list(DEFAULT_PLACEHOLDER_POSTAL_CODES)
    )
    industry_map: dict[str, str] = field(default_factory=dict)  # merged over defaults
    industry_fallback: str = "Software and Internet"
    country_map: dict[str, str] = field(default_factory=dict)   # free-text -> ISO alpha-2

    business_problem_templates: dict[str, str] = field(default_factory=dict)
    frameworks: list[str] = field(
        default_factory=lambda: [
            "SOC 2", "ISO 27001", "ISO 42001", "HIPAA", "GDPR", "PCI DSS",
            "CMMC", "NIST CSF", "FedRAMP", "DORA", "NIS2", "CCPA", "EU AI Act",
        ]
    )
    min_notes_chars: int = 80

    hubspot: HubSpotProps = field(default_factory=HubSpotProps)
    llm: LLMSettings = field(default_factory=LLMSettings)
    output_dir: str = "output"

    # secrets (env only)
    hubspot_token: str | None = None
    anthropic_api_key: str | None = None

    @property
    def stage_map(self) -> dict[str, str]:
        if self.stage_map_name not in self.stage_maps:
            raise ValueError(f"Unknown stage map '{self.stage_map_name}'")
        return self.stage_maps[self.stage_map_name]


def _merge(dc: Any, data: dict[str, Any]) -> None:
    for key, value in data.items():
        if not hasattr(dc, key):
            raise ValueError(f"Unknown config key: {key}")
        current = getattr(dc, key)
        if hasattr(current, "__dataclass_fields__") and isinstance(value, dict):
            _merge(current, value)
        elif key == "stage_maps" and isinstance(value, dict):
            current.update(value)
        else:
            setattr(dc, key, value)


def load_config(path: str | Path | None = None) -> Config:
    cfg = Config()
    if path:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        _merge(cfg, data)
    cfg.run_mode = RunMode(str(cfg.run_mode).upper().replace("RUNMODE.", ""))
    # an env var can only make the run safer, never less safe
    env_mode = os.environ.get("ACE_SYNC_MODE")
    if env_mode and RunMode(env_mode.upper()) == RunMode.SHADOW:
        cfg.run_mode = RunMode.SHADOW
    cfg.hubspot_token = os.environ.get("HUBSPOT_TOKEN")
    cfg.anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY")
    return cfg
