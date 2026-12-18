# aws-hubspot-automation

Syncs HubSpot deals to **AWS Partner Central (ACE)** co-sell opportunities: a
self-hosted replacement for third-party co-sell sync tools.

For each deal it collects context, fills in the ACE fields, uploads the
opportunity and updates it as the deal's stage changes. It runs in **SHADOW**
mode by default. In that mode it decides, builds and validates every record
and writes out what it *would* send, without making any write calls.

> Status: v0.1, first version. Tested with synthetic data. Not yet run live.

## What it does better than a fixed-default sync

- **Real business problem.** It writes the customer business problem from
  the deal's HubSpot notes, meetings and calls (Tier A). If there are no
  notes, it falls back to a framework-specific template (Tier B) or a generic
  one (Tier C). It holds a high-value deal rather than send AWS a generic
  problem. Missing business problems are the most common reason AWS rejects
  an opportunity or marks it Action Required.
- **Real industry and address.** It maps HubSpot's industry to ACE's list.
  It refuses placeholder postal codes rather than sending them.
- **Follows the deal.** Stage moves only forward. Close date and amount
  follow HubSpot. Action Required records are rewritten and resubmitted.
  Rejected records are left alone, since AWS allows no edits to them.
- **Safe to re-run.** The HubSpot deal ID becomes the ACE partner opportunity
  ID, and each deal gets a fixed client token, so re-running never creates a
  duplicate.
- **Checked against AWS's own API definition.** Every payload is validated
  against the Partner Central Selling API model that ships with botocore:
  required fields, allowed values, patterns and lengths.

## Pipeline

1. **Select:** deals in your sales pipelines. Expansion deals are excluded.
   Partner-sourced deals are excluded unless you switch them on.
2. **Gather context:** notes, meetings and calls from HubSpot, plus the
   primary company.
3. **Build:** the full `CreateOpportunity` request.
4. **Validate:** against the AWS service model.
5. **Plan updates:** for deals already in ACE.
6. **Decide:** `CREATE`, `UPDATE`, `NOOP`, `HOLD` (needs review) or `SKIP`.

Each run writes `output/<timestamp>/` with `decisions.csv`, `summary.json`
and the exact JSON payload for each deal. The `output/` folder is
git-ignored because it contains customer data.

## Run modes

| Mode   | ACE                                                     | HubSpot                   |
|--------|---------------------------------------------------------|---------------------------|
| SHADOW | read only                                               | read only                 |
| REVIEW | creates new opportunities as **unsubmitted drafts**     | read only                 |
| LIVE   | creates + submits, applies updates, resubmits fixes     | writes ACE status back    |

Writes are blocked in code for any mode that doesn't allow them. REVIEW and
LIVE also require `--yes` on the command line. Setting `ACE_SYNC_MODE=SHADOW`
in the environment forces a read-only run.

## Setup

```bash
pip install -r requirements.txt
cp config.example.yaml config.yaml      # fill in your pipeline IDs, stage IDs, property names
export HUBSPOT_TOKEN=...                # HubSpot private app token (read scopes; deal write for LIVE)
export AWS_PROFILE=...                  # IAM role with Partner Central Selling permissions
python -m ace_sync check-config
```

HubSpot private app scopes: `crm.objects.deals.read`,
`crm.objects.companies.read`, `crm.objects.owners.read`, and read access to
notes, meetings and calls. Add `crm.objects.deals.write` for LIVE write-back.

## Usage

```bash
# shadow run on deals created this month
python -m ace_sync run --since 2026-12-01

# specific deals
python -m ace_sync run --deal-ids 1234567890 2345678901

# build and validate from HubSpot only, without calling AWS
python -m ace_sync run --since 2026-12-01 --no-ace

pytest -q
```

## Settings to decide before going live

- `stage_map_name`: `conservative` or `proposed` (uses more
  of ACE's stages, for example Negotiation → Committed).
- `hold_threshold`: deal amount at which a generic business problem is held
  for review.
- `cosell_cutoff`: deals below this amount are submitted as *For Visibility
  Only* instead of *Co-Sell*.
- `include_partner_deals`: whether to push partner-sourced deals.

## Roadmap

- [ ] Address enrichment, so there are no missing postal codes
- [ ] Intake of inbound AWS referrals (`ListEngagementInvitations`) as new HubSpot deals
- [ ] Co-sell dashboard on ACE data: sent, approved, rejected, launched, AWS rep engagement
- [ ] Daily shadow run with a diff against the current sync tool
- [ ] v2: AWS Marketplace private offers and revenue reporting

## Data handling

Business problem text is scrubbed of emails and phone numbers before it is
sent. If `llm.enabled` is on, deal notes are sent to the Anthropic API to
write the summary. Leave it off if your data policy doesn't allow that; the
engine then uses an extractive summary.
