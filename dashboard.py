#!/usr/bin/env python3
from __future__ import annotations

import io
import json
import logging
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import streamlit as st

from appstore_sku_automation import (
    InputValidationError,
    SKUAutomation,
    SUPPORTED_DURATIONS,
    build_client,
    normalize_territory,
)
from territory_metadata import TERRITORY_METADATA


PROJECT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_DIR / "config.json"
LOCAL_CONFIG_PATH = PROJECT_DIR / "config.local.json"
DASHBOARD_SETTINGS_PATH = PROJECT_DIR / "dashboard_settings.json"
LOCAL_DASHBOARD_SETTINGS_PATH = PROJECT_DIR / "dashboard_settings.local.json"
SECRETS_DIR = PROJECT_DIR / "secrets"
DEFAULT_REVIEW_NOTE = (
    "We use a dynamic paywall hence the multiple packages, but the paywall will remain the same.\n"
    "Note: we use Purchasely as our paywall provider and it may change based on gender, age and location."
)
LOCALIZATION_SPECS = [
    ("en-US", "English (US)"),
    ("en-GB", "English (UK)"),
    ("de-DE", "German"),
    ("it", "Italian"),
    ("fr-FR", "French"),
]
DISPLAY_NAME_MAX_LENGTH = 35
DESCRIPTION_MAX_LENGTH = 55
DEFAULT_LOCALIZATION_COPY = {
    "en-US": {
        "name": "Premium Offer - 1 Week",
        "description": "Unlock all Premium features today.",
    },
    "en-GB": {
        "name": "Premium Offer - 1 Week",
        "description": "Unlock all Premium features today.",
    },
    "de-DE": {
        "name": "Premium-Angebot - 1 Woche",
        "description": "Schalte heute alle Premium-Funktionen frei.",
    },
    "it": {
        "name": "Offerta Premium - 1 settimana",
        "description": "Sblocca oggi tutte le funzioni Premium.",
    },
    "fr-FR": {
        "name": "Offre Premium - 1 semaine",
        "description": "Debloquez toutes les fonctions Premium.",
    },
}
st.set_page_config(page_title="App Store SKU Dashboard", layout="wide")
st.title("App Store Connect SKU Dashboard")
st.caption("Create or modify subscription SKUs with saved credentials and CSV-based territory pricing.")

if "modify_loaded_product_id" not in st.session_state:
    st.session_state["modify_loaded_product_id"] = ""
if "modify_loaded_summary" not in st.session_state:
    st.session_state["modify_loaded_summary"] = None
if "modify_territories" not in st.session_state:
    st.session_state["modify_territories"] = []
if "modify_intro_enabled" not in st.session_state:
    st.session_state["modify_intro_enabled"] = False


def load_json_file(path: Path, default: Dict[str, Any]) -> Dict[str, Any]:
    if not path.exists():
        return dict(default)
    return json.loads(path.read_text(encoding="utf-8"))


def save_json_file(path: Path, payload: Dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def save_uploaded_secret(uploaded_file) -> str:
    if uploaded_file is None:
        raise InputValidationError("Upload a .p8 file first.")
    suffix = Path(uploaded_file.name).suffix.lower()
    if suffix != ".p8":
        raise InputValidationError("Only .p8 files are supported for the ASC private key.")

    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    safe_name = os.path.basename(uploaded_file.name)
    destination = SECRETS_DIR / safe_name
    destination.write_bytes(uploaded_file.getvalue())
    return str(destination)


def load_config() -> Dict[str, Any]:
    config_path = LOCAL_CONFIG_PATH if LOCAL_CONFIG_PATH.exists() else CONFIG_PATH
    return load_json_file(
        config_path,
        {
            "app_store_connect": {
                "key_id": "",
                "issuer_id": "",
                "private_key_path": "",
            },
            "in_app_purchase": {
                "key_id": "",
                "issuer_id": "",
                "private_key_path": "",
            },
        },
    )


def load_dashboard_settings() -> Dict[str, Any]:
    settings_path = (
        LOCAL_DASHBOARD_SETTINGS_PATH
        if LOCAL_DASHBOARD_SETTINGS_PATH.exists()
        else DASHBOARD_SETTINGS_PATH
    )
    return load_json_file(
        settings_path,
        {
            "app_id": "",
        },
    )


def build_memory_logger(verbose: bool) -> Tuple[logging.Logger, io.StringIO]:
    stream = io.StringIO()
    logger = logging.getLogger(f"asc_dashboard_{id(stream)}")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers = []
    logger.propagate = False

    handler = logging.StreamHandler(stream)
    handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logger.addHandler(handler)
    return logger, stream


def get_runtime(dry_run: bool, verbose: bool) -> Tuple[SKUAutomation, io.StringIO]:
    config = load_config()
    settings = load_dashboard_settings()
    config["app_id"] = settings.get("app_id", "")
    logger, stream = build_memory_logger(verbose)
    client = build_client(config, dry_run=dry_run, logger=logger)
    automation = SKUAutomation(client=client, config=config, logger=logger)
    return automation, stream


def get_active_config_path() -> Path:
    return LOCAL_CONFIG_PATH if LOCAL_CONFIG_PATH.exists() else CONFIG_PATH


def run_live_action(action, dry_run: bool, verbose: bool):
    automation, stream = get_runtime(dry_run=dry_run, verbose=verbose)
    result = action(automation)
    return result, stream.getvalue()


def fetch_territories(verbose: bool) -> List[Dict[str, Any]]:
    territories, log_output = run_live_action(lambda automation: automation.list_territories(), dry_run=False, verbose=verbose)
    st.session_state["last_connection_log"] = log_output
    return territories


def read_price_csv(
    uploaded_file,
    selected_territories: List[str],
    require_intro_price: bool = False,
    allow_missing_selected: bool = False,
    allow_blank_prices: bool = False,
    ignore_extra_rows: bool = False,
) -> List[Dict[str, Any]]:
    if uploaded_file is None:
        return []

    df = pd.read_csv(uploaded_file)
    df.columns = [column.strip().lower().replace(" ", "_") for column in df.columns]
    required_columns = {"territory_code", "price"}
    if require_intro_price:
        required_columns.add("intro_price")
    missing = sorted(required_columns - set(df.columns))
    if missing:
        raise InputValidationError(f"CSV is missing columns: {missing}")

    rows: List[Dict[str, Any]] = []
    for _, row in df.iterrows():
        territory = normalize_territory(str(row.get("territory_code", "")).strip())
        price = row.get("price")
        if not territory:
            raise InputValidationError("CSV contains an empty territory_code value")
        if pd.isna(price) or str(price).strip() == "":
            if allow_blank_prices:
                continue
            raise InputValidationError(f"CSV is missing a price for territory {territory}")
        payload = {"territory": territory, "price": str(price).strip()}
        intro_price = row.get("intro_price")
        if require_intro_price:
            if pd.isna(intro_price) or str(intro_price).strip() == "":
                if allow_blank_prices:
                    payload["intro_price"] = ""
                    rows.append(payload)
                    continue
                raise InputValidationError(f"CSV is missing an intro_price for territory {territory}")
            payload["intro_price"] = str(intro_price).strip()
        elif intro_price is not None and not pd.isna(intro_price) and str(intro_price).strip():
            payload["intro_price"] = str(intro_price).strip()
        rows.append(payload)

    selected = {normalize_territory(code) for code in selected_territories}
    present = {row["territory"] for row in rows}
    if selected:
        if ignore_extra_rows:
            rows = [row for row in rows if row["territory"] in selected]
            present = {row["territory"] for row in rows}
        missing_rows = sorted(selected - present)
        extra_rows = sorted(present - selected)
        if missing_rows and not allow_missing_selected:
            raise InputValidationError(f"CSV is missing selected territories: {missing_rows}")
        if extra_rows and not ignore_extra_rows:
            raise InputValidationError(f"CSV contains territories not selected in the form: {extra_rows}")

    duplicates = sorted({territory for territory in present if sum(1 for row in rows if row["territory"] == territory) > 1})
    if duplicates:
        raise InputValidationError(f"CSV contains duplicate territory codes: {duplicates}")

    return rows


def upsert_anchor_price_rows(
    rows: List[Dict[str, Any]],
    anchor_territory: str,
    anchor_price: str,
    anchor_intro_price: Optional[str] = None,
) -> List[Dict[str, Any]]:
    normalized_anchor = normalize_territory(anchor_territory)
    updated_rows: List[Dict[str, Any]] = []
    found_anchor = False

    for row in rows:
        current = dict(row)
        if current["territory"] == normalized_anchor:
            current["price"] = anchor_price
            if anchor_intro_price is not None:
                current["intro_price"] = anchor_intro_price
            found_anchor = True
        updated_rows.append(current)

    if not found_anchor:
        anchor_row: Dict[str, Any] = {
            "territory": normalized_anchor,
            "price": anchor_price,
        }
        if anchor_intro_price is not None:
            anchor_row["intro_price"] = anchor_intro_price
        updated_rows.append(anchor_row)

    return updated_rows


def build_price_template(
    selected_territories: List[str],
    territory_lookup: Dict[str, Dict[str, Any]],
    include_intro_price: bool = False,
) -> bytes:
    records = []
    for code in sorted({normalize_territory(code) for code in selected_territories}):
        attributes = territory_lookup.get(code, {})
        metadata = TERRITORY_METADATA.get(code, {})
        row = {
            "region": metadata.get("region", ""),
            "territory_code": code,
            "territory_name": attributes.get("name", "") or metadata.get("name", ""),
            "currency_hint": attributes.get("currency", ""),
            "price": "",
        }
        if include_intro_price:
            row["intro_price"] = ""
        records.append(row)
    return pd.DataFrame(records).to_csv(index=False).encode("utf-8")


def territory_label(territory: Dict[str, Any]) -> str:
    attrs = territory.get("attributes", {})
    code = attrs.get("code", territory.get("id", ""))
    name = attrs.get("name", code)
    return f"{name} ({code})"


def fit_text_limit(value: str, max_length: int) -> str:
    return value[:max_length].strip()


def merge_localization_defaults(existing: Optional[Dict[str, Dict[str, str]]] = None) -> Dict[str, Dict[str, str]]:
    merged: Dict[str, Dict[str, str]] = {}
    existing = existing or {}
    for locale, _label in LOCALIZATION_SPECS:
        defaults = DEFAULT_LOCALIZATION_COPY.get(locale, {})
        current = existing.get(locale, {})
        merged[locale] = {
            "name": fit_text_limit(current.get("name") or defaults.get("name", ""), DISPLAY_NAME_MAX_LENGTH),
            "description": fit_text_limit(
                current.get("description") or defaults.get("description", ""),
                DESCRIPTION_MAX_LENGTH,
            ),
        }
    return merged


def render_localization_fields(prefix: str, existing: Optional[Dict[str, Dict[str, str]]] = None) -> Dict[str, Dict[str, str]]:
    localizations: Dict[str, Dict[str, str]] = {}
    existing = merge_localization_defaults(existing)
    st.markdown("**Localizations**")
    for locale, label in LOCALIZATION_SPECS:
        defaults = existing.get(locale, {})
        with st.expander(label, expanded=(locale == "en-US")):
            name = st.text_input(
                f"{label} Display Name",
                value=defaults.get("name", ""),
                key=f"{prefix}_{locale}_name",
                max_chars=DISPLAY_NAME_MAX_LENGTH,
            )
            description = st.text_area(
                f"{label} Description",
                value=defaults.get("description", ""),
                key=f"{prefix}_{locale}_description",
                height=100,
                max_chars=DESCRIPTION_MAX_LENGTH,
            )
        if name.strip() or description.strip():
            localizations[locale] = {
                "name": name.strip(),
                "description": description.strip(),
            }
    return localizations


def execute_subscription_run(
    dry_run: bool,
    verbose: bool,
    app_id: str,
    group_name: str,
    group_display_name: Optional[str],
    subscription_payload: Dict[str, Any],
    introductory_offer_payload: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], str]:
    started_at = time.time()
    input_data = {
        "app_id": app_id,
        "subscription_group": {
            "name": group_name,
        },
        "subscriptions": [subscription_payload],
        "introductory_offers": [introductory_offer_payload] if introductory_offer_payload else [],
        "promotional_offers": [],
        "offer_codes": [],
        "win_back_offers": [],
    }
    if group_display_name:
        input_data["subscription_group"]["display_name"] = group_display_name

    def action(automation: SKUAutomation) -> Dict[str, Any]:
        stats = automation.run(input_data)
        duration_seconds = round(time.time() - started_at, 2)
        return {
            "subscriptions_created": stats.subscriptions_created,
            "introductory_offers_created": stats.introductory_offers_created,
            "failures": stats.failures,
            "created_product_ids": stats.created_product_ids,
            "duration_seconds": duration_seconds,
        }

    return run_live_action(action, dry_run=dry_run, verbose=verbose)


def run_subscription_process(
    dry_run: bool,
    verbose: bool,
    app_id: str,
    group_name: str,
    group_display_name: Optional[str],
    subscription_payload: Dict[str, Any],
    introductory_offer_payload: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], str]:
    input_data = {
        "app_id": app_id,
        "subscription_group": {
            "name": group_name,
        },
        "subscriptions": [subscription_payload],
        "introductory_offers": [introductory_offer_payload] if introductory_offer_payload else [],
        "promotional_offers": [],
        "offer_codes": [],
        "win_back_offers": [],
    }
    if group_display_name:
        input_data["subscription_group"]["display_name"] = group_display_name

    with tempfile.TemporaryDirectory(prefix="asc_dashboard_run_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        input_path = tmp_path / "input.json"
        report_path = tmp_path / "report.json"
        input_path.write_text(json.dumps(input_data, indent=2), encoding="utf-8")

        cmd = [
            "python3",
            str(PROJECT_DIR / "appstore_sku_automation.py"),
            "--config",
            str(get_active_config_path()),
            "--input",
            str(input_path),
            "--output",
            str(report_path),
        ]
        if dry_run:
            cmd.append("--dry-run")
        else:
            cmd.append("--execute")
        if verbose:
            cmd.append("--verbose")

        started_at = time.time()
        process = subprocess.Popen(
            cmd,
            cwd=str(PROJECT_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,
        )

        status = st.status("Running automation...", expanded=True)
        status.write(" ".join(cmd))
        log_placeholder = st.empty()
        logs: List[str] = []
        return_code = -1

        try:
            assert process.stdout is not None
            for line in process.stdout:
                logs.append(line.rstrip("\n"))
                preview = "\n".join(logs[-40:])
                log_placeholder.text_area("Live Run Logs", preview, height=320)

            return_code = process.wait()
        except BaseException:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait(timeout=5)
                except ProcessLookupError:
                    pass
            raise
        finally:
            if process.stdout is not None:
                process.stdout.close()

        duration_seconds = round(time.time() - started_at, 2)

        report: Dict[str, Any] = {}
        if report_path.exists():
            report = json.loads(report_path.read_text(encoding="utf-8"))

        result = {
            "subscriptions_created": report.get("summary", {}).get("subscriptions_created", 0),
            "introductory_offers_created": report.get("summary", {}).get("introductory_offers_created", 0),
            "failures": report.get("failures", []),
            "created_product_ids": report.get("created_product_ids", []),
            "price_adjustments": report.get("price_adjustments", []),
            "duration_seconds": duration_seconds,
            "return_code": return_code,
        }

        if return_code == 0:
            status.update(label="Completed", state="complete")
        else:
            status.update(label="Failed", state="error")

        return result, "\n".join(logs)


def render_run_report(result: Dict[str, Any]) -> None:
    metric1, metric2, metric3 = st.columns(3)
    metric1.metric("Subscriptions", result.get("subscriptions_created", 0))
    metric2.metric("Intro Offers", result.get("introductory_offers_created", 0))
    metric3.metric("Duration (s)", result.get("duration_seconds", 0))

    created_products = result.get("created_product_ids", [])
    if created_products:
        st.markdown("**Created Products**")
        st.table(pd.DataFrame({"product_id": created_products}))

    adjustments = result.get("price_adjustments", [])
    if adjustments:
        st.markdown("**Price Adjustments**")
        st.caption("These values were snapped to the nearest Apple-allowed price point.")
        st.table(pd.DataFrame(adjustments))

    failures = result.get("failures", [])
    if failures:
        st.markdown("**Failures**")
        st.table(pd.DataFrame(failures))


with st.sidebar:
    st.header("Run Mode")
    mode = st.radio("Execution Mode", ["Dry Run", "Execute"], index=0)
    verbose = st.checkbox("Verbose logs", value=True)
    st.caption("Review submission is intentionally disabled in both flows unless the backend is changed later.")


saved_config = load_config()
saved_settings = load_dashboard_settings()
dry_run = mode == "Dry Run"


with st.expander("Saved Settings", expanded=True):
    with st.form("settings_form", clear_on_submit=False):
        col1, col2 = st.columns(2)
        asc_key_id = col1.text_input(
            "ASC Key ID",
            value=saved_config.get("app_store_connect", {}).get("key_id", ""),
        )
        asc_issuer_id = col2.text_input(
            "ASC Issuer ID",
            value=saved_config.get("app_store_connect", {}).get("issuer_id", ""),
        )
        asc_private_key_path = st.text_input(
            "Stored ASC Private Key Path",
            value=saved_config.get("app_store_connect", {}).get("private_key_path", ""),
            help="This is filled automatically after upload. Manual entry is still allowed if needed.",
        )
        asc_private_key_upload = st.file_uploader(
            "Upload ASC Private Key (.p8)",
            type=["p8"],
            key="asc_private_key_upload",
        )

        col3, col4 = st.columns(2)
        app_id = col3.text_input("App ID", value=saved_settings.get("app_id", ""))
        col4.empty()

        save_settings = st.form_submit_button("Save Settings", use_container_width=True)
        if save_settings:
            stored_private_key_path = asc_private_key_path.strip()
            if asc_private_key_upload is not None:
                stored_private_key_path = save_uploaded_secret(asc_private_key_upload)
            save_json_file(
                LOCAL_CONFIG_PATH,
                {
                    "app_store_connect": {
                        "key_id": asc_key_id.strip(),
                        "issuer_id": asc_issuer_id.strip(),
                        "private_key_path": stored_private_key_path,
                    },
                    "in_app_purchase": saved_config.get("in_app_purchase", {}),
                },
            )
            save_json_file(
                LOCAL_DASHBOARD_SETTINGS_PATH,
                {
                    "app_id": app_id.strip(),
                },
            )
            st.success("Settings saved.")
            saved_config = load_config()
            saved_settings = load_dashboard_settings()

    if st.button("Test Connection", use_container_width=True):
        try:
            territories = fetch_territories(verbose=verbose)
            st.success(f"Connected successfully. Loaded {len(territories)} App Store territories.")
        except Exception as exc:
            st.error(str(exc))


territories: List[Dict[str, Any]] = []
territory_lookup: Dict[str, Dict[str, Any]] = {}
connection_ready = all(
    [
        saved_config.get("app_store_connect", {}).get("key_id"),
        saved_config.get("app_store_connect", {}).get("issuer_id"),
        saved_config.get("app_store_connect", {}).get("private_key_path"),
        saved_settings.get("app_id"),
    ]
)

if connection_ready:
    try:
        territories = fetch_territories(verbose=verbose)
        territory_lookup = {
            normalize_territory(item.get("attributes", {}).get("code", item.get("id", ""))): item.get("attributes", {})
            for item in territories
        }
    except Exception as exc:
        st.error(f"Could not load territories: {exc}")
else:
    st.info("Save the App Store Connect credentials and app ID first.")


tab_create, tab_modify = st.tabs(["Create SKU", "Modify SKU"])


with tab_create:
    st.subheader("Create New Subscription SKU")
    create_group_name = st.text_input("Subscription Group Reference Name", key="create_group_name")
    create_product_id = st.text_input("Product ID", key="create_product_id")
    create_name = st.text_input("Reference / Display Name", key="create_name")
    create_review_note = st.text_area(
        "Review Note",
        key="create_review_note",
        value=DEFAULT_REVIEW_NOTE,
        height=90,
    )
    create_duration = st.selectbox("Duration", sorted(SUPPORTED_DURATIONS), index=1, key="create_duration")
    create_localizations = render_localization_fields(
        "create_loc",
        existing={"en-US": {"name": create_name, "description": ""}},
    )

    create_all_countries = st.checkbox(
        "Use all available countries",
        key="create_all_countries",
        disabled=not bool(territory_lookup),
    )
    if create_all_countries:
        create_territories = sorted(territory_lookup.keys())
        st.caption(f"All available countries selected: {len(create_territories)}")
    else:
        create_territories = st.multiselect(
            "Available Countries",
            options=sorted(territory_lookup.keys()),
            format_func=lambda code: f"{territory_lookup.get(code, {}).get('name', code)} ({code})",
            key="create_territories",
            disabled=not bool(territory_lookup),
        )
    st.markdown("**Introductory Offer**")
    create_intro_enabled = st.checkbox("Create introductory offer for the same territories", key="create_intro_enabled")
    create_intro_type = st.selectbox(
        "Offer Type",
        options=["FREE_TRIAL", "PAY_AS_YOU_GO", "PAY_UP_FRONT"],
        key="create_intro_type",
        disabled=not create_intro_enabled,
    )
    intro_col1, intro_col2 = st.columns(2)
    create_intro_periods = intro_col1.number_input(
        "Number of Periods",
        min_value=1,
        value=1,
        step=1,
        key="create_intro_periods",
        disabled=not create_intro_enabled,
    )
    create_intro_unit = intro_col2.selectbox(
        "Offer Duration Unit",
        options=["DAY", "WEEK", "MONTH", "YEAR"],
        index=1,
        key="create_intro_unit",
        disabled=not create_intro_enabled,
    )
    create_autofill_from_austria = st.checkbox(
        "Autofill any missing countries from Austria's Apple-matched price tier",
        value=True,
        key="create_autofill_from_austria",
        disabled=not bool(create_territories),
    )
    if create_autofill_from_austria:
        st.caption("If a selected country is missing from the CSV, the app will infer its price from Austria's comparable Apple price tier.")
    anchor_col1, anchor_col2 = st.columns(2)
    create_anchor_price = anchor_col1.text_input(
        "Austria Anchor Full Price",
        value="",
        key="create_anchor_price",
        disabled=not create_autofill_from_austria,
        help="Example: 9.99. Missing countries will inherit Austria's comparable Apple tier from this value.",
    )
    create_anchor_intro_price = anchor_col2.text_input(
        "Austria Anchor Intro Price",
        value="",
        key="create_anchor_intro_price",
        disabled=not (create_autofill_from_austria and create_intro_enabled),
        help="Used for introductory-offer autofill on missing countries.",
    )

    create_template = (
        build_price_template(
            create_territories,
            territory_lookup,
            include_intro_price=create_intro_enabled,
        )
        if create_territories else b""
    )
    st.download_button(
        "Download Pricing CSV Template",
        data=create_template,
        file_name="subscription_pricing_template.csv",
        mime="text/csv",
        disabled=not bool(create_template),
        use_container_width=True,
    )
    create_csv = st.file_uploader("Upload Filled Pricing CSV", type=["csv"], key="create_csv")

    create_clicked = st.button("Run Create SKU", type="primary", use_container_width=True, disabled=not connection_ready)
    if create_clicked:
        try:
            if not create_group_name.strip():
                raise InputValidationError("Enter a subscription group reference name.")
            if "en-US" not in create_localizations:
                raise InputValidationError("Fill in the English (US) display name and description.")
            if create_territories and create_csv is None:
                raise InputValidationError("Upload a filled pricing CSV before running the create flow.")
            manual_prices = read_price_csv(
                create_csv,
                create_territories,
                require_intro_price=create_intro_enabled,
                allow_missing_selected=create_autofill_from_austria,
                allow_blank_prices=create_autofill_from_austria,
                ignore_extra_rows=False,
            )
            if create_autofill_from_austria:
                if not create_anchor_price.strip():
                    raise InputValidationError("Enter the Austria anchor full price.")
                if create_intro_enabled and not create_anchor_intro_price.strip():
                    raise InputValidationError("Enter the Austria anchor intro price.")
                manual_prices = upsert_anchor_price_rows(
                    manual_prices,
                    anchor_territory="AUT",
                    anchor_price=create_anchor_price.strip(),
                    anchor_intro_price=create_anchor_intro_price.strip() if create_intro_enabled else None,
                )
            subscription_payload = {
                "product_id": create_product_id.strip(),
                "name": create_name.strip(),
                "duration": create_duration,
                "review_note": create_review_note.strip(),
                "submit_for_review": False,
                "territories": create_territories,
                "availability_territories": create_territories,
                "manual_prices": manual_prices,
                "autofill_anchor_territory": "AUT",
                "localizations": create_localizations,
            }
            introductory_offer_payload = None
            if create_intro_enabled:
                introductory_offer_payload = {
                    "subscription_product_id": create_product_id.strip(),
                    "offer_type": create_intro_type,
                    "duration_periods": int(create_intro_periods),
                    "duration_unit": create_intro_unit,
                    "territories": create_territories,
                    "manual_prices": [
                        {
                            "territory": row["territory"],
                            "price": row["intro_price"],
                        }
                        for row in manual_prices
                    ],
                    "autofill_anchor_territory": "AUT",
                }
            result, logs = run_subscription_process(
                dry_run=dry_run,
                verbose=verbose,
                app_id=saved_settings["app_id"],
                group_name=create_group_name.strip(),
                group_display_name=None,
                subscription_payload=subscription_payload,
                introductory_offer_payload=introductory_offer_payload,
            )
            if result["failures"]:
                st.error("The create flow completed with errors.")
                render_run_report(result)
                st.json(result)
            else:
                st.success("Subscription flow completed.")
                render_run_report(result)
                st.json(result)
            if logs:
                st.text_area("Run Logs", logs, height=260)
        except Exception as exc:
            st.error(str(exc))


with tab_modify:
    st.subheader("Modify Existing Subscription SKU")
    if not connection_ready:
        st.info("Save valid settings first.")
    else:
        modify_product_id = st.text_input("Existing Product ID", key="modify_product_id_lookup")
        load_modify_data = st.button("Load Existing SKU", use_container_width=True)

        if load_modify_data and not modify_product_id.strip():
            st.error("Enter an existing product ID first.")

        requested_product_id = modify_product_id.strip()
        loaded_product_id = st.session_state.get("modify_loaded_product_id", "")
        summary: Optional[Dict[str, Any]] = None

        if requested_product_id and requested_product_id != loaded_product_id:
            st.session_state["modify_loaded_product_id"] = ""
            st.session_state["modify_loaded_summary"] = None

        if load_modify_data and requested_product_id:
            try:
                summary, summary_logs = run_live_action(
                    lambda automation: automation.get_subscription_summary(
                        saved_settings["app_id"],
                        requested_product_id,
                    ),
                    dry_run=False,
                    verbose=verbose,
                )
                st.session_state["modify_loaded_product_id"] = requested_product_id
                st.session_state["modify_loaded_summary"] = summary
                repair_summary = summary.get("repair_summary", {})
                default_repair_territories = (
                    repair_summary.get("missing_price_territories")
                    or repair_summary.get("missing_intro_offer_territories")
                    or summary.get("availability", {}).get("territories", [])
                )
                st.session_state["modify_territories"] = default_repair_territories
                st.session_state["modify_intro_enabled"] = bool(
                    repair_summary.get("missing_intro_offer_territories")
                )
                if summary_logs:
                    st.session_state["last_connection_log"] = summary_logs
            except Exception as exc:
                st.session_state["modify_loaded_product_id"] = ""
                st.session_state["modify_loaded_summary"] = None
                st.error(str(exc))

        if requested_product_id and requested_product_id == st.session_state.get("modify_loaded_product_id", ""):
            summary = st.session_state.get("modify_loaded_summary")

        if summary:
            subscription_attributes = summary.get("attributes", {})
            localization_map = {
                item.get("attributes", {}).get("locale"): item.get("attributes", {})
                for item in summary.get("localizations", [])
            }
            current_en_us = localization_map.get("en-US", {})
            current_territories = summary.get("availability", {}).get("territories", [])
            subscription_id = summary["id"]
            repair_summary = summary.get("repair_summary", {})
            missing_price_territories = repair_summary.get("missing_price_territories", [])
            missing_intro_territories = repair_summary.get("missing_intro_offer_territories", [])
            priced_territories = repair_summary.get("priced_territories", [])
            intro_territories = repair_summary.get("intro_offer_territories", [])
            missing_any_territories = sorted(set(missing_price_territories) | set(missing_intro_territories))

            st.markdown("**Repair Analysis**")
            analysis_col1, analysis_col2, analysis_col3, analysis_col4 = st.columns(4)
            analysis_col1.caption(
                f"Enabled territories: {len(current_territories)} | With full prices: {len(priced_territories)}"
            )
            analysis_col2.caption(
                f"With intro offers: {len(intro_territories)} | Missing intro offers: {len(missing_intro_territories)}"
            )
            analysis_col3.caption(f"Missing full prices: {len(missing_price_territories)}")
            analysis_col4.caption(f"Any repair gaps: {len(missing_any_territories)}")
            if missing_price_territories:
                st.warning(
                    "Missing full prices: "
                    + ", ".join(
                        f"{territory_lookup.get(code, {}).get('name', code)} ({code})"
                        for code in missing_price_territories
                    )
                )
            else:
                st.success("No missing full-price territories detected.")
            if missing_intro_territories:
                st.warning(
                    "Missing intro offers: "
                    + ", ".join(
                        f"{territory_lookup.get(code, {}).get('name', code)} ({code})"
                        for code in missing_intro_territories
                    )
                )
            else:
                st.info("No missing intro-offer territories detected.")

            if missing_price_territories and not missing_intro_territories:
                st.info("Recommended action: repair only full prices. Intro-offer repair is not needed.")
            elif missing_intro_territories and not missing_price_territories:
                st.info("Recommended action: repair only intro offers for the missing territories.")
            elif missing_price_territories and missing_intro_territories:
                st.info("Recommended action: repair the union of missing full-price and intro-offer territories.")
            else:
                st.success("No repair gaps detected. You only need Modify SKU if you want to change data intentionally.")

            preset_col1, preset_col2, preset_col3 = st.columns(3)
            if preset_col1.button("Use Missing Full Prices", use_container_width=True):
                st.session_state["modify_territories"] = missing_price_territories
                st.session_state["modify_intro_enabled"] = False
                st.rerun()
            if preset_col2.button("Use Missing Intro Offers", use_container_width=True):
                st.session_state["modify_territories"] = missing_intro_territories
                st.session_state["modify_intro_enabled"] = True
                st.rerun()
            if preset_col3.button("Use Any Missing Territories", use_container_width=True):
                st.session_state["modify_territories"] = missing_any_territories
                st.session_state["modify_intro_enabled"] = bool(missing_intro_territories)
                st.rerun()

            modify_group_name = st.text_input(
                "Subscription Group Reference Name",
                key="modify_group_name",
                help="Needed only so the update run can resolve the existing subscription group.",
            )
            modify_name = st.text_input(
                "Reference / Display Name",
                value=subscription_attributes.get("name", current_en_us.get("name", "")),
                key="modify_name",
            )
            st.text_input(
                "Duration",
                value=subscription_attributes.get("subscriptionPeriod", ""),
                disabled=True,
                help="Duration is treated as immutable in this dashboard workflow.",
            )
            modify_review_note = st.text_area(
                "Review Note",
                value=subscription_attributes.get("reviewNote", ""),
                key="modify_review_note",
                height=90,
            )
            st.markdown("**Territory Repair Scope**")
            modify_localizations = render_localization_fields("modify_loc", existing=localization_map)
            st.markdown("**Availability**")
            modify_update_availability = st.checkbox(
                "Update App Store availability during this modify run",
                key="modify_update_availability",
                value=False,
                help="Off by default so repair runs do not accidentally shrink country availability.",
            )
            modify_availability_mode = st.radio(
                "Availability Scope",
                options=[
                    "Keep current availability",
                    "Set all available countries",
                    "Use selected repair territories",
                ],
                index=0,
                key="modify_availability_mode",
                disabled=not modify_update_availability,
                horizontal=True,
            )
            modify_all_countries = st.checkbox(
                "Use all available countries",
                key="modify_all_countries",
                value=False,
            )
            if modify_all_countries:
                modify_territories = sorted(territory_lookup.keys())
                st.caption(f"All available countries selected: {len(modify_territories)}")
            else:
                modify_territories = st.multiselect(
                    "Territories to update or repair",
                    options=sorted(territory_lookup.keys()),
                    default=st.session_state.get("modify_territories", current_territories),
                    format_func=lambda code: f"{territory_lookup.get(code, {}).get('name', code)} ({code})",
                    key="modify_territories",
                )
            modify_intro_enabled = st.checkbox(
                "Repair or create introductory offer for the selected territories",
                key="modify_intro_enabled",
                value=st.session_state.get("modify_intro_enabled", False),
            )
            modify_intro_type = st.selectbox(
                "Offer Type",
                options=["FREE_TRIAL", "PAY_AS_YOU_GO", "PAY_UP_FRONT"],
                key="modify_intro_type",
                disabled=not modify_intro_enabled,
            )
            modify_intro_col1, modify_intro_col2 = st.columns(2)
            modify_intro_periods = modify_intro_col1.number_input(
                "Number of Periods",
                min_value=1,
                value=1,
                step=1,
                key="modify_intro_periods",
                disabled=not modify_intro_enabled,
            )
            modify_intro_unit = modify_intro_col2.selectbox(
                "Offer Duration Unit",
                options=["DAY", "WEEK", "MONTH", "YEAR"],
                index=1,
                key="modify_intro_unit",
                disabled=not modify_intro_enabled,
            )
            modify_autofill_from_austria = st.checkbox(
                "Autofill any missing countries from Austria's Apple-matched price tier",
                value=True,
                key="modify_autofill_from_austria",
                disabled=not bool(modify_territories),
            )
            modify_anchor_col1, modify_anchor_col2 = st.columns(2)
            modify_anchor_price = modify_anchor_col1.text_input(
                "Austria Anchor Full Price",
                value="",
                key="modify_anchor_price",
                disabled=not modify_autofill_from_austria,
            )
            modify_anchor_intro_price = modify_anchor_col2.text_input(
                "Austria Anchor Intro Price",
                value="",
                key="modify_anchor_intro_price",
                disabled=not (modify_autofill_from_austria and modify_intro_enabled),
            )

            modify_template = (
                build_price_template(
                    modify_territories,
                    territory_lookup,
                    include_intro_price=modify_intro_enabled,
                )
                if modify_territories else b""
            )
            st.download_button(
                "Download Pricing CSV Template",
                data=modify_template,
                file_name=f"{modify_product_id.strip()}_pricing_template.csv",
                mime="text/csv",
                disabled=not bool(modify_template),
                use_container_width=True,
            )
            modify_csv = st.file_uploader("Upload Filled Pricing CSV", type=["csv"], key="modify_csv")

            modify_clicked = st.button("Run Modify SKU", type="primary", use_container_width=True)
            if modify_clicked:
                try:
                    if not modify_group_name.strip():
                        raise InputValidationError("Enter the subscription group reference name for this SKU.")
                    if "en-US" not in modify_localizations:
                        raise InputValidationError("Fill in the English (US) display name and description.")
                    if not modify_territories:
                        raise InputValidationError("Select at least one territory to repair or update.")
                    if modify_territories and modify_csv is None:
                        raise InputValidationError("Upload a filled pricing CSV before running the modify flow.")
                    manual_prices = read_price_csv(
                        modify_csv,
                        modify_territories,
                        require_intro_price=modify_intro_enabled,
                        allow_missing_selected=modify_autofill_from_austria,
                        allow_blank_prices=modify_autofill_from_austria,
                        ignore_extra_rows=True,
                    )
                    if modify_autofill_from_austria:
                        if not modify_anchor_price.strip():
                            raise InputValidationError("Enter the Austria anchor full price.")
                        if modify_intro_enabled and not modify_anchor_intro_price.strip():
                            raise InputValidationError("Enter the Austria anchor intro price.")
                        manual_prices = upsert_anchor_price_rows(
                            manual_prices,
                            anchor_territory="AUT",
                            anchor_price=modify_anchor_price.strip(),
                            anchor_intro_price=modify_anchor_intro_price.strip() if modify_intro_enabled else None,
                        )
                    if dry_run and manual_prices:
                        validated, _ = run_live_action(
                            lambda automation: automation.validate_manual_prices(subscription_id, manual_prices),
                            dry_run=False,
                            verbose=verbose,
                        )
                        st.info(f"Validated {len(validated)} territory prices against live App Store price points.")

                    subscription_payload = {
                        "product_id": modify_product_id.strip(),
                        "name": modify_name.strip(),
                        "duration": subscription_attributes.get("subscriptionPeriod", ""),
                        "review_note": modify_review_note.strip(),
                        "submit_for_review": False,
                        "pricing_territories": modify_territories,
                        "availability_territories": (
                            current_territories
                            if not modify_update_availability or modify_availability_mode == "Keep current availability"
                            else (
                                sorted(territory_lookup.keys())
                                if modify_availability_mode == "Set all available countries"
                                else modify_territories
                            )
                        ),
                        "manual_prices": manual_prices,
                        "autofill_anchor_territory": "AUT",
                        "localizations": modify_localizations,
                    }
                    introductory_offer_payload = None
                    if modify_intro_enabled:
                        introductory_offer_payload = {
                            "subscription_product_id": modify_product_id.strip(),
                            "offer_type": modify_intro_type,
                            "duration_periods": int(modify_intro_periods),
                            "duration_unit": modify_intro_unit,
                            "territories": modify_territories,
                            "manual_prices": [
                                {
                                    "territory": row["territory"],
                                    "price": row.get("intro_price", ""),
                                }
                                for row in manual_prices
                            ],
                            "autofill_anchor_territory": "AUT",
                        }
                    result, logs = run_subscription_process(
                        dry_run=dry_run,
                        verbose=verbose,
                        app_id=saved_settings["app_id"],
                        group_name=modify_group_name.strip(),
                        group_display_name=None,
                        subscription_payload=subscription_payload,
                        introductory_offer_payload=introductory_offer_payload,
                    )
                    if result["failures"]:
                        st.error("The modify flow completed with errors.")
                        render_run_report(result)
                        st.json(result)
                    else:
                        st.success("Subscription flow completed.")
                        render_run_report(result)
                        st.json(result)
                    if logs:
                        st.text_area("Run Logs", logs, height=260)
                except Exception as exc:
                    st.error(str(exc))
        elif requested_product_id:
            st.info("Click 'Load Existing SKU' to load the current product into the modify form.")


if st.session_state.get("last_connection_log"):
    with st.expander("Latest Connection Log"):
        st.text(st.session_state["last_connection_log"])
