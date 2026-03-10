# App Store Connect SKU Automation

![Dashboard Screenshot](assets/dashboard-screenshot.png)

Dashboard-first tooling for creating, repairing, and updating App Store Connect subscription SKUs with localized metadata, territory availability, per-country pricing, and introductory offers.

## Recommended Workflow

For most users, the safest workflow is:

1. Save your App Store Connect credentials in the dashboard once.
2. Use `Create SKU` for a brand-new product ID.
3. Run `Dry Run` first.
4. Run `Execute`.
5. If Apple only partially completes the run, switch to `Modify SKU`.
6. Click `Load Existing SKU`.
7. Use the repair analysis and repair only missing territories.

Practical rule:

- use `Create SKU` once per new product
- use `Modify SKU` for retries, repairs, availability fixes, or metadata changes

## What It Does

- Creates or reuses subscription groups.
- Creates new subscription SKUs.
- Modifies existing subscription SKUs by product ID.
- Manages localizations for:
  - `en-US`
  - `en-GB`
  - `de-DE`
  - `it`
  - `fr-FR`
- Applies territory availability.
- Imports full prices and intro prices from CSV.
- Creates introductory offers in the same workflow.
- Repairs partially failed runs by retrying only missing territories.
- Shows live logs, duration, price adjustments, and repair analysis.

## Who This Is For

This project is useful if you manage App Store subscriptions across many storefronts and want to avoid doing repetitive setup manually inside App Store Connect.

It is especially useful for:

- large country rollouts
- repeated SKU creation
- price repair after API failures
- intro-offer setup across many territories

## Stack

- `Python`
- `Streamlit`
- Apple `App Store Connect API`
- JWT auth with `.p8` API keys

## Current Scope

The main maintained workflow is the Streamlit dashboard in `dashboard.py`.

The lower-level CLI in `appstore_sku_automation.py` is still available, but the dashboard is the intended entry point for most users.

## Requirements

- Python `3.10+`
- App Store Connect API key with sufficient permissions
- downloaded `.p8` private key for that API key
- App Apple ID for the app you want to manage

## Quickstart

Install dependencies:

```bash
cd /path/to/appstore-sku-automation
pip install -r requirements.txt
```

Start the dashboard:

```bash
python3 -m streamlit run dashboard.py
```

Open the local Streamlit URL shown in the terminal.

## First Run Setup

In `Saved Settings`, enter:

- `ASC Key ID`
- `ASC Issuer ID`
- upload your `.p8` file
- `App ID`

Important:

- `App ID` here means the app's Apple ID in App Store Connect
- it is not the bundle ID

The dashboard stores local machine-specific settings in ignored files:

- `config.local.json`
- `dashboard_settings.local.json`
- `secrets/`

These files are meant for local use only and should not be committed.

## Public vs Local Files

Safe to commit:

- `config.json`
- `dashboard_settings.json`
- `config.template.json`

Local-only files:

- `config.local.json`
- `dashboard_settings.local.json`
- `secrets/`
- `logs/`

The dashboard automatically prefers the local files if they exist.

## Main Workflows

### Create SKU

Use `Create SKU` when the product does not exist yet.

Typical flow:

1. Enter subscription group reference name.
2. Enter product ID.
3. Fill localizations.
4. Select countries or choose all countries.
5. Download the pricing CSV template.
6. Fill `price`, and optionally `intro_price`.
7. Upload the CSV.
8. Run `Dry Run`.
9. Run `Execute`.

### Modify SKU

Use `Modify SKU` when the product already exists.

Typical flow:

1. Enter product ID.
2. Click `Load Existing SKU`.
3. Review repair analysis.
4. Use one of the preset repair buttons if needed.
5. Upload the same pricing CSV used for create, or a reduced one.
6. Run `Execute`.

Modify mode is designed for:

- missing full prices
- missing intro offers
- restoring availability
- metadata updates

## CSV Format

The dashboard generates the CSV template for you.

Columns:

- `region`
- `territory_code`
- `territory_name`
- `currency_hint`
- `price`
- `intro_price` when intro offers are enabled

Example:

```csv
region,territory_code,territory_name,currency_hint,price,intro_price
Europe,AUT,Austria,EUR,9.99,4.99
The United States and Canada,USA,United States,USD,9.99,4.99
The United States and Canada,CAN,Canada,CAD,12.99,6.49
Europe,DEU,Germany,EUR,9.99,4.99
```

Rules:

- Use the dashboard-generated template.
- Keep `territory_code` unchanged.
- Use `.` as the decimal separator.
- Do not include currency symbols.
- In modify mode, you can upload the full create CSV; the dashboard filters it down to the selected repair territories.

## Austria Anchor Autofill

If `Autofill any missing countries from Austria's Apple-matched price tier` is enabled:

- missing full prices can be inferred from the Austria anchor full price
- missing intro prices can be inferred from the Austria anchor intro price

This does not use raw FX conversion. It maps to Apple-supported price points.

## Repair Analysis

When you load an existing SKU, the dashboard tries to detect:

- enabled territories
- territories with full prices
- territories with intro offers
- missing full-price territories
- missing intro-offer territories

It also provides one-click selectors for:

- missing full prices
- missing intro offers
- any missing territories

## Localizations

The dashboard currently supports these locales:

- `en-US`
- `en-GB`
- `de-DE`
- `it`
- `fr-FR`

The fields are prefilled with default marketing copy and the UI enforces:

- display name max length: `35`
- description max length: `55`

## CLI Usage

The lower-level CLI is still available for JSON-based runs.

Example:

```bash
python appstore_sku_automation.py --input example_skus.json --dry-run --verbose
python appstore_sku_automation.py --input example_skus.json --execute
```

Use `example_skus.json` as a starting point.

## Known Limitations

- App Store Connect can be slow and rate-limited.
- Freshly created subscriptions can take time before pricing is fully ready.
- Large all-country runs can still take several minutes.
- Review screenshot upload is not implemented.
- Intro offers cannot overlap existing intro offers for the same territory and date range.
- Some Apple API errors are vague or server-side and may require retries.

## Troubleshooting

### Authentication errors

Check:

- key ID
- issuer ID
- `.p8` path
- App Store Connect role permissions

### Price rejected

The dashboard now:

- normalizes common numeric formats
- snaps unsupported manual values to the nearest Apple-allowed price point

If a territory still fails, retry it in `Modify SKU`.

### Rate limits or very slow runs

Current mitigations include:

- request retries
- paginated read pacing
- per-territory pacing
- retry logic for some pricing-state failures

But large runs can still be slow because of Apple.

### Partial completion

If a create run only partially succeeds:

1. do not create the SKU again
2. load it in `Modify SKU`
3. use the repair analysis
4. repair only the missing territories

## FAQ

### Why does `Create SKU` sometimes fail on pricing for many countries?

Apple can take time to make a newly created subscription fully ready for territory pricing. Even if the SKU exists, some country price writes may temporarily fail right after creation.

Use this approach:

1. let the run finish
2. do not create the same SKU again
3. load it in `Modify SKU`
4. repair only the missing territories

### Why does `Modify SKU` show an intro-offer error even though the territory looks correct?

If an intro offer already exists for a territory, Apple can reject a new one with an overlap error. This usually means the intro offer is already there and does not need to be recreated.

### Why are some manual prices adjusted?

Because Apple only allows specific price points per territory. The dashboard snaps unsupported manual values to the nearest Apple-allowed value and shows the adjustment in the report.

### Why are large runs slow?

Because App Store Connect pricing is territory-heavy, rate-limited, and sometimes slow to propagate. Large runs across many storefronts can still take several minutes even when the automation is working correctly.

### What should I do if the dashboard stops but App Store Connect keeps changing?

That was caused by an older subprocess-handling issue. The dashboard now tries to terminate the worker process cleanly if the run is interrupted. If a run was already in flight, wait for the App Store Connect state to settle before starting another run for the same SKU.

### Can I reuse the same CSV in `Modify SKU`?

Yes. You can upload the same full CSV used during `Create SKU`. In modify mode, the dashboard filters it down to the selected repair territories.

## Repo Contents

- `AGENTS.md`: Codex-focused repo guide for contributors using Codex
- `dashboard.py`: Streamlit UI
- `appstore_sku_automation.py`: API automation engine
- `territory_metadata.py`: territory names and regions
- `config.template.json`: safe config template
- `example_skus.json`: CLI example input
- `IAP_KEY_SETUP.md`: StoreKit key notes
- `OFFER_TYPE_FLOWCHART.md`: offer-type decision aid

## Contributing

If you adapt this for your own team, review the Apple API behavior carefully before relying on any large production rollout. App Store Connect can be inconsistent across pricing, intro offers, and availability propagation.

## Using With Codex

If you open this repository in Codex, start with `AGENTS.md`. It explains:

- the intended dashboard-first workflow
- which local files are sensitive
- how pricing and repair flows are supposed to behave
- what to validate after making changes
