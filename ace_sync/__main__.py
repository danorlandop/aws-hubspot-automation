"""Command line entry point.

    python -m ace_sync run --config config.yaml --since 2026-12-01
    python -m ace_sync run --config config.yaml --deal-ids 123 456
    python -m ace_sync check-config --config config.yaml
"""

from __future__ import annotations

import argparse
import json
import sys

from .config import RunMode, load_config


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ace_sync", description="HubSpot -> AWS Partner Central sync")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run the sync (SHADOW unless the config says otherwise)")
    r.add_argument("--config", default="config.yaml")
    r.add_argument("--since", help="deals created on/after this date (YYYY-MM-DD)")
    r.add_argument("--until", help="deals created on/before this date (YYYY-MM-DD)")
    r.add_argument("--deal-ids", nargs="*", help="only these HubSpot deal IDs")
    r.add_argument("--no-ace", action="store_true",
                   help="skip AWS entirely: build and validate payloads from HubSpot only")
    r.add_argument("--yes", action="store_true", help="confirm a REVIEW or LIVE run")

    c = sub.add_parser("check-config", help="print the effective config (no secrets)")
    c.add_argument("--config", default="config.yaml")

    args = ap.parse_args(argv)
    cfg = load_config(args.config)

    if args.cmd == "check-config":
        shown = {k: v for k, v in vars(cfg).items() if k not in ("hubspot_token", "anthropic_api_key")}
        shown["hubspot_token_set"] = bool(cfg.hubspot_token)
        shown["anthropic_api_key_set"] = bool(cfg.anthropic_api_key)
        print(json.dumps(shown, indent=2, default=lambda o: getattr(o, "value", None) or vars(o)))
        return 0

    if cfg.run_mode != RunMode.SHADOW and not args.yes:
        print(f"Config is in {cfg.run_mode.value} mode, which writes to ACE"
              f"{' and HubSpot' if cfg.run_mode == RunMode.LIVE else ''}. Re-run with --yes to confirm.")
        return 2

    from .engine import run
    from .hubspot import HubSpotClient

    hubspot = HubSpotClient(cfg)
    ace = None
    if not args.no_ace:
        from .ace import AceClient

        ace = AceClient(cfg)
    out = run(cfg, hubspot, ace, created_after=args.since, created_before=args.until,
              deal_ids=args.deal_ids)
    print((out / "summary.json").read_text())
    print(f"Report: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
