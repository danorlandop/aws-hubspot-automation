"""Write the customer business problem AWS reviewers look for.

Tier A: written from the deal's notes / call summaries (LLM if enabled,
        otherwise an extractive summary).
Tier B: template naming the compliance framework(s) found on the deal.
Tier C: generic template.

Every result is scrubbed of emails and phone numbers and trimmed to the
ACE limits (20-2000 characters).
"""

from __future__ import annotations

import re

import requests

from .config import Config
from .models import Context, Deal, Tier

DEFAULT_TEMPLATES = {
    "B": (
        "{company} needs to achieve and maintain {frameworks} compliance to meet customer and "
        "regulatory requirements. They are evaluating our compliance automation platform on AWS "
        "to continuously monitor their cloud controls, collect audit evidence automatically and "
        "shorten the time to audit readiness."
    ),
    "C": (
        "{company} needs to demonstrate security and compliance to its customers and is "
        "evaluating our compliance automation platform on AWS to replace manual evidence "
        "collection, continuously monitor its cloud security posture and get audit-ready faster."
    ),
}

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE_RE = re.compile(r"\+?\d[\d ()-]{7,}\d")
_PROBLEM_HINTS = re.compile(
    r"\b(need|needs|require|requirement|audit|complian|certif|customer.{0,20}ask|"
    r"security questionnaire|pain|challenge|manual|spreadsheet|deadline|by (q[1-4]|jan|feb|mar|apr|"
    r"may|jun|jul|aug|sep|oct|nov|dec))",
    re.I,
)

LLM_PROMPT = """You write the "Customer business problem" field for an AWS Partner Central (ACE) co-sell opportunity.
Using only the sales notes below, write 2-4 plain sentences (max 900 characters) describing:
what the customer must achieve, why now (deadline, customer or regulator pressure), and what they use today.
Name the customer company, not individual people. Do not include emails, phone numbers, prices or internal jargon.
If the notes do not describe a customer problem, reply with exactly NONE.

Company: {company}
Deal: {deal}

Notes:
{notes}"""


def scrub(text: str) -> str:
    text = _EMAIL_RE.sub("[redacted]", text)
    return _PHONE_RE.sub("[redacted]", text)


def clamp(text: str, lo: int = 20, hi: int = 2000) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > hi:
        text = text[: hi - 1].rsplit(" ", 1)[0] + "…"
    return text if len(text) >= lo else ""


def detect_frameworks(cfg: Config, *texts: str) -> list[str]:
    blob = " ".join(t for t in texts if t).lower()
    norm = re.sub(r"[\s_-]+", "", blob)
    found = []
    for fw in cfg.frameworks:
        key = re.sub(r"[\s_-]+", "", fw.lower())
        if key in norm:
            found.append(fw)
    return found


def _extractive(notes: list[str], limit: int = 700) -> str:
    picked: list[str] = []
    for note in notes:
        for sent in re.split(r"(?<=[.!?])\s+|\n", note):
            sent = sent.strip(" -•*\t")
            if 25 <= len(sent) <= 300 and _PROBLEM_HINTS.search(sent) and sent not in picked:
                picked.append(sent)
                if sum(len(s) for s in picked) > limit:
                    return " ".join(picked)
    return " ".join(picked)


def _llm(cfg: Config, deal: Deal, notes: list[str]) -> str:
    joined = "\n---\n".join(notes)[:12000]
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": cfg.anthropic_api_key or "",
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": cfg.llm.model,
            "max_tokens": cfg.llm.max_tokens,
            "messages": [{
                "role": "user",
                "content": LLM_PROMPT.format(
                    company=deal.company.name or deal.name, deal=deal.name, notes=joined
                ),
            }],
        },
        timeout=60,
    )
    resp.raise_for_status()
    text = "".join(b.get("text", "") for b in resp.json().get("content", []))
    return "" if text.strip().upper() == "NONE" else text


def build_context(cfg: Config, deal: Deal) -> Context:
    company = deal.company.name or deal.name.split(" - ")[0] or "The customer"
    notes = [n for n in deal.notes if n and n.strip()]
    frameworks = detect_frameworks(cfg, deal.name, *notes)
    templates = {**DEFAULT_TEMPLATES, **cfg.business_problem_templates}

    if sum(len(n) for n in notes) >= cfg.min_notes_chars:
        text = ""
        if cfg.llm.enabled and cfg.anthropic_api_key:
            try:
                text = _llm(cfg, deal, notes)
            except requests.RequestException:
                text = ""
        if not text:
            text = _extractive(notes)
        text = clamp(scrub(text))
        if text:
            return Context(text, Tier.A, frameworks, deal.next_step)

    if frameworks:
        fw = " and ".join([", ".join(frameworks[:-1]), frameworks[-1]] if len(frameworks) > 1 else frameworks)
        text = clamp(templates["B"].format(company=company, frameworks=fw))
        return Context(text, Tier.B, frameworks, deal.next_step)

    return Context(clamp(templates["C"].format(company=company)), Tier.C, [], deal.next_step)
