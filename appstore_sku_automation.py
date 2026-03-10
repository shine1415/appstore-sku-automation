#!/usr/bin/env python3
"""App Store Connect subscription SKU and offer automation.

This script automates subscription groups, subscriptions, introductory offers,
promotional offers, offer codes, and win-back offers via the official
App Store Connect API.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import logging
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import jwt
import requests
from dotenv import load_dotenv


ASC_API_BASE = "https://api.appstoreconnect.apple.com/v1"
JWT_TTL_SECONDS = 19 * 60
DEFAULT_TIMEOUT = 60
WRITE_REQUEST_DELAY_SECONDS = float(os.getenv("ASC_WRITE_REQUEST_DELAY_SECONDS", "0.15"))
PAGINATE_PAGE_DELAY_SECONDS = float(os.getenv("ASC_PAGINATE_PAGE_DELAY_SECONDS", "0.05"))
TERRITORY_STEP_DELAY_SECONDS = float(os.getenv("ASC_TERRITORY_STEP_DELAY_SECONDS", "0.10"))
NEW_SUBSCRIPTION_WARMUP_SECONDS = float(os.getenv("ASC_NEW_SUBSCRIPTION_WARMUP_SECONDS", "8"))
POST_AVAILABILITY_WARMUP_SECONDS = float(os.getenv("ASC_POST_AVAILABILITY_WARMUP_SECONDS", "5"))
PRICING_RELATIONSHIP_RETRY_ATTEMPTS = int(os.getenv("ASC_PRICING_RELATIONSHIP_RETRY_ATTEMPTS", "4"))
PRICING_RELATIONSHIP_RETRY_DELAY_SECONDS = float(os.getenv("ASC_PRICING_RELATIONSHIP_RETRY_DELAY_SECONDS", "4"))

SUPPORTED_OFFER_TYPES = {"FREE_TRIAL", "PAY_UP_FRONT", "PAY_AS_YOU_GO"}
SUPPORTED_DURATIONS = {
    "ONE_WEEK",
    "ONE_MONTH",
    "TWO_MONTHS",
    "THREE_MONTHS",
    "SIX_MONTHS",
    "ONE_YEAR",
}
SUPPORTED_OFFER_DURATIONS = {
    "THREE_DAYS",
    "ONE_WEEK",
    "TWO_WEEKS",
    "ONE_MONTH",
    "TWO_MONTHS",
    "THREE_MONTHS",
    "SIX_MONTHS",
    "ONE_YEAR",
}
SUPPORTED_ONLY_MODES = {
    "subscription_groups",
    "subscriptions",
    "introductory",
    "promotional",
    "offer_codes",
    "win_back",
}
REQUIRED_LOCALES = ["en-US", "en-GB", "de-DE", "it", "fr-FR"]

# Common input (ISO-2) to API filter code (ISO-3 where commonly expected).
TERRITORY_CODE_MAP = {
    "US": "USA",
    "GB": "GBR",
    "AL": "ALB",
    "DE": "DEU",
    "FR": "FRA",
    "IT": "ITA",
    "GR": "GRC",
    "EL": "GRC",
    "TR": "TUR",
    "CA": "CAN",
    "AU": "AUS",
    "NZ": "NZL",
}


class AppStoreAPIError(Exception):
    pass


class InputValidationError(Exception):
    pass


ISO2_TO_TERRITORY_CODE = {
    "AE": "ARE",
    "AL": "ALB",
    "AR": "ARG",
    "AT": "AUT",
    "AU": "AUS",
    "BE": "BEL",
    "BG": "BGR",
    "BH": "BHR",
    "BR": "BRA",
    "CA": "CAN",
    "CH": "CHE",
    "CL": "CHL",
    "CN": "CHN",
    "CO": "COL",
    "CY": "CYP",
    "CZ": "CZE",
    "DE": "DEU",
    "DK": "DNK",
    "EE": "EST",
    "EG": "EGY",
    "ES": "ESP",
    "FI": "FIN",
    "FR": "FRA",
    "GB": "GBR",
    "GR": "GRC",
    "HK": "HKG",
    "HR": "HRV",
    "HU": "HUN",
    "ID": "IDN",
    "IE": "IRL",
    "IL": "ISR",
    "IN": "IND",
    "IS": "ISL",
    "IT": "ITA",
    "JP": "JPN",
    "KR": "KOR",
    "KZ": "KAZ",
    "LT": "LTU",
    "LU": "LUX",
    "LV": "LVA",
    "MX": "MEX",
    "MY": "MYS",
    "NG": "NGA",
    "NL": "NLD",
    "NO": "NOR",
    "NZ": "NZL",
    "PE": "PER",
    "PH": "PHL",
    "PK": "PAK",
    "PL": "POL",
    "PT": "PRT",
    "QA": "QAT",
    "RO": "ROU",
    "RU": "RUS",
    "SA": "SAU",
    "SE": "SWE",
    "SG": "SGP",
    "SK": "SVK",
    "SI": "SVN",
    "TH": "THA",
    "TR": "TUR",
    "TW": "TWN",
    "TZ": "TZA",
    "UA": "UKR",
    "US": "USA",
    "VN": "VNM",
    "ZA": "ZAF",
}


class JWTTokenProvider:
    """Creates and refreshes App Store Connect JWT tokens."""

    def __init__(self, key_id: str, issuer_id: str, private_key: str) -> None:
        self.key_id = key_id
        self.issuer_id = issuer_id
        self.private_key = private_key
        self._token: Optional[str] = None
        self._expires_at: Optional[datetime] = None

    def get_token(self) -> str:
        now = datetime.now(timezone.utc)
        if self._token and self._expires_at and now < self._expires_at:
            return self._token

        exp = now + timedelta(seconds=JWT_TTL_SECONDS)
        payload = {
            "iss": self.issuer_id,
            "iat": int(now.timestamp()),
            "exp": int(exp.timestamp()),
            "aud": "appstoreconnect-v1",
        }
        headers = {"alg": "ES256", "kid": self.key_id, "typ": "JWT"}

        self._token = jwt.encode(payload, self.private_key, algorithm="ES256", headers=headers)
        self._expires_at = exp - timedelta(seconds=30)
        return self._token


class AppStoreConnectClient:
    def __init__(self, token_provider: JWTTokenProvider, dry_run: bool, logger: logging.Logger) -> None:
        self.token_provider = token_provider
        self.dry_run = dry_run
        self.logger = logger
        self.session = requests.Session()

    @staticmethod
    def _retry_delay_seconds(response: requests.Response, attempt: int, base_backoff: int = 2) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                return max(float(retry_after), 1.0)
            except ValueError:
                pass
        return float(base_backoff ** (attempt + 1))

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token_provider.get_token()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _maybe_sleep_after_write(self, method: str, path: str) -> None:
        if method not in {"POST", "PATCH", "DELETE"} or WRITE_REQUEST_DELAY_SECONDS <= 0:
            return
        self.logger.debug(
            "Pacing %s %s for %.2fs to reduce App Store Connect throttling",
            method,
            path,
            WRITE_REQUEST_DELAY_SECONDS,
        )
        time.sleep(WRITE_REQUEST_DELAY_SECONDS)

    def request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
        allow_dry_run_skip: bool = True,
    ) -> Dict[str, Any]:
        method = method.upper()
        url = f"{ASC_API_BASE}{path}"

        if self.dry_run and method in {"POST", "PATCH", "DELETE"} and allow_dry_run_skip:
            self.logger.info("[DRY-RUN] %s %s payload=%s", method, url, json.dumps(payload or {}))
            return {"dry_run": True, "data": {"id": f"dryrun-{uuid.uuid4()}"}}

        retries = 7
        backoff = 2
        for attempt in range(retries):
            response = self.session.request(
                method,
                url,
                headers=self._headers(),
                params=params,
                json=payload,
                timeout=DEFAULT_TIMEOUT,
            )
            self.logger.debug(
                "API %s %s status=%s params=%s payload=%s response=%s",
                method,
                path,
                response.status_code,
                params,
                payload,
                response.text[:2000],
            )

            if response.status_code in (429, 500, 502, 503, 504):
                if attempt < retries - 1:
                    sleep_for = self._retry_delay_seconds(response, attempt, backoff)
                    self.logger.warning(
                        "Transient API error status=%s on %s %s. Retrying in %ss (%s/%s)",
                        response.status_code,
                        method,
                        path,
                        sleep_for,
                        attempt + 1,
                        retries,
                    )
                    time.sleep(sleep_for)
                    continue

            if response.status_code >= 400:
                raise AppStoreAPIError(self._format_error(response))

            if not response.text:
                self._maybe_sleep_after_write(method, path)
                return {}

            body = response.json()
            self._maybe_sleep_after_write(method, path)
            return body

        raise AppStoreAPIError(f"Failed after retries: {method} {path}")

    @staticmethod
    def _format_error(response: requests.Response) -> str:
        try:
            body = response.json()
        except Exception:
            return f"HTTP {response.status_code}: {response.text}"

        if isinstance(body, dict) and "errors" in body:
            parts = []
            for e in body.get("errors", []):
                status = e.get("status", response.status_code)
                code = e.get("code", "unknown")
                title = e.get("title", "")
                detail = e.get("detail", "")
                parts.append(f"[{status}/{code}] {title}: {detail}")
            return " | ".join(parts)

        return f"HTTP {response.status_code}: {body}"

    def paginate(self, path: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        next_url: Optional[str] = f"{ASC_API_BASE}{path}"
        current_params = dict(params or {})
        retries = 7
        backoff = 2

        while next_url:
            response = None
            for attempt in range(retries):
                response = self.session.get(
                    next_url,
                    headers=self._headers(),
                    params=current_params,
                    timeout=DEFAULT_TIMEOUT,
                )
                self.logger.debug("API GET %s status=%s", next_url, response.status_code)
                if response.status_code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                    sleep_for = self._retry_delay_seconds(response, attempt, backoff)
                    self.logger.warning(
                        "Transient API error status=%s on GET %s. Retrying in %ss (%s/%s)",
                        response.status_code,
                        next_url,
                        sleep_for,
                        attempt + 1,
                        retries,
                    )
                    time.sleep(sleep_for)
                    continue
                break

            assert response is not None
            if response.status_code >= 400:
                raise AppStoreAPIError(self._format_error(response))

            body = response.json()
            results.extend(body.get("data", []))
            next_url = body.get("links", {}).get("next")
            current_params = None
            if next_url and PAGINATE_PAGE_DELAY_SECONDS > 0:
                self.logger.debug(
                    "Pacing paginated GET %s for %.2fs to reduce App Store Connect throttling",
                    path,
                    PAGINATE_PAGE_DELAY_SECONDS,
                )
                time.sleep(PAGINATE_PAGE_DELAY_SECONDS)

        return results


class InAppPurchaseSignatureService:
    """Generates StoreKit promotional offer signatures (JWS) server-side."""

    def __init__(self, issuer_id: str, key_id: str, private_key: str) -> None:
        self.issuer_id = issuer_id
        self.key_id = key_id
        self.private_key = private_key

    def generate_signature(
        self,
        bundle_id: str,
        product_id: str,
        offer_id: str,
        application_username: str,
        nonce: Optional[str] = None,
        timestamp_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        nonce = nonce or str(uuid.uuid4())
        timestamp_ms = timestamp_ms or int(time.time() * 1000)

        payload = {
            "iss": self.issuer_id,
            "iat": int(time.time()),
            "bid": bundle_id,
            "pid": product_id,
            "offerId": offer_id,
            "applicationUsername": application_username,
            "nonce": nonce,
            "timestamp": timestamp_ms,
        }
        headers = {"alg": "ES256", "kid": self.key_id, "typ": "JWT"}
        signature = jwt.encode(payload, self.private_key, algorithm="ES256", headers=headers)
        return {
            "keyId": self.key_id,
            "issuerId": self.issuer_id,
            "nonce": nonce,
            "timestamp": timestamp_ms,
            "signature": signature,
        }


@dataclass
class RunStats:
    subscriptions_created: int = 0
    introductory_offers_created: int = 0
    promotional_offers_created: int = 0
    offer_codes_generated: int = 0
    win_back_offers_created: int = 0
    failures: List[Dict[str, Any]] = field(default_factory=list)
    created_product_ids: List[str] = field(default_factory=list)
    created_offer_identifiers: List[str] = field(default_factory=list)
    price_adjustments: List[Dict[str, Any]] = field(default_factory=list)


class SKUAutomation:
    def __init__(
        self,
        client: AppStoreConnectClient,
        config: Dict[str, Any],
        logger: logging.Logger,
        selected_steps: Optional[set[str]] = None,
        territory_override: Optional[List[str]] = None,
        rollback_on_failure: bool = False,
    ) -> None:
        self.client = client
        self.config = config
        self.logger = logger
        self.selected_steps = selected_steps
        self.territory_override = territory_override
        self.rollback_on_failure = rollback_on_failure
        self.stats = RunStats()
        self.created_resources: List[Tuple[str, str]] = []
        self.subscription_ids_by_product_id: Dict[str, str] = {}
        self.group_ids_by_reference_name: Dict[Tuple[str, str], str] = {}
        self.group_list_cache: Dict[str, List[Dict[str, Any]]] = {}
        self.group_subscriptions_cache: Dict[str, List[Dict[str, Any]]] = {}
        self.price_points_cache: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        self.intro_offers_cache: Dict[str, List[Dict[str, Any]]] = {}

    def _pace_territory_step(self, label: str, territory: str) -> None:
        if TERRITORY_STEP_DELAY_SECONDS <= 0:
            return
        self.logger.debug(
            "Pacing %s for %s by %.2fs to reduce App Store Connect throttling",
            label,
            territory,
            TERRITORY_STEP_DELAY_SECONDS,
        )
        time.sleep(TERRITORY_STEP_DELAY_SECONDS)

    def _is_retryable_pricing_relationship_error(self, exc: Exception) -> bool:
        if not isinstance(exc, AppStoreAPIError):
            return False
        message = str(exc)
        return (
            "ENTITY_ERROR.RELATIONSHIP.INVALID" in message
            and "pricing information" in message.lower()
        )

    def _warm_subscription_pricing_state(self, product_id: str, stage: str, delay_seconds: float) -> None:
        if delay_seconds <= 0:
            return
        self.logger.info(
            "Waiting %.1fs after %s for %s so App Store Connect pricing state can settle",
            delay_seconds,
            stage,
            product_id,
        )
        time.sleep(delay_seconds)

    def run(self, input_data: Dict[str, Any]) -> RunStats:
        self.validate_input(input_data)

        group_id = None
        if self._enabled("subscription_groups") or self._enabled("subscriptions"):
            group_id = self.ensure_subscription_group(input_data)

        if self._enabled("subscriptions"):
            self.process_subscriptions(input_data, group_id)

        if self._enabled("introductory"):
            self.process_introductory_offers(input_data)

        if self._enabled("promotional"):
            self.process_promotional_offers(input_data)

        if self._enabled("offer_codes"):
            self.process_offer_codes(input_data)

        if self._enabled("win_back"):
            self.process_win_back_offers(input_data)

        return self.stats

    def validate_input(self, data: Dict[str, Any]) -> None:
        missing = [key for key in ["app_id", "subscriptions"] if key not in data]
        if missing:
            raise InputValidationError(f"Missing required top-level fields: {missing}")

        product_ids = [s.get("product_id") for s in data.get("subscriptions", [])]
        duplicates = {p for p in product_ids if p and product_ids.count(p) > 1}
        if duplicates:
            raise InputValidationError(f"Duplicate product IDs in input: {sorted(duplicates)}")

        for s in data.get("subscriptions", []):
            required = ["product_id", "name", "duration"]
            missing_fields = [f for f in required if not s.get(f)]
            if missing_fields:
                raise InputValidationError(
                    f"Subscription {s.get('product_id', '<unknown>')} missing fields: {missing_fields}"
                )
            if s["duration"] not in SUPPORTED_DURATIONS:
                raise InputValidationError(
                    f"Subscription {s['product_id']} has invalid duration '{s['duration']}'. "
                    f"Allowed: {sorted(SUPPORTED_DURATIONS)}"
                )
            for row in s.get("manual_prices", []):
                territory = row.get("territory") or row.get("territory_code")
                if not territory:
                    raise InputValidationError(
                        f"Subscription {s['product_id']} contains a manual price row without territory_code"
                    )
                if row.get("price") in (None, ""):
                    raise InputValidationError(
                        f"Subscription {s['product_id']} is missing a price for territory {territory}"
                    )
            self._validate_localizations(s)

        for offer in data.get("introductory_offers", []):
            self._validate_offer_type(offer, "introductory_offer")
            build_offer_duration(offer.get("duration_unit", "WEEK"), int(offer.get("duration_periods", 1)))
            if offer.get("start_date") and offer.get("end_date") and offer["start_date"] > offer["end_date"]:
                raise InputValidationError(
                    f"Intro offer for {offer.get('subscription_product_id')} has start_date after end_date"
                )
            for row in offer.get("manual_prices", []):
                territory = row.get("territory") or row.get("territory_code")
                if not territory:
                    raise InputValidationError(
                        f"Introductory offer for {offer.get('subscription_product_id')} has a row without territory"
                    )
                if row.get("price") in (None, ""):
                    raise InputValidationError(
                        f"Introductory offer for {offer.get('subscription_product_id')} is missing a price for {territory}"
                    )

        for offer in data.get("promotional_offers", []):
            self._validate_offer_type(offer, "promotional_offer")
            if not offer.get("reference_name"):
                raise InputValidationError("Promotional offer missing reference_name")
            if not offer.get("offer_identifier"):
                raise InputValidationError("Promotional offer missing offer_identifier")

        for offer in data.get("offer_codes", []):
            self._validate_offer_type(offer, "offer_code")
            if not offer.get("reference_name"):
                raise InputValidationError("Offer code missing reference_name")
            if offer.get("code_type") == "CUSTOM" and not offer.get("custom_codes"):
                raise InputValidationError("CUSTOM offer code requires non-empty custom_codes")
            if offer.get("max_redemptions", 0) > 1_000_000:
                raise InputValidationError("Offer code max_redemptions exceeds 1,000,000 quarterly cap")

        for offer in data.get("win_back_offers", []):
            self._validate_offer_type(offer, "win_back_offer")
            if not offer.get("offer_identifier"):
                raise InputValidationError("Win-back offer missing offer_identifier")

    def _validate_localizations(self, subscription: Dict[str, Any]) -> None:
        localizations = subscription.get("localizations", {})
        missing = [locale for locale in REQUIRED_LOCALES if locale not in localizations]
        if missing:
            self.logger.warning(
                "Subscription %s is missing recommended localizations: %s",
                subscription.get("product_id"),
                ", ".join(missing),
            )

    @staticmethod
    def _validate_offer_type(payload: Dict[str, Any], label: str) -> None:
        offer_type = payload.get("offer_type")
        if offer_type not in SUPPORTED_OFFER_TYPES:
            raise InputValidationError(
                f"{label} for {payload.get('subscription_product_id')} has invalid offer_type '{offer_type}'"
            )

    def _enabled(self, step: str) -> bool:
        return self.selected_steps is None or step in self.selected_steps

    def list_apps(self) -> List[Dict[str, Any]]:
        return self.client.paginate("/apps", params={"limit": 200})

    def list_territories(self) -> List[Dict[str, Any]]:
        return self.client.paginate("/territories", params={"limit": 200})

    def list_app_subscription_groups(self, app_id: str) -> List[Dict[str, Any]]:
        if app_id not in self.group_list_cache:
            self.group_list_cache[app_id] = self.client.paginate(
                f"/apps/{app_id}/subscriptionGroups",
                params={"limit": 200},
            )
        return self.group_list_cache[app_id]

    def list_group_subscriptions(self, group_id: str) -> List[Dict[str, Any]]:
        if group_id not in self.group_subscriptions_cache:
            self.group_subscriptions_cache[group_id] = self.client.paginate(
                f"/subscriptionGroups/{group_id}/subscriptions",
                params={"limit": 200},
            )
        return self.group_subscriptions_cache[group_id]

    def get_subscription_by_product_id(
        self,
        app_id: str,
        product_id: str,
        group_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        group_ids: List[str]
        if group_id:
            group_ids = [group_id]
        else:
            groups = self.list_app_subscription_groups(app_id)
            group_ids = [item["id"] for item in groups]

        for current_group_id in group_ids:
            subscriptions = self.list_group_subscriptions(current_group_id)
            for item in subscriptions:
                if item.get("attributes", {}).get("productId") == product_id:
                    return item
        return None

    def get_subscription_localizations(self, subscription_id: str) -> List[Dict[str, Any]]:
        return self.client.paginate(
            f"/subscriptions/{subscription_id}/subscriptionLocalizations",
            params={"limit": 200},
        )

    def get_subscription_availability(self, subscription_id: str) -> Dict[str, Any]:
        response = self.client.request(
            "GET",
            f"/subscriptions/{subscription_id}",
            params={"fields[subscriptions]": "subscriptionAvailability", "include": "subscriptionAvailability"},
        )
        relationships = response.get("data", {}).get("relationships", {})
        availability_rel = relationships.get("subscriptionAvailability", {}).get("data")
        if not availability_rel:
            return {"id": None, "territories": [], "available_in_new_territories": False}

        availability_id = availability_rel["id"]
        availability = self.client.request(
            "GET",
            f"/subscriptionAvailabilities/{availability_id}",
            params={},
        )
        included = availability.get("included", [])
        related_territories = self.client.paginate(
            f"/subscriptionAvailabilities/{availability_id}/availableTerritories",
            params={"limit": 200},
        )
        territories = sorted(
            {
                normalize_territory(
                    item.get("attributes", {}).get("code")
                    or item.get("id", "")
                )
                for item in [*included, *related_territories]
                if item.get("type") == "territories"
                and (
                    item.get("attributes", {}).get("code")
                    or item.get("id")
                )
            }
        )
        attributes = availability.get("data", {}).get("attributes", {})
        return {
            "id": availability_id,
            "territories": territories,
            "available_in_new_territories": bool(attributes.get("availableInNewTerritories", False)),
        }

    def get_subscription_summary(self, app_id: str, product_id: str) -> Dict[str, Any]:
        subscription = self.get_subscription_by_product_id(app_id, product_id)
        if not subscription:
            raise InputValidationError(f"Subscription with product_id={product_id} does not exist")

        subscription_id = subscription["id"]
        localizations = self.get_subscription_localizations(subscription_id)
        availability = self.get_subscription_availability(subscription_id)
        prices = self.get_subscription_prices(subscription_id)
        intro_offers = self.get_subscription_introductory_offers(subscription_id)
        price_territories = sorted(self._extract_subscription_price_territories(prices))
        intro_offer_territories = sorted(self._extract_intro_offer_territories(intro_offers))
        available_territories = availability.get("territories", [])
        return {
            "id": subscription_id,
            "attributes": subscription.get("attributes", {}),
            "localizations": localizations,
            "availability": availability,
            "repair_summary": {
                "priced_territories": price_territories,
                "intro_offer_territories": intro_offer_territories,
                "missing_price_territories": sorted(set(available_territories) - set(price_territories)),
                "missing_intro_offer_territories": sorted(set(available_territories) - set(intro_offer_territories)),
            },
        }

    def get_subscription_prices(self, subscription_id: str) -> List[Dict[str, Any]]:
        return self.client.paginate(
            f"/subscriptions/{subscription_id}/prices",
            params={"limit": 200, "include": "subscriptionPricePoint"},
        )

    def get_subscription_introductory_offers(self, subscription_id: str) -> List[Dict[str, Any]]:
        return self.client.paginate(
            f"/subscriptions/{subscription_id}/introductoryOffers",
            params={"limit": 200, "include": "subscriptionPricePoint"},
        )

    def _extract_subscription_price_territories(self, prices: List[Dict[str, Any]]) -> set[str]:
        territories: set[str] = set()
        for item in prices:
            territory = self._extract_subscription_price_territory(item)
            if territory:
                territories.add(territory)
        return territories

    def _extract_subscription_price_territory(self, item: Dict[str, Any]) -> Optional[str]:
        attributes = item.get("attributes", {})
        for key in ("territory", "territoryCode"):
            code = normalize_territory(attributes.get(key) or "")
            if code:
                return code

        relationships = item.get("relationships", {})
        price_point_rel = relationships.get("subscriptionPricePoint", {}).get("data", {})
        price_point_id = price_point_rel.get("id")
        if price_point_id:
            decoded_territory = self._extract_price_point_territory_code(price_point_id)
            if decoded_territory:
                return decoded_territory

        decoded_price_id = self._extract_subscription_price_country_code(item.get("id", ""))
        if decoded_price_id:
            return decoded_price_id
        return None

    @staticmethod
    def _extract_subscription_price_country_code(price_id: str) -> Optional[str]:
        try:
            padded = price_id + "=" * (-len(price_id) % 4)
            decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
            payload = json.loads(decoded)
        except Exception:
            return None
        code = str(payload.get("c", "")).upper()
        if len(code) == 3:
            return normalize_territory(code)
        return ISO2_TO_TERRITORY_CODE.get(code)

    @staticmethod
    def _extract_price_point_territory_code(price_point_id: str) -> Optional[str]:
        try:
            padded = price_point_id + "=" * (-len(price_point_id) % 4)
            decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
            payload = json.loads(decoded)
        except Exception:
            return None
        code = str(payload.get("t", "")).upper()
        return normalize_territory(code) if code else None

    @staticmethod
    def _extract_intro_offer_territories(intro_offers: List[Dict[str, Any]]) -> set[str]:
        territories: set[str] = set()
        for item in intro_offers:
            attrs = item.get("attributes", {})
            code = normalize_territory(attrs.get("territory") or attrs.get("territoryCode") or "")
            if not code:
                relationships = item.get("relationships", {})
                price_point_rel = relationships.get("subscriptionPricePoint", {}).get("data", {})
                price_point_id = price_point_rel.get("id")
                if price_point_id:
                    code = SKUAutomation._extract_price_point_territory_code(price_point_id) or ""
            if code:
                territories.add(code)
        return territories

    def ensure_subscription_group(self, data: Dict[str, Any]) -> Optional[str]:
        group = data.get("subscription_group")
        if not group:
            self.logger.warning("No subscription_group config found; subscription creation will fail without group IDs.")
            return None

        reference_name = group["name"]
        display_name = group.get("display_name", reference_name)
        cache_key = (data["app_id"], reference_name)
        if cache_key in self.group_ids_by_reference_name:
            return self.group_ids_by_reference_name[cache_key]

        existing = self.list_app_subscription_groups(data["app_id"])
        for item in existing:
            attributes = item.get("attributes", {})
            if attributes.get("referenceName") == reference_name:
                group_id = item["id"]
                self.group_ids_by_reference_name[cache_key] = group_id
                self.logger.info("Using existing subscription group %s (%s)", reference_name, group_id)
                return group_id

        payload = {
            "data": {
                "type": "subscriptionGroups",
                "attributes": {
                    "referenceName": reference_name,
                    "name": display_name,
                },
                "relationships": {
                    "app": {
                        "data": {
                            "type": "apps",
                            "id": data["app_id"],
                        }
                    }
                },
            }
        }
        res = self.client.request("POST", "/subscriptionGroups", payload=payload)
        group_id = res["data"]["id"]
        self.group_ids_by_reference_name[cache_key] = group_id
        self.group_list_cache.pop(data["app_id"], None)
        self.created_resources.append(("/subscriptionGroups", group_id))
        self.logger.info("Created subscription group %s (%s)", reference_name, group_id)
        return group_id

    def process_subscriptions(self, data: Dict[str, Any], group_id: Optional[str]) -> None:
        if not group_id:
            raise InputValidationError("No subscription group ID available. Provide subscription_group in input.")

        subscriptions = data.get("subscriptions", [])
        total = len(subscriptions)

        for idx, sub in enumerate(subscriptions, start=1):
            product_id = sub["product_id"]
            self.logger.info("[%s/%s] Processing subscription %s", idx, total, product_id)
            try:
                sub_id, created = self.ensure_subscription(sub, group_id, data["app_id"])
                self.subscription_ids_by_product_id[product_id] = sub_id
                pricing_territories = [
                    normalize_territory(code)
                    for code in (sub.get("pricing_territories") or sub.get("territories") or [])
                ]
                availability_territories_raw = sub.get("availability_territories")
                availability_territories = None
                if availability_territories_raw is not None:
                    availability_territories = [
                        normalize_territory(code)
                        for code in availability_territories_raw
                        if code
                    ]

                if sub.get("manual_prices") and pricing_territories:
                    sub["manual_prices"] = self.expand_manual_prices(
                        subscription_id=sub_id,
                        manual_prices=sub["manual_prices"],
                        target_territories=pricing_territories,
                        anchor_territory=normalize_territory(sub.get("autofill_anchor_territory", "AUT")),
                    )
                if created:
                    self.stats.subscriptions_created += 1
                    self.stats.created_product_ids.append(product_id)
                    self._warm_subscription_pricing_state(product_id, "subscription creation", NEW_SUBSCRIPTION_WARMUP_SECONDS)
                self._run_subscription_follow_up(
                    product_id,
                    "localizations",
                    lambda: self.ensure_subscription_localizations(sub_id, sub),
                )
                if availability_territories:
                    self._run_subscription_follow_up(
                        product_id,
                        "availability",
                        lambda: self.set_subscription_availability(
                            sub_id,
                            availability_territories,
                            available_in_new_territories=bool(sub.get("available_in_new_territories", False)),
                        ),
                    )
                    if created:
                        self._warm_subscription_pricing_state(
                            product_id,
                            "availability update",
                            POST_AVAILABILITY_WARMUP_SECONDS,
                        )
                if sub.get("manual_prices"):
                    self.apply_manual_prices(sub_id, sub["manual_prices"], product_id=product_id)
                if sub.get("base_price_usd") is not None:
                    self._run_subscription_follow_up(
                        product_id,
                        "base_price",
                        lambda: self.ensure_base_price(sub_id, sub["base_price_usd"], pricing_territories or ["US"]),
                    )
                if sub.get("submit_for_review"):
                    self._run_subscription_follow_up(
                        product_id,
                        "review_submission",
                        lambda: self.submit_subscription_for_review(sub_id),
                    )
            except Exception as exc:
                self._record_failure("subscription", product_id, exc)
                if self.rollback_on_failure:
                    self.rollback()
                    raise

    def _run_subscription_follow_up(self, product_id: str, stage: str, fn) -> None:
        try:
            fn()
        except Exception as exc:
            self._record_failure(f"subscription_{stage}", product_id, exc)
            if self.rollback_on_failure:
                self.rollback()
                raise

    def ensure_subscription(self, sub: Dict[str, Any], group_id: str, app_id: str) -> Tuple[str, bool]:
        product_id = sub["product_id"]
        existing = self.get_subscription_by_product_id(app_id, product_id, group_id=group_id)
        if existing:
            sub_id = existing["id"]
            self.update_subscription(sub_id, sub)
            self.logger.info("Subscription already exists for %s (%s)", product_id, sub_id)
            return sub_id, False

        payload = {
            "data": {
                "type": "subscriptions",
                "attributes": {
                    "name": sub["name"],
                    "productId": product_id,
                    "subscriptionPeriod": sub["duration"],
                    "reviewNote": sub.get("review_note", "Automated creation by SKU tool"),
                },
                "relationships": {
                    "group": {"data": {"type": "subscriptionGroups", "id": group_id}},
                },
            }
        }
        res = self.client.request("POST", "/subscriptions", payload=payload)
        sub_id = res["data"]["id"]
        self.group_subscriptions_cache.pop(group_id, None)
        self.created_resources.append(("/subscriptions", sub_id))
        self.logger.info("Created subscription %s (%s)", product_id, sub_id)
        return sub_id, True

    def update_subscription(self, subscription_id: str, sub: Dict[str, Any]) -> None:
        payload = {
            "data": {
                "id": subscription_id,
                "type": "subscriptions",
                "attributes": {
                    "name": sub["name"],
                    "reviewNote": sub.get("review_note", "Updated by SKU tool"),
                },
            }
        }
        self.client.request("PATCH", f"/subscriptions/{subscription_id}", payload=payload)
        self.logger.info("Updated subscription metadata for %s", sub["product_id"])

    def ensure_subscription_localizations(self, subscription_id: str, sub: Dict[str, Any]) -> None:
        if self.client.dry_run and subscription_id.startswith("dryrun-"):
            existing = []
        else:
            existing = self.get_subscription_localizations(subscription_id)
        existing_by_locale = {
            item.get("attributes", {}).get("locale"): item
            for item in existing
            if item.get("attributes", {}).get("locale")
        }

        for locale, loc_data in sub.get("localizations", {}).items():
            name = loc_data.get("name")
            description = loc_data.get("description")
            if not name or not description:
                raise InputValidationError(
                    f"Subscription localization for {sub['product_id']} locale {locale} must contain name and description"
                )

            if locale in existing_by_locale:
                localization = existing_by_locale[locale]
                attributes = localization.get("attributes", {})
                if attributes.get("name") == name and attributes.get("description") == description:
                    continue
                payload = {
                    "data": {
                        "id": localization["id"],
                        "type": "subscriptionLocalizations",
                        "attributes": {
                            "name": name,
                            "description": description,
                        },
                    }
                }
                self.client.request("PATCH", f"/subscriptionLocalizations/{localization['id']}", payload=payload)
                self.logger.info("Updated localization %s for subscription %s", locale, sub["product_id"])
                continue

            payload = {
                "data": {
                    "type": "subscriptionLocalizations",
                    "attributes": {
                        "locale": locale,
                        "name": name,
                        "description": description,
                    },
                    "relationships": {
                        "subscription": {"data": {"type": "subscriptions", "id": subscription_id}}
                    },
                }
            }
            res = self.client.request("POST", "/subscriptionLocalizations", payload=payload)
            self.created_resources.append(("/subscriptionLocalizations", res["data"]["id"]))
            self.logger.info("Added localization %s for subscription %s", locale, sub["product_id"])

    def set_subscription_availability(
        self,
        subscription_id: str,
        territories: List[str],
        available_in_new_territories: bool = False,
    ) -> None:
        territory_codes = sorted({normalize_territory(code) for code in territories if code})
        if not territory_codes:
            return

        payload = {
            "data": {
                "type": "subscriptionAvailabilities",
                "attributes": {
                    "availableInNewTerritories": available_in_new_territories,
                },
                "relationships": {
                    "subscription": {
                        "data": {"type": "subscriptions", "id": subscription_id}
                    },
                    "availableTerritories": {
                        "data": [{"type": "territories", "id": code} for code in territory_codes]
                    },
                },
            }
        }
        self.client.request("POST", "/subscriptionAvailabilities", payload=payload)
        self.logger.info("Updated territory availability for %s territories", len(territory_codes))

    def ensure_base_price(self, subscription_id: str, usd_price: float, territories: List[str]) -> None:
        if self.client.dry_run and subscription_id.startswith("dryrun-"):
            self.logger.info(
                "[DRY-RUN] Skipping live base-price validation for temporary subscription %s",
                subscription_id,
            )
            return

        # For base price we use USA price point and let Apple derive comparable prices.
        usa_code = "USA"
        price_point = self._find_price_point_by_price(subscription_id, usa_code, usd_price)
        if not price_point:
            raise InputValidationError(
                f"No matching USA price point found for ${usd_price}. Check valid App Store price tiers."
            )

        payload = {
            "data": {
                "type": "subscriptionPrices",
                "relationships": {
                    "subscription": {"data": {"type": "subscriptions", "id": subscription_id}},
                    "subscriptionPricePoint": {
                        "data": {"type": "subscriptionPricePoints", "id": price_point["id"]}
                    },
                },
            }
        }
        self.client.request("POST", "/subscriptionPrices", payload=payload)
        self.logger.info("Set base price using USA price point %s", price_point["id"])

        # Optional explicit territory override pricing.
        for territory in territories:
            if territory in {"US", "USA"}:
                continue
            code = normalize_territory(territory)
            pp = self._find_price_point_by_price(subscription_id, code, None)
            if pp:
                self.logger.info("Territory %s comparable pricing available via point %s", code, pp["id"])

    def apply_manual_prices(self, subscription_id: str, manual_prices: List[Dict[str, Any]], product_id: Optional[str] = None) -> None:
        if not manual_prices:
            return
        if self.client.dry_run and subscription_id.startswith("dryrun-"):
            self.logger.info(
                "[DRY-RUN] Skipping live manual price validation for temporary subscription %s",
                subscription_id,
            )
            return

        seen_codes: set[str] = set()
        for row in manual_prices:
            territory = normalize_territory(row.get("territory") or row.get("territory_code") or "")
            if not territory:
                raise InputValidationError("Manual price rows must include a territory or territory_code value")
            if territory in seen_codes:
                raise InputValidationError(f"Duplicate manual price row for territory {territory}")
            seen_codes.add(territory)
            try:
                price_point, resolved_price = self._resolve_price_point(subscription_id, territory, row.get("price"))
                self._create_subscription_price_with_retries(subscription_id, price_point["id"], territory)
                requested_price = str(row.get("price"))
                if resolved_price != requested_price:
                    self.logger.warning(
                        "Adjusted manual price for %s from %s to nearest Apple value %s",
                        territory,
                        requested_price,
                        resolved_price,
                    )
                    self.stats.price_adjustments.append(
                        {
                            "kind": "subscription_price",
                            "territory": territory,
                            "requested_price": requested_price,
                            "resolved_price": resolved_price,
                        }
                    )
                self.logger.info("Applied manual price for %s using point %s", territory, price_point["id"])
            except Exception as exc:
                reference = f"{product_id}:{territory}" if product_id else territory
                self._record_failure("subscription_price", reference, exc)
                if self.rollback_on_failure:
                    self.rollback()
                    raise
            finally:
                self._pace_territory_step("subscription_price", territory)

    def expand_manual_prices(
        self,
        subscription_id: str,
        manual_prices: List[Dict[str, Any]],
        target_territories: List[str],
        anchor_territory: str = "AUT",
    ) -> List[Dict[str, Any]]:
        provided = {
            normalize_territory(row.get("territory") or row.get("territory_code") or ""): {
                "territory": normalize_territory(row.get("territory") or row.get("territory_code") or ""),
                "price": str(row.get("price")),
            }
            for row in manual_prices
        }
        missing = [territory for territory in target_territories if territory not in provided]
        if not missing:
            return list(provided.values())

        if self.client.dry_run and subscription_id.startswith("dryrun-"):
            self.logger.info(
                "[DRY-RUN] Skipping live autofill for %s missing territories using anchor %s",
                len(missing),
                anchor_territory,
            )
            return list(provided.values())

        anchor_row = provided.get(anchor_territory)
        if not anchor_row:
            raise InputValidationError(
                f"Missing {anchor_territory} in CSV. It is required to autofill unlisted territories."
            )

        for territory in missing:
            inferred = self._infer_comparable_price(subscription_id, anchor_territory, anchor_row["price"], territory)
            provided[territory] = {"territory": territory, "price": inferred}
            self.logger.info(
                "Autofilled territory %s from %s anchor price %s -> %s",
                territory,
                anchor_territory,
                anchor_row["price"],
                inferred,
            )
        return [provided[territory] for territory in target_territories]

    def _infer_comparable_price(
        self,
        subscription_id: str,
        anchor_territory: str,
        anchor_price: str,
        target_territory: str,
    ) -> str:
        target_points = self._list_price_points(subscription_id, target_territory)
        anchor_point = self._find_price_point_by_price(subscription_id, anchor_territory, anchor_price)
        if not anchor_point:
            raise InputValidationError(
                f"Could not find Austria anchor price point {anchor_price} for territory {anchor_territory}"
            )

        tier_code = self._extract_price_tier_code(anchor_point["id"])
        if not tier_code:
            raise InputValidationError(
                f"Could not extract Apple price tier from anchor territory {anchor_territory} price {anchor_price}"
            )

        matching_target_point = next(
            (point for point in target_points if self._extract_price_tier_code(point.get("id", "")) == tier_code),
            None,
        )
        if not matching_target_point:
            raise InputValidationError(
                f"Could not infer comparable Apple price tier {tier_code} from {anchor_territory} to {target_territory}"
            )
        target_price = matching_target_point.get("attributes", {}).get("customerPrice")
        if target_price in (None, ""):
            raise InputValidationError(f"No comparable customerPrice found for territory {target_territory}")
        return str(target_price)

    @staticmethod
    def _extract_price_tier_code(price_point_id: str) -> Optional[str]:
        try:
            padded = price_point_id + "=" * (-len(price_point_id) % 4)
            decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
            payload = json.loads(decoded)
        except Exception:
            return None
        tier_code = payload.get("p")
        return str(tier_code) if tier_code is not None else None

    def _list_price_points(self, subscription_id: str, territory: str) -> List[Dict[str, Any]]:
        cache_key = (subscription_id, territory)
        if cache_key not in self.price_points_cache:
            params = {
                "filter[territory]": territory,
                "limit": 200,
                "fields[subscriptionPricePoints]": "customerPrice,proceeds,territory",
            }
            self.price_points_cache[cache_key] = self.client.paginate(
                f"/subscriptions/{subscription_id}/pricePoints",
                params=params,
            )
        return self.price_points_cache[cache_key]

    def _create_subscription_price(self, subscription_id: str, price_point_id: str) -> None:
        payload = {
            "data": {
                "type": "subscriptionPrices",
                "relationships": {
                    "subscription": {"data": {"type": "subscriptions", "id": subscription_id}},
                    "subscriptionPricePoint": {
                        "data": {"type": "subscriptionPricePoints", "id": price_point_id}
                    },
                },
            }
        }
        self.client.request("POST", "/subscriptionPrices", payload=payload)

    def _create_subscription_price_with_retries(
        self,
        subscription_id: str,
        price_point_id: str,
        territory: str,
    ) -> None:
        attempts = max(PRICING_RELATIONSHIP_RETRY_ATTEMPTS, 1)
        for attempt in range(1, attempts + 1):
            try:
                self._create_subscription_price(subscription_id, price_point_id)
                return
            except Exception as exc:
                if not self._is_retryable_pricing_relationship_error(exc) or attempt == attempts:
                    raise
                self.logger.warning(
                    "Pricing state not ready for %s yet. Retrying in %.1fs (%s/%s)",
                    territory,
                    PRICING_RELATIONSHIP_RETRY_DELAY_SECONDS,
                    attempt,
                    attempts,
                )
                time.sleep(PRICING_RELATIONSHIP_RETRY_DELAY_SECONDS)

    def validate_manual_prices(self, subscription_id: str, manual_prices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        validated: List[Dict[str, Any]] = []
        for row in manual_prices:
            territory = normalize_territory(row.get("territory") or row.get("territory_code") or "")
            raw_price = row.get("price")
            if raw_price in (None, ""):
                raise InputValidationError(f"Missing price for territory {territory or '<unknown>'}")
            price = str(parse_price_value(raw_price, territory))

            price_point, resolved_price = self._resolve_price_point(subscription_id, territory, price)
            validated.append(
                {
                    "territory": territory,
                    "requested_price": price,
                    "price": resolved_price,
                    "price_point_id": price_point["id"],
                }
            )
        return validated

    def _resolve_price_point(
        self,
        subscription_id: str,
        territory: str,
        requested_price: Any,
    ) -> Tuple[Dict[str, Any], str]:
        exact = self._find_price_point_by_price(subscription_id, territory, requested_price)
        if exact:
            attrs = exact.get("attributes", {})
            return exact, str(attrs.get("customerPrice", requested_price))

        nearest = self._find_nearest_price_point_by_price(subscription_id, territory, requested_price)
        if not nearest:
            raise InputValidationError(f"Unsupported price {requested_price} for territory {territory}")
        attrs = nearest.get("attributes", {})
        return nearest, str(attrs.get("customerPrice", requested_price))

    def _find_nearest_price_point_by_price(
        self,
        subscription_id: str,
        territory: str,
        requested_price: Any,
    ) -> Optional[Dict[str, Any]]:
        points = self._list_price_points(subscription_id, territory)
        expected = parse_price_value(requested_price, territory)

        nearest_point: Optional[Dict[str, Any]] = None
        nearest_delta: Optional[Decimal] = None
        for point in points:
            attrs = point.get("attributes", {})
            try:
                customer_price = Decimal(str(attrs.get("customerPrice", "-1")))
            except (InvalidOperation, ValueError):
                continue
            delta = abs(customer_price - expected)
            if nearest_delta is None or delta < nearest_delta:
                nearest_delta = delta
                nearest_point = point
        return nearest_point

    def _find_price_point_by_price(
        self,
        subscription_id: str,
        territory: str,
        exact_price: Optional[float],
    ) -> Optional[Dict[str, Any]]:
        points = self._list_price_points(subscription_id, territory)
        if exact_price is None:
            return points[0] if points else None

        expected = parse_price_value(exact_price, territory)

        for point in points:
            attrs = point.get("attributes", {})
            try:
                customer_price = Decimal(str(attrs.get("customerPrice", "-1")))
            except (InvalidOperation, ValueError):
                continue
            if customer_price == expected:
                return point
        return None

    def process_introductory_offers(self, data: Dict[str, Any]) -> None:
        offers = data.get("introductory_offers", [])
        total = len(offers)

        for idx, offer in enumerate(offers, start=1):
            product_id = offer["subscription_product_id"]
            self.logger.info("[%s/%s] Processing introductory offer for %s", idx, total, product_id)
            try:
                if self._subscription_failed(product_id):
                    self.logger.warning(
                        "Skipping introductory offer for %s because subscription creation/update failed earlier",
                        product_id,
                    )
                    continue
                subscription_id = self._get_subscription_id_by_product_id(product_id)
                territories = self._resolve_territories(offer.get("territories", ["ALL"]))
                if offer.get("manual_prices") and territories:
                    offer["manual_prices"] = self.expand_manual_prices(
                        subscription_id=subscription_id,
                        manual_prices=offer["manual_prices"],
                        target_territories=territories,
                        anchor_territory=normalize_territory(offer.get("autofill_anchor_territory", "AUT")),
                    )
                for pos, territory in enumerate(territories, start=1):
                    self.logger.info(
                        "  territory %s/%s -> %s",
                        pos,
                        len(territories),
                        territory,
                    )
                    try:
                        if self._intro_offer_exists(subscription_id, territory, offer):
                            self.logger.info("  Introductory offer already exists for %s in %s", product_id, territory)
                            continue
                        self._create_introductory_offer(subscription_id, offer, territory)
                        self.stats.introductory_offers_created += 1
                    except Exception as territory_exc:
                        self._record_failure("introductory_offer_territory", f"{product_id}:{territory}", territory_exc)
                        if self.rollback_on_failure:
                            self.rollback()
                            raise
                    finally:
                        self._pace_territory_step("introductory_offer", territory)
            except Exception as exc:
                self._record_failure("introductory_offer", product_id, exc)
                if self.rollback_on_failure:
                    self.rollback()
                    raise

    def _intro_offer_exists(self, subscription_id: str, territory: str, offer: Dict[str, Any]) -> bool:
        if self.client.dry_run and subscription_id.startswith("dryrun-"):
            return False
        if subscription_id not in self.intro_offers_cache:
            self.intro_offers_cache[subscription_id] = self.client.paginate(
                f"/subscriptions/{subscription_id}/introductoryOffers",
                params={"limit": 200},
            )
        existing = self.intro_offers_cache[subscription_id]
        for item in existing:
            attrs = item.get("attributes", {})
            if attrs.get("territory") == territory and attrs.get("offerMode") == offer.get("offer_type"):
                return True
        return False

    def _create_introductory_offer(self, subscription_id: str, offer: Dict[str, Any], territory: str) -> None:
        offer_duration = build_offer_duration(
            offer.get("duration_unit", "WEEK"),
            int(offer.get("duration_periods", 1)),
        )
        if self.client.dry_run and subscription_id.startswith("dryrun-"):
            self.logger.info(
                "[DRY-RUN] Skipping live introductory-offer price validation for temporary subscription %s in %s",
                subscription_id,
                territory,
            )
            price_point = {"id": f"dryrun-pricepoint-{territory}"}
        else:
            territory_price = self._get_offer_price_for_territory(offer, territory)
            price_point, resolved_price = self._resolve_price_point(subscription_id, territory, territory_price)
            if str(territory_price) != resolved_price:
                self.logger.warning(
                    "Adjusted introductory price for %s from %s to nearest Apple value %s",
                    territory,
                    territory_price,
                    resolved_price,
                )
                self.stats.price_adjustments.append(
                    {
                        "kind": "introductory_price",
                        "territory": territory,
                        "requested_price": str(territory_price),
                        "resolved_price": resolved_price,
                    }
                )
        if not price_point:
            raise InputValidationError(
                f"No price point found for territory {territory} while creating introductory offer"
            )

        payload = {
            "data": {
                "type": "subscriptionIntroductoryOffers",
                "attributes": {
                    "offerMode": offer["offer_type"],
                    "numberOfPeriods": int(offer.get("duration_periods", 1)),
                    "duration": offer_duration,
                    "startDate": offer.get("start_date"),
                    "endDate": offer.get("end_date"),
                },
                "relationships": {
                    "subscription": {"data": {"type": "subscriptions", "id": subscription_id}},
                    "subscriptionPricePoint": {
                        "data": {"type": "subscriptionPricePoints", "id": price_point["id"]}
                    },
                },
            }
        }
        res = self.client.request("POST", "/subscriptionIntroductoryOffers", payload=payload)
        self.intro_offers_cache.pop(subscription_id, None)
        self.created_resources.append(("/subscriptionIntroductoryOffers", res["data"]["id"]))

    @staticmethod
    def _get_offer_price_for_territory(offer: Dict[str, Any], territory: str) -> Optional[str]:
        for row in offer.get("manual_prices", []):
            code = normalize_territory(row.get("territory") or row.get("territory_code") or "")
            if code == territory:
                return row.get("price")
        return None

    def process_promotional_offers(self, data: Dict[str, Any]) -> None:
        offers = data.get("promotional_offers", [])
        total = len(offers)

        for idx, offer in enumerate(offers, start=1):
            product_id = offer["subscription_product_id"]
            offer_identifier = offer["offer_identifier"]
            self.logger.info("[%s/%s] Processing promotional offer %s", idx, total, offer_identifier)
            try:
                subscription_id = self._get_subscription_id_by_product_id(product_id)
                existing = self.client.paginate(f"/subscriptions/{subscription_id}/promotionalOffers", params={"limit": 200})
                if len(existing) >= 10 and not self._promo_offer_exists(existing, offer_identifier):
                    raise InputValidationError(
                        f"Subscription {product_id} already has 10 active promotional offers"
                    )

                if self._promo_offer_exists(existing, offer_identifier):
                    self.logger.info("Promotional offer already exists: %s", offer_identifier)
                    continue

                payload = {
                    "data": {
                        "type": "subscriptionPromotionalOffers",
                        "attributes": {
                            "referenceName": offer["reference_name"],
                            "offerCode": offer_identifier,
                            "offerMode": offer["offer_type"],
                            "numberOfPeriods": int(offer.get("duration_periods", 1)),
                            "subscriptionPeriod": offer.get("duration_unit", "MONTH"),
                        },
                        "relationships": {
                            "subscription": {"data": {"type": "subscriptions", "id": subscription_id}},
                        },
                    }
                }
                res = self.client.request("POST", "/subscriptionPromotionalOffers", payload=payload)
                self.created_resources.append(("/subscriptionPromotionalOffers", res["data"]["id"]))
                self.stats.promotional_offers_created += 1
                self.stats.created_offer_identifiers.append(offer_identifier)
            except Exception as exc:
                self._record_failure("promotional_offer", offer_identifier, exc)
                if self.rollback_on_failure:
                    self.rollback()
                    raise

    @staticmethod
    def _promo_offer_exists(existing: List[Dict[str, Any]], offer_identifier: str) -> bool:
        for item in existing:
            attrs = item.get("attributes", {})
            if attrs.get("offerCode") == offer_identifier:
                return True
        return False

    def process_offer_codes(self, data: Dict[str, Any]) -> None:
        offers = data.get("offer_codes", [])
        total = len(offers)

        for idx, offer in enumerate(offers, start=1):
            product_id = offer["subscription_product_id"]
            identifier = offer.get("offer_identifier") or slugify(offer["reference_name"])
            self.logger.info("[%s/%s] Processing offer code bundle %s", idx, total, identifier)

            try:
                subscription_id = self._get_subscription_id_by_product_id(product_id)
                sub_offer_id = self._ensure_subscription_offer(subscription_id, offer, identifier)

                code_type = offer.get("code_type", "ONE_TIME_USE")
                if code_type == "CUSTOM":
                    self._create_custom_codes(sub_offer_id, offer["custom_codes"])
                    self.stats.offer_codes_generated += len(offer["custom_codes"])
                else:
                    amount = int(offer.get("max_redemptions", 1000))
                    self._create_one_time_codes(sub_offer_id, amount)
                    self.stats.offer_codes_generated += amount

                self.stats.created_offer_identifiers.append(identifier)
            except Exception as exc:
                self._record_failure("offer_code", identifier, exc)
                if self.rollback_on_failure:
                    self.rollback()
                    raise

    def _ensure_subscription_offer(self, subscription_id: str, offer: Dict[str, Any], identifier: str) -> str:
        existing = self.client.paginate(f"/subscriptions/{subscription_id}/offers", params={"limit": 200})
        for item in existing:
            attrs = item.get("attributes", {})
            if attrs.get("offerCode") == identifier:
                return item["id"]

        payload = {
            "data": {
                "type": "subscriptionOffers",
                "attributes": {
                    "referenceName": offer["reference_name"],
                    "offerCode": identifier,
                    "offerMode": offer["offer_type"],
                    "numberOfPeriods": int(offer.get("duration_periods", 1)),
                    "subscriptionPeriod": offer.get("duration_unit", "MONTH"),
                    "customerEligibilities": {
                        "newSubscribers": bool(offer.get("stack_with_intro_offer", False)),
                        "existingSubscribers": True,
                    },
                },
                "relationships": {
                    "subscription": {"data": {"type": "subscriptions", "id": subscription_id}},
                },
            }
        }
        res = self.client.request("POST", "/subscriptionOffers", payload=payload)
        offer_id = res["data"]["id"]
        self.created_resources.append(("/subscriptionOffers", offer_id))
        return offer_id

    def _create_one_time_codes(self, offer_id: str, amount: int) -> None:
        payload = {
            "data": {
                "type": "subscriptionOfferCodes",
                "attributes": {
                    "numberOfCodes": amount,
                },
                "relationships": {
                    "offer": {"data": {"type": "subscriptionOffers", "id": offer_id}}
                },
            }
        }
        self.client.request("POST", "/subscriptionOfferCodes", payload=payload)

    def _create_custom_codes(self, offer_id: str, codes: List[str]) -> None:
        for code in codes:
            payload = {
                "data": {
                    "type": "subscriptionOfferCodeCustomCodes",
                    "attributes": {
                        "customCode": code,
                    },
                    "relationships": {
                        "offer": {"data": {"type": "subscriptionOffers", "id": offer_id}}
                    },
                }
            }
            self.client.request("POST", "/subscriptionOfferCodeCustomCodes", payload=payload)

    def process_win_back_offers(self, data: Dict[str, Any]) -> None:
        offers = data.get("win_back_offers", [])
        total = len(offers)

        for idx, offer in enumerate(offers, start=1):
            product_id = offer["subscription_product_id"]
            offer_identifier = offer["offer_identifier"]
            self.logger.info("[%s/%s] Processing win-back offer %s", idx, total, offer_identifier)
            try:
                subscription_id = self._get_subscription_id_by_product_id(product_id)
                existing = self.client.paginate(f"/subscriptions/{subscription_id}/winBackOffers", params={"limit": 200})
                if any(o.get("attributes", {}).get("offerCode") == offer_identifier for o in existing):
                    self.logger.info("Win-back offer already exists: %s", offer_identifier)
                    continue

                payload = {
                    "data": {
                        "type": "winBackOffers",
                        "attributes": {
                            "referenceName": offer["reference_name"],
                            "offerCode": offer_identifier,
                            "offerMode": offer["offer_type"],
                            "numberOfPeriods": int(offer.get("duration_periods", 1)),
                            "subscriptionPeriod": offer.get("duration_unit", "MONTH"),
                            "priority": offer.get("priority", "NORMAL"),
                            "eligibilityRules": offer.get("eligibility", {}),
                            "placement": offer.get("placement", {}),
                        },
                        "relationships": {
                            "subscription": {"data": {"type": "subscriptions", "id": subscription_id}},
                        },
                    }
                }
                res = self.client.request("POST", "/winBackOffers", payload=payload)
                self.created_resources.append(("/winBackOffers", res["data"]["id"]))
                self.stats.win_back_offers_created += 1
                self.stats.created_offer_identifiers.append(offer_identifier)
            except Exception as exc:
                self._record_failure("win_back_offer", offer_identifier, exc)
                if self.rollback_on_failure:
                    self.rollback()
                    raise

    def submit_subscription_for_review(self, subscription_id: str) -> None:
        payload = {
            "data": {
                "type": "subscriptionSubmissions",
                "relationships": {
                    "subscription": {"data": {"type": "subscriptions", "id": subscription_id}}
                },
            }
        }
        self.client.request("POST", "/subscriptionSubmissions", payload=payload)

    def _get_subscription_id_by_product_id(self, product_id: str) -> str:
        if product_id in self.subscription_ids_by_product_id:
            return self.subscription_ids_by_product_id[product_id]
        app_id = self.config.get("app_id")
        if not app_id:
            raise InputValidationError("App ID is required in config to resolve subscriptions by product ID")
        subscription = self.get_subscription_by_product_id(app_id, product_id)
        if not subscription:
            raise InputValidationError(f"Subscription with product_id={product_id} does not exist")
        return subscription["id"]

    def _subscription_failed(self, product_id: str) -> bool:
        return any(
            failure.get("type") == "subscription" and failure.get("reference") == product_id
            for failure in self.stats.failures
        )

    def _resolve_territories(self, territories: List[str]) -> List[str]:
        if self.territory_override:
            territories = self.territory_override

        if territories == ["ALL"] or "ALL" in territories:
            all_territories = self.client.paginate("/territories", params={"limit": 200})
            return sorted({item.get("attributes", {}).get("code") for item in all_territories if item.get("attributes")})

        return [normalize_territory(t) for t in territories]

    def rollback(self) -> None:
        self.logger.warning("Rollback started. Deleting %s created resources...", len(self.created_resources))
        for endpoint, resource_id in reversed(self.created_resources):
            try:
                self.client.request("DELETE", f"{endpoint}/{resource_id}", allow_dry_run_skip=False)
                self.logger.warning("Rolled back %s/%s", endpoint, resource_id)
            except Exception as exc:
                self.logger.error("Rollback failed for %s/%s: %s", endpoint, resource_id, exc)

    def _record_failure(self, item_type: str, item_ref: str, exc: Exception) -> None:
        message = str(exc)
        self.logger.error("Failed %s %s: %s", item_type, item_ref, message)
        self.stats.failures.append(
            {
                "type": item_type,
                "reference": item_ref,
                "error": message,
                "suggestion": suggest_fix(message),
            }
        )


def suggest_fix(message: str) -> str:
    text = message.lower()
    if "duplicate" in text or "already exists" in text:
        return "Use a unique product ID / offer identifier or enable idempotent reuse."
    if "rate" in text or "429" in text:
        return "Reduce batch size and retry with backoff; run per-offer-type if needed."
    if "auth" in text or "jwt" in text or "401" in text:
        return "Verify issuer ID, key ID, and .p8 key; ensure key has App Manager/Admin access."
    if "price point" in text:
        return "Fetch valid price points for each territory and map to Apple tier IDs."
    if "territory" in text:
        return "Validate territory codes and check storefront availability for this product."
    return "Inspect the API error detail and adjust input payload fields to match App Store Connect requirements."


def normalize_territory(code: str) -> str:
    code = (code or "").strip().upper()
    return TERRITORY_CODE_MAP.get(code, code)


def build_offer_duration(unit: str, periods: int) -> str:
    normalized_unit = (unit or "").strip().upper()
    mapping = {
        ("DAY", 3): "THREE_DAYS",
        ("WEEK", 1): "ONE_WEEK",
        ("WEEK", 2): "TWO_WEEKS",
        ("MONTH", 1): "ONE_MONTH",
        ("MONTH", 2): "TWO_MONTHS",
        ("MONTH", 3): "THREE_MONTHS",
        ("MONTH", 6): "SIX_MONTHS",
        ("YEAR", 1): "ONE_YEAR",
    }
    duration = mapping.get((normalized_unit, int(periods)))
    if not duration:
        raise InputValidationError(
            f"Unsupported introductory-offer duration combination: unit={unit}, periods={periods}"
        )
    return duration


def parse_price_value(raw_price: Any, territory: str) -> Decimal:
    text = str(raw_price).strip()
    if not text:
        raise InputValidationError(f"Invalid price '{raw_price}' for territory {territory}")

    # Accept common human-entered formats like 2,349.06 or 2.349,06.
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")

    try:
        return Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise InputValidationError(f"Invalid price '{raw_price}' for territory {territory}") from exc


def slugify(value: str) -> str:
    normalized = "".join(c if c.isalnum() else "_" for c in value.upper()).strip("_")
    normalized = "_".join(part for part in normalized.split("_") if part)
    return normalized[:40]


def setup_logger(verbose: bool, log_dir: Path) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    logger = logging.getLogger("appstore_sku_automation")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers = []

    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    stream_handler.setFormatter(fmt)

    file_handler = logging.FileHandler(log_file)
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(fmt)

    logger.addHandler(stream_handler)
    logger.addHandler(file_handler)
    return logger


def load_config(config_path: Path) -> Dict[str, Any]:
    load_dotenv(override=False)
    config: Dict[str, Any] = {}

    if config_path.exists():
        config = json.loads(config_path.read_text(encoding="utf-8"))

    asc = config.setdefault("app_store_connect", {})
    asc["key_id"] = os.getenv("ASC_KEY_ID", asc.get("key_id"))
    asc["issuer_id"] = os.getenv("ASC_ISSUER_ID", asc.get("issuer_id"))
    asc["private_key_path"] = os.getenv("ASC_PRIVATE_KEY_PATH", asc.get("private_key_path"))

    iap = config.setdefault("in_app_purchase", {})
    iap["key_id"] = os.getenv("IAP_KEY_ID", iap.get("key_id"))
    iap["issuer_id"] = os.getenv("IAP_ISSUER_ID", iap.get("issuer_id"))
    iap["private_key_path"] = os.getenv("IAP_PRIVATE_KEY_PATH", iap.get("private_key_path"))

    return config


def load_input(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Input file not found: {path}")

    if path.suffix.lower() == ".json":
        return json.loads(path.read_text(encoding="utf-8"))

    if path.suffix.lower() == ".csv":
        subscriptions: List[Dict[str, Any]] = []
        with path.open("r", newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                subscriptions.append(
                    {
                        "product_id": row.get("product_id"),
                        "name": row.get("name"),
                        "description": row.get("description", ""),
                        "duration": row.get("duration"),
                        "base_price_usd": float(row["base_price_usd"]) if row.get("base_price_usd") else None,
                        "localizations": {
                            "en-US": {
                                "name": row.get("name", ""),
                                "description": row.get("description", ""),
                            }
                        },
                    }
                )

        return {
            "app_id": "",
            "subscription_group": {"name": "default_group", "display_name": "Default Group"},
            "subscriptions": subscriptions,
            "introductory_offers": [],
            "promotional_offers": [],
            "offer_codes": [],
            "win_back_offers": [],
        }

    raise ValueError("Unsupported input format. Use JSON or CSV.")


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_config(config: Dict[str, Any]) -> None:
    asc = config.get("app_store_connect", {})
    required = ["key_id", "issuer_id", "private_key_path"]
    missing = [k for k in required if not asc.get(k)]
    if missing:
        raise InputValidationError(f"Missing App Store Connect config fields: {missing}")

    key_path = Path(asc["private_key_path"]).expanduser()
    if not key_path.exists():
        raise InputValidationError(f"App Store Connect private key file not found: {key_path}")


def load_private_key(path_str: str) -> str:
    path = Path(path_str).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Private key not found: {path}")
    return path.read_text(encoding="utf-8")


def build_client(config: Dict[str, Any], dry_run: bool, logger: logging.Logger) -> AppStoreConnectClient:
    validate_config(config)
    asc_key = load_private_key(config["app_store_connect"]["private_key_path"])
    token_provider = JWTTokenProvider(
        config["app_store_connect"]["key_id"],
        config["app_store_connect"]["issuer_id"],
        asc_key,
    )
    return AppStoreConnectClient(token_provider, dry_run=dry_run, logger=logger)


def parse_only_modes(raw: Optional[str]) -> Optional[set[str]]:
    if not raw:
        return None
    modes = {m.strip().replace("-", "_") for m in raw.split(",") if m.strip()}
    invalid = sorted(modes - SUPPORTED_ONLY_MODES)
    if invalid:
        raise InputValidationError(
            f"Invalid --only values {invalid}. Allowed: {sorted(SUPPORTED_ONLY_MODES)}"
        )
    return modes


def export_report(report_path: Path, stats: RunStats, input_path: Path, dry_run: bool) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "input_file": str(input_path),
        "summary": {
            "subscriptions_created": stats.subscriptions_created,
            "introductory_offers_created": stats.introductory_offers_created,
            "promotional_offers_created": stats.promotional_offers_created,
            "offer_codes_generated": stats.offer_codes_generated,
            "win_back_offers_created": stats.win_back_offers_created,
            "failure_count": len(stats.failures),
        },
        "created_product_ids": stats.created_product_ids,
        "created_offer_identifiers": stats.created_offer_identifiers,
        "price_adjustments": stats.price_adjustments,
        "failures": stats.failures,
    }
    report_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def run_audit(client: AppStoreConnectClient, output: Path, logger: logging.Logger) -> None:
    logger.info("Starting audit")
    groups = client.paginate("/subscriptionGroups", params={"limit": 200})
    subscriptions = client.paginate("/subscriptions", params={"limit": 200})
    territories = client.paginate("/territories", params={"limit": 200})

    audit = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "subscription_groups": groups,
        "subscriptions": subscriptions,
        "territory_count": len(territories),
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(audit, indent=2), encoding="utf-8")
    logger.info("Audit report written to %s", output)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Automate App Store Connect subscription SKU and offer workflows.")
    parser.add_argument("--config", default="config.json", help="Path to config file (default: config.json)")
    parser.add_argument("--input", help="Input JSON/CSV file")
    parser.add_argument("--dry-run", action="store_true", help="Validate and simulate operations")
    parser.add_argument("--execute", action="store_true", help="Execute write operations")
    parser.add_argument(
        "--only",
        help="Comma-separated workflow sections: subscriptions,introductory,promotional,offer_codes,win_back",
    )
    parser.add_argument(
        "--territories",
        help="Comma-separated territory codes override for offers (e.g. US,GB,DE)",
    )
    parser.add_argument("--rollback-on-failure", action="store_true", help="Delete created resources when errors happen")
    parser.add_argument("--audit", action="store_true", help="Export existing subscriptions/offers metadata")
    parser.add_argument("--output", default="reports/audit_report.json", help="Output path for audit/report files")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")

    parser.add_argument("--generate-promotional-signature", action="store_true", help="Generate StoreKit promo signature")
    parser.add_argument("--bundle-id", help="Bundle ID for signature generation")
    parser.add_argument("--product-id", help="Product ID for signature generation")
    parser.add_argument("--offer-id", help="Offer ID for signature generation")
    parser.add_argument("--application-username", help="Application username for signature generation")

    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()

    if args.execute and args.dry_run:
        print("Use either --dry-run or --execute, not both.", file=sys.stderr)
        return 1
    if not args.execute and not args.dry_run:
        args.dry_run = True

    logger = setup_logger(args.verbose, Path("logs"))

    try:
        config = load_config(Path(args.config))
        client = build_client(config, dry_run=args.dry_run, logger=logger)

        if args.generate_promotional_signature:
            for flag in ["bundle_id", "product_id", "offer_id", "application_username"]:
                if not getattr(args, flag):
                    raise InputValidationError(f"--{flag.replace('_', '-')} is required for signature generation")

            iap = config.get("in_app_purchase", {})
            missing_iap = [k for k in ["issuer_id", "key_id", "private_key_path"] if not iap.get(k)]
            if missing_iap:
                raise InputValidationError(
                    f"Missing in_app_purchase config fields for signature generation: {missing_iap}"
                )
            iap_key = load_private_key(iap["private_key_path"])
            signer = InAppPurchaseSignatureService(iap["issuer_id"], iap["key_id"], iap_key)
            signature = signer.generate_signature(
                bundle_id=args.bundle_id,
                product_id=args.product_id,
                offer_id=args.offer_id,
                application_username=args.application_username,
            )
            print(json.dumps(signature, indent=2))
            return 0

        if args.audit:
            run_audit(client, Path(args.output), logger)
            return 0

        if not args.input:
            raise InputValidationError("--input is required unless --audit or --generate-promotional-signature is used")

        input_path = Path(args.input)
        input_data = load_input(input_path)

        selected_steps = parse_only_modes(args.only)
        if selected_steps and "subscriptions" in selected_steps:
            selected_steps.add("subscription_groups")

        territory_override = None
        if args.territories:
            territory_override = [normalize_territory(t) for t in args.territories.split(",") if t.strip()]

        automation = SKUAutomation(
            client=client,
            config=config,
            logger=logger,
            selected_steps=selected_steps,
            territory_override=territory_override,
            rollback_on_failure=args.rollback_on_failure,
        )

        stats = automation.run(input_data)
        output_path = Path(args.output)
        if output_path.suffix.lower() != ".json":
            output_path = output_path / f"summary_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        export_report(output_path, stats, input_path, args.dry_run)

        logger.info("Execution finished.")
        logger.info(
            "Created: subscriptions=%s intro=%s promo=%s offer_codes=%s win_back=%s failures=%s",
            stats.subscriptions_created,
            stats.introductory_offers_created,
            stats.promotional_offers_created,
            stats.offer_codes_generated,
            stats.win_back_offers_created,
            len(stats.failures),
        )
        logger.info("Report: %s", output_path)
        return 0 if not stats.failures else 2

    except Exception as exc:
        logger.exception("Execution failed: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
