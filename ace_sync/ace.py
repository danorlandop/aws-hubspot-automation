"""Thin wrapper over the AWS Partner Central Selling API (ACE).

Read methods work in every mode. Write methods check the run mode first, so a
SHADOW run cannot write to ACE even if called by mistake.
"""

from __future__ import annotations

from typing import Any

from .config import Config, RunMode

WRITE_MODES = {
    "create_opportunity": {RunMode.REVIEW, RunMode.LIVE},
    "associate_solution": {RunMode.REVIEW, RunMode.LIVE},
    "submit_opportunity": {RunMode.LIVE},
    "update_opportunity": {RunMode.LIVE},
}

# fields GetOpportunity returns that UpdateOpportunity does not accept
_READ_ONLY_FIELDS = {"Id", "Arn", "CreatedDate", "RelatedEntityIdentifiers", "OpportunityTeam",
                     "ResponseMetadata"}
_READ_ONLY_LIFECYCLE = {"ReviewStatus", "ReviewComments", "ReviewStatusReason", "NextStepsHistory"}


class AceClient:
    def __init__(self, cfg: Config, client: Any | None = None):
        self.cfg = cfg
        if client is None:
            import boto3

            client = boto3.client("partnercentral-selling", region_name=cfg.aws_region)
        self.c = client

    def _guard(self, op: str) -> None:
        if self.cfg.run_mode not in WRITE_MODES[op]:
            raise PermissionError(f"{op} is not allowed in {self.cfg.run_mode.value} mode")

    # -- reads --------------------------------------------------------------
    def list_opportunities(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            kw: dict[str, Any] = {"Catalog": self.cfg.catalog, "MaxResults": 100}
            if token:
                kw["NextToken"] = token
            resp = self.c.list_opportunities(**kw)
            out.extend(resp.get("OpportunitySummaries", []))
            token = resp.get("NextToken")
            if not token:
                return out

    def get_opportunity(self, opp_id: str) -> dict[str, Any]:
        return self.c.get_opportunity(Catalog=self.cfg.catalog, Identifier=opp_id)

    def get_aws_summary(self, opp_id: str) -> dict[str, Any]:
        return self.c.get_aws_opportunity_summary(
            Catalog=self.cfg.catalog, RelatedOpportunityIdentifier=opp_id
        )

    # -- writes -------------------------------------------------------------
    def create_opportunity(self, payload: dict[str, Any]) -> str:
        self._guard("create_opportunity")
        return self.c.create_opportunity(**payload)["Id"]

    def associate_solution(self, opp_id: str) -> None:
        self._guard("associate_solution")
        if not self.cfg.solution_id:
            raise ValueError("solution_id is not configured")
        self.c.associate_opportunity(
            Catalog=self.cfg.catalog,
            OpportunityIdentifier=opp_id,
            RelatedEntityType="Solutions",
            RelatedEntityIdentifier=self.cfg.solution_id,
        )

    def submit_opportunity(self, opp_id: str, involvement: str) -> None:
        self._guard("submit_opportunity")
        self.c.submit_opportunity(
            Catalog=self.cfg.catalog, Identifier=opp_id,
            InvolvementType=involvement, Visibility="Full",
        )

    def update_opportunity(self, payload: dict[str, Any]) -> None:
        self._guard("update_opportunity")
        self.c.update_opportunity(**payload)


def update_payload_from(current: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """Turn a GetOpportunity response plus a change set into an UpdateOpportunity request.

    UpdateOpportunity replaces the record, so we start from the full current
    record and overwrite only what changed.
    """
    payload = {k: v for k, v in current.items() if k not in _READ_ONLY_FIELDS}
    payload["Identifier"] = current["Id"]
    life = {k: v for k, v in (payload.get("LifeCycle") or {}).items() if k not in _READ_ONLY_LIFECYCLE}
    payload["LifeCycle"] = life
    for path, value in changes.items():
        node = payload
        keys = path.split(".")
        for key in keys[:-1]:
            node = node.setdefault(key, {})
        node[keys[-1]] = value
    return payload
