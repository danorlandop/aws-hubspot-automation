"""Minimal HubSpot CRM client (private-app token).

Reads deals, their primary company, owner email and engagement text (notes,
meetings, calls). The only write is `update_deal`, which refuses to run
unless the engine is in LIVE mode.
"""

from __future__ import annotations

import html
import re
import time
from typing import Any, Iterable

import requests

from .config import Config, RunMode
from .models import Company, Deal

API = "https://api.hubapi.com"

_TAG_RE = re.compile(r"<[^>]+>")


def html_to_text(value: str | None) -> str:
    if not value:
        return ""
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>", "\n", value)
    text = html.unescape(_TAG_RE.sub(" ", text))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()


def _truthy(value: Any) -> bool:
    return str(value).strip().lower() in {"true", "yes", "1"}


class HubSpotClient:
    def __init__(self, cfg: Config, session: requests.Session | None = None):
        if not cfg.hubspot_token:
            raise RuntimeError("HUBSPOT_TOKEN is not set")
        self.cfg = cfg
        self.p = cfg.hubspot
        self.s = session or requests.Session()
        self.s.headers.update(
            {"Authorization": f"Bearer {cfg.hubspot_token}", "Content-Type": "application/json"}
        )
        self._owner_cache: dict[str, str | None] = {}

    # -- HTTP ---------------------------------------------------------------
    def _req(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        for attempt in range(5):
            r = self.s.request(method, API + path, timeout=30, **kw)
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(2 ** attempt, 20))
                continue
            r.raise_for_status()
            return r.json() if r.content else {}
        r.raise_for_status()
        return {}

    # -- deals --------------------------------------------------------------
    def _deal_properties(self) -> list[str]:
        p = self.p
        props = [
            p.deal_name, p.amount, p.close_date, p.stage, p.pipeline, p.deal_type,
            p.deal_source, p.owner_id, p.currency, p.sync_flag, p.marketing_originated,
            p.owner_email_override, p.closed_lost_reason, p.next_step, p.ace_id,
        ]
        return [x for x in props if x]

    def search_deals(
        self,
        created_after: str | None = None,
        created_before: str | None = None,
        deal_ids: Iterable[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return raw deal records in the configured sales pipelines."""
        if deal_ids:
            body = {
                "inputs": [{"id": str(i)} for i in deal_ids],
                "properties": self._deal_properties(),
            }
            return self._req("POST", "/crm/v3/objects/deals/batch/read", json=body).get("results", [])

        filters: list[dict[str, Any]] = []
        if self.cfg.sales_pipeline_ids:
            filters.append(
                {"propertyName": self.p.pipeline, "operator": "IN", "values": self.cfg.sales_pipeline_ids}
            )
        if created_after:
            filters.append({"propertyName": "createdate", "operator": "GTE", "value": created_after})
        if created_before:
            filters.append({"propertyName": "createdate", "operator": "LTE", "value": created_before})

        results: list[dict[str, Any]] = []
        after: str | None = None
        while True:
            body: dict[str, Any] = {
                "filterGroups": [{"filters": filters}] if filters else [],
                "properties": self._deal_properties(),
                "limit": 100,
                "sorts": [{"propertyName": "createdate", "direction": "ASCENDING"}],
            }
            if after:
                body["after"] = after
            data = self._req("POST", "/crm/v3/objects/deals/search", json=body)
            results.extend(data.get("results", []))
            after = data.get("paging", {}).get("next", {}).get("after")
            if not after:
                return results

    def _associated_ids(self, deal_id: str, to_type: str) -> list[str]:
        data = self._req("GET", f"/crm/v4/objects/deals/{deal_id}/associations/{to_type}")
        return [str(r["toObjectId"]) for r in data.get("results", [])]

    def _batch_read(self, obj: str, ids: list[str], props: list[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for i in range(0, len(ids), 100):
            body = {"inputs": [{"id": x} for x in ids[i:i + 100]], "properties": props}
            out.extend(self._req("POST", f"/crm/v3/objects/{obj}/batch/read", json=body).get("results", []))
        return out

    def owner_email(self, owner_id: str | None) -> str | None:
        if not owner_id:
            return None
        if owner_id not in self._owner_cache:
            try:
                self._owner_cache[owner_id] = self._req("GET", f"/crm/v3/owners/{owner_id}").get("email")
            except requests.HTTPError:
                self._owner_cache[owner_id] = None
        return self._owner_cache[owner_id]

    def company_for_deal(self, deal_id: str) -> Company:
        ids = self._associated_ids(deal_id, "companies")
        if not ids:
            return Company()
        p = self.p
        props = [p.company_name, p.company_domain, p.company_website, p.company_industry,
                 p.company_country, p.company_state, p.company_city, p.company_zip, p.company_street]
        rec = self._batch_read("companies", ids[:1], props)
        if not rec:
            return Company(id=ids[0])
        v = rec[0].get("properties", {})
        return Company(
            id=ids[0], name=v.get(p.company_name), domain=v.get(p.company_domain),
            website=v.get(p.company_website), industry=v.get(p.company_industry),
            country=v.get(p.company_country), state=v.get(p.company_state),
            city=v.get(p.company_city), postal_code=v.get(p.company_zip),
            street=v.get(p.company_street),
        )

    def engagement_text(self, deal_id: str) -> list[str]:
        """Plain text from notes, meetings and calls on the deal, newest first."""
        sources = {
            "notes": ["hs_note_body", "hs_timestamp"],
            "meetings": ["hs_meeting_body", "hs_internal_meeting_notes", "hs_timestamp"],
            "calls": ["hs_call_body", "hs_timestamp"],
        }
        items: list[tuple[str, str]] = []
        for obj, props in sources.items():
            ids = self._associated_ids(deal_id, obj)
            for rec in self._batch_read(obj, ids, props) if ids else []:
                v = rec.get("properties", {})
                text = "\n".join(html_to_text(v.get(k)) for k in props if k != "hs_timestamp" and v.get(k))
                if text.strip():
                    items.append((v.get("hs_timestamp") or "", text.strip()))
        items.sort(key=lambda x: x[0], reverse=True)
        return [t for _, t in items]

    def to_deal(self, raw: dict[str, Any], with_context: bool = True) -> Deal:
        p = self.p
        v = raw.get("properties", {})
        amount = v.get(p.amount)
        owner_email = v.get(p.owner_email_override) if p.owner_email_override else None
        deal = Deal(
            id=str(raw["id"]),
            name=v.get(p.deal_name) or "",
            amount=float(amount) if amount not in (None, "") else None,
            currency=v.get(p.currency),
            close_date=(v.get(p.close_date) or "")[:10] or None,
            stage=v.get(p.stage),
            pipeline=v.get(p.pipeline),
            deal_type=v.get(p.deal_type),
            deal_source=v.get(p.deal_source),
            owner_email=owner_email or self.owner_email(v.get(p.owner_id)),
            marketing_originated=_truthy(v.get(p.marketing_originated)) if p.marketing_originated else False,
            sync_flag=_truthy(v.get(p.sync_flag)) if p.sync_flag else None,
            closed_lost_reason=v.get(p.closed_lost_reason) if p.closed_lost_reason else None,
            next_step=v.get(p.next_step) if p.next_step else None,
            ace_id=v.get(p.ace_id) if p.ace_id else None,
        )
        if with_context:
            deal.company = self.company_for_deal(deal.id)
            deal.notes = self.engagement_text(deal.id)
        return deal

    # -- write-back (LIVE only) ---------------------------------------------
    def update_deal(self, deal_id: str, properties: dict[str, Any]) -> None:
        if self.cfg.run_mode != RunMode.LIVE:
            raise PermissionError("HubSpot writes are only allowed in LIVE mode")
        props = {k: v for k, v in properties.items() if k}
        if props:
            self._req("PATCH", f"/crm/v3/objects/deals/{deal_id}", json={"properties": props})
