# AGENTS.md

## Purpose

This repository is a dashboard-first App Store Connect subscription operations tool.

The main user-facing workflow is in `dashboard.py`. The lower-level API engine is in `appstore_sku_automation.py`.

Use this file as the first repo-specific guide when working in Codex.

## First Things to Read

1. `README.md`
2. `dashboard.py`
3. `appstore_sku_automation.py`

## Working Model

- `Create SKU` is for brand-new product IDs.
- `Modify SKU` is for repairing or updating existing products.
- Prefer the dashboard workflow over direct CLI changes unless the user explicitly asks for CLI work.

## Sensitive Files

Never commit or expose:

- `config.local.json`
- `dashboard_settings.local.json`
- `config.json` if it contains real values locally
- `dashboard_settings.json` if it contains real values locally
- `secrets/`
- `logs/`
- any `.p8` key

Public-safe files:

- `config.template.json`
- `README.md`
- `example_skus.json`

## Key Product Behaviors

- Pricing is territory-specific and validated against Apple price points.
- Unsupported manual prices are snapped to the nearest Apple-allowed price point.
- Austria anchor autofill is used to infer missing country prices from Apple-supported comparable price tiers.
- Large runs can be slow because of Apple API propagation and rate limits.
- Partial failures are expected operationally; use `Modify SKU` to repair missing territories instead of recreating the SKU.

## Availability vs Repair Scope

Be careful not to confuse:

- pricing repair territories
- App Store availability territories

In modify mode, repair scope must not silently shrink availability. The dashboard now separates those concepts. Preserve that behavior.

## Intro Offer Rules

- Intro offers can already exist even when full prices are missing.
- Overlapping intro offers for the same territory and date range are rejected by Apple.
- Treat overlap conflicts as an operational signal that the intro offer may already exist.

## Create Flow Constraints

Freshly created subscriptions may not be immediately ready for territory pricing.

Existing mitigations:

- warm-up delay after create
- warm-up delay after availability update
- retries for Apple pricing-state relationship errors

Do not remove those protections casually.

## Dashboard Expectations

If editing `dashboard.py`, preserve these behaviors:

- live logs during runs
- local settings stored in ignored `*.local.json`
- upload `.p8` instead of asking users to paste key contents
- repair analysis in modify mode
- ability to reuse the full create CSV in modify mode

## Validation

After changing Python files, run:

```bash
python3 -m py_compile dashboard.py appstore_sku_automation.py territory_metadata.py
```

If touching the README or publishable repo shape, also verify:

```bash
git status --short --ignored
```

## Recommended Codex Workflow

1. Read `README.md` for user intent and constraints.
2. Inspect `dashboard.py` before changing UX behavior.
3. Inspect `appstore_sku_automation.py` before changing API behavior.
4. Prefer repair-safe changes over destructive rewrites.
5. When fixing App Store issues, assume Apple may be slow, rate-limited, or eventually consistent.
