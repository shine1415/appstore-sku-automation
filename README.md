# App Store Connect SKU Automation

Automate subscription SKUs and offer creation in App Store Connect using the official API.

## What this tool covers

- Subscription group create/reuse.
- Subscription SKU create/reuse.
- Subscription localizations (idempotent create).
- Base pricing setup using subscription price points.
- Introductory offers (per-territory workflow).
- Promotional offers.
- Offer codes (one-time and custom).
- Win-back offers.
- Audit mode, dry-run mode, summary reports, rollback option.
- Server-side promotional signature generation (In-App Purchase key).

## Prerequisites

- Python 3.10+
- App Store Connect API key with Account Holder/Admin/App Manager role.
- In-App Purchase key for StoreKit promotional offer signature generation.

## Setup

```bash
pip install -r requirements.txt
cp config.template.json config.json
```

Populate `config.json` or use `.env` with:

- `ASC_KEY_ID`
- `ASC_ISSUER_ID`
- `ASC_PRIVATE_KEY_PATH`
- `IAP_KEY_ID`
- `IAP_ISSUER_ID`
- `IAP_PRIVATE_KEY_PATH`

## Local dashboard settings

The Streamlit dashboard keeps local machine-specific values in ignored files so the repo can stay clean:

- `config.local.json`
- `dashboard_settings.local.json`
- `secrets/`

These are created automatically when you save settings in the dashboard.

Safe-to-share defaults:

- `config.json`
- `dashboard_settings.json`
- `config.template.json`

## Input format

Use JSON (`example_skus.json`) or CSV.

For CSV, subscriptions are supported directly; for full offer automation use JSON.

## Usage examples

```bash
# Validate everything without writing
python appstore_sku_automation.py --input example_skus.json --dry-run --verbose

# Execute writes
python appstore_sku_automation.py --input example_skus.json --execute

# Only introductory offers
python appstore_sku_automation.py --input example_skus.json --only introductory --execute

# Only promotional offers
python appstore_sku_automation.py --input example_skus.json --only promotional --execute

# Only win-back offers
python appstore_sku_automation.py --input example_skus.json --only win_back --execute

# Territory override rollout
python appstore_sku_automation.py --input example_skus.json --territories US,GB,DE --execute

# Rollback created resources if a failure occurs
python appstore_sku_automation.py --input example_skus.json --execute --rollback-on-failure

# Audit current catalog
python appstore_sku_automation.py --audit --output reports/audit_report.json
```

## Offer types and when to use

1. Introductory offer
- Target: new subscribers.
- Eligibility: never consumed intro in the subscription group lifetime.
- Best for: acquisition.

2. Promotional offer
- Target: existing/lapsed users.
- Eligibility: you control business logic in your app/backend.
- Best for: retention, reactivation, crossgrades.

3. Offer codes
- Target: campaign audiences.
- Eligibility: redemption rules defined by configuration and distribution strategy.
- Best for: influencers, partnerships, paid campaigns.

4. Win-back offer (iOS 18+)
- Target: churned users.
- Eligibility: Apple-verified lapsed-user criteria.
- Best for: automated churn reactivation.

Decision diagram: see `OFFER_TYPE_FLOWCHART.md`.

## Important Apple behaviors

- Introductory offers: cannot be fully edited after creation; recreate if needed.
- Promotional offers: only price is generally editable; other core fields may require recreation.
- Introductory offer setup can require per-territory operations.
- Price changes can require user consent for significant increases.
- Offer code cap: 1,000,000 per app per calendar quarter.
- Win-back offers require iOS 18+ and compatible OS family versions.

## Troubleshooting

1. `401/403 authentication failures`
- Confirm key IDs, issuer ID, and key file path.
- Confirm role permissions in App Store Connect.
- Ensure `.p8` key matches the configured key ID.

2. `Duplicate product ID / identifier`
- Use unique IDs.
- Re-run safely with idempotency (existing resources are reused where possible).

3. `Invalid price point`
- Fetch territory price points and map to valid values.
- Verify territory code normalization (`US` -> `USA`, etc.).

4. `Rate limits / slow calls`
- Use `--only` to split workflows.
- Run high-cardinality territory operations separately.
- Keep `--verbose` off unless debugging.

5. `Introductory offer conflict`
- Check existing intro offers in subscription group.
- Avoid overlapping effective windows for the same targeting intent.

## Performance tips

- Use `--only` to isolate expensive operations.
- Use `--territories` to roll out in phases.
- Prefer dry-run first for large batches.
- Keep input grouped by subscription tier to reduce lookup overhead.

## Territory codes

- Input accepts common ISO-2 codes (`US`, `GB`, `DE`, etc.) and normalizes known ones to API-friendly format.
- Use `ALL` to fetch all available territories from App Store Connect.

## Compliance and audit output

- Run logs are in `logs/`.
- Summary/audit reports are in `reports/`.
- Report contains created IDs, counts, failures, and suggestions.

## App Review notes

If `submit_for_review` is enabled per subscription, the script creates subscription submissions after creation.

## In-App Purchase key guide

See `IAP_KEY_SETUP.md` for promotional signature setup and generation.

## Dashboard mode

Use Streamlit to create or modify subscription SKUs with a local UI:

```bash
pip install -r requirements.txt
python3 -m streamlit run dashboard.py
```

Dashboard features:

- Save App Store Connect credentials locally once.
- Create new subscription SKUs.
- Modify or repair existing SKUs by product ID.
- Manage territory availability.
- Import per-country pricing from CSV.
- Create introductory offers in the same workflow.
- View live logs, timing, price adjustments, and repair analysis.

Notes:

- The dashboard writes local machine-specific settings to ignored `*.local.json` files.
- Review screenshot upload is not implemented.
- Large territory runs can still be slow because of App Store Connect rate limits and pricing propagation delays.
