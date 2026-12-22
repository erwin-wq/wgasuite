"""LIC-001.1 read-only Google Workspace license inventory.

Uses the Enterprise License Manager API (licensing v1). Google offers no read-only licensing
scope: ``apps.licensing`` also authorizes assignment writes. This service therefore isolates the
scope in its own allowed-scope set and only ever issues ``licenseAssignments.listForProduct`` and
``licenseAssignments.get`` (the latter sent as License Manager batch requests) with retries
disabled. It stores nothing and never returns or audits the user identities contained in
tenant-wide listings; the tenant summary is aggregate counts only.
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from googleapiclient.errors import HttpError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.google_workspace_client import GoogleWorkspaceClientFactory
from app.connectors.google_workspace_credentials import LICENSING_SCOPE
from app.connectors.google_workspace_errors import (
    GoogleWorkspaceError,
    GoogleWorkspaceErrorCode,
    map_google_api_error,
)
from app.models import ConnectorConfig, User
from app.services.google_workspace_user_lookup import GoogleWorkspaceUserLookup

logger = logging.getLogger(__name__)

# Bounded read budgets. A tenant-wide summary pages listForProduct with the API maximum page
# size; exceeding a budget yields an explicit "incomplete" state rather than an error or a guess.
LIST_PAGE_SIZE = 1000
MAX_PAGES_PER_PRODUCT = 25
MAX_SUMMARY_REQUESTS = 120
MAX_SUMMARY_SECONDS = 60.0
MAX_USER_LOOKUP_REQUESTS = 100
MAX_USER_LOOKUP_SECONDS = 45.0
REQUEST_TIMEOUT_SECONDS = 10.0
# Per-user lookups send licenseAssignments.get calls as License Manager batch requests
# (https://licensing.googleapis.com/batch; Google allows up to 1000 calls per batch, each call
# still counts as one request against quota). 50 keeps a batch small enough to finish well within
# the per-HTTP timeout even if Google executes its items one after another.
USER_LOOKUP_BATCH_SIZE = 50
USER_LOOKUP_BATCH_TIMEOUT_SECONDS = 20.0
LIST_FIELDS = "items(productId,skuId,skuName),nextPageToken"
GET_FIELDS = "productId,skuId,skuName,userId"
MAX_PAGE_TOKEN_LENGTH = 4096
MAX_SKU_NAME_LENGTH = 200
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")

Availability = Literal["available", "not_available", "incomplete", "not_checked"]
UnavailableReason = Literal["not_found", "forbidden"]


@dataclass(frozen=True)
class LicenseSku:
    sku_id: str
    name: str


@dataclass(frozen=True)
class LicenseProduct:
    product_id: str
    name: str
    skus: tuple[LicenseSku, ...]


def _product(product_id: str, name: str, *skus: tuple[str, str]) -> LicenseProduct:
    return LicenseProduct(
        product_id=product_id,
        name=name,
        skus=tuple(LicenseSku(sku_id=sku_id, name=sku_name) for sku_id, sku_name in skus),
    )


# Source: Google "Product and SKU IDs" for the Enterprise License Manager API,
# https://developers.google.com/workspace/admin/licensing/v1/how-tos/products, retrieved
# 2026-12-19. Device/domain-wide SKUs that License Manager does not assign per user
# (Chromebook software) are deliberately excluded. Nonprofit editions reuse the general SKU IDs
# and are listed once. See docs/LIC-001_LICENSING.md.
LICENSE_CATALOGUE: tuple[LicenseProduct, ...] = (
    _product(
        "Google-Apps",
        "Google Workspace",
        ("1010020027", "Google Workspace Business Starter"),
        ("1010020028", "Google Workspace Business Standard"),
        ("1010020025", "Google Workspace Business Plus"),
        ("1010060003", "Google Workspace Enterprise Essentials"),
        ("1010020029", "Google Workspace Enterprise Starter"),
        ("1010020026", "Google Workspace Enterprise Standard"),
        ("1010020020", "Google Workspace Enterprise Plus"),
        ("1010060001", "Google Workspace Essentials"),
        ("1010060005", "Google Workspace Enterprise Essentials Plus"),
        ("1010020030", "Google Workspace Frontline Starter"),
        ("1010020031", "Google Workspace Frontline Standard"),
        ("1010020034", "Google Workspace Frontline Plus"),
        ("1010020035", "Google Workspace Business Continuity"),
        ("1010020036", "Google Workspace Business Continuity Plus"),
        ("Google-Apps-Unlimited", "G Suite Business"),
        ("Google-Apps-For-Business", "G Suite Basic"),
        ("Google-Apps-Lite", "G Suite Lite"),
        ("Google-Apps-For-Postini", "Google Apps Message Security"),
        ("Google-Apps-For-Education", "Google Workspace for Education - Fundamentals"),
        ("1010070001", "Google Workspace for Education Fundamentals"),
        ("1010070004", "Google Workspace for Education Gmail Only"),
        ("Google-Apps-For-Nonprofits", "Google Workspace for Nonprofits"),
    ),
    _product(
        "101034",
        "Google Workspace Archived User",
        ("1010340004", "Google Workspace Enterprise Standard - Archived User"),
        ("1010340001", "Google Workspace Enterprise Plus - Archived User"),
        ("1010340005", "Google Workspace Business Starter - Archived User"),
        ("1010340006", "Google Workspace Business Standard - Archived User"),
        ("1010340003", "Google Workspace Business Plus - Archived User"),
        ("1010340002", "G Suite Business - Archived User"),
        ("1010340007", "Google Workspace for Education Fundamentals - Archived User"),
    ),
    _product(
        "101031",
        "Google Workspace for Education",
        ("1010310005", "Google Workspace for Education Standard"),
        ("1010310006", "Google Workspace for Education Standard (Staff)"),
        ("1010310007", "Google Workspace for Education Standard (Extra Student)"),
        ("1010310008", "Google Workspace for Education Plus"),
        ("1010310009", "Google Workspace for Education Plus (Staff)"),
        ("1010310010", "Google Workspace for Education Plus (Extra Student)"),
        ("1010310002", "Google Workspace for Education Plus - Legacy"),
        ("1010310003", "Google Workspace for Education Plus - Legacy (Student)"),
    ),
    _product(
        "101037",
        "Google Workspace for Education: Teaching and Learning",
        ("1010370001", "Google Workspace for Education: Teaching and Learning Upgrade"),
    ),
    _product(
        "101047",
        "Gemini",
        ("1010470002", "Gemini Labs"),
        ("1010470006", "Gemini Security"),
        ("1010470007", "Gemini Meet"),
        ("1010470009", "AI Expanded Access"),
        ("1010470004", "Google AI Pro for Education"),
        ("1010470005", "Gemini Education Premium"),
    ),
    _product("101068", "Gemini Business", ("1010680001", "Gemini Enterprise Business Edition")),
    _product(
        "Google-Vault",
        "Google Vault",
        ("Google-Vault", "Google Vault"),
        ("Google-Vault-Former-Employee", "Google Vault - Former Employee"),
    ),
    _product(
        "101033",
        "Google Voice",
        ("1010330003", "Google Voice Starter"),
        ("1010330004", "Google Voice Standard"),
        ("1010330002", "Google Voice Premier"),
        ("1010330005", "Google Voice SIP Link Standard"),
        ("1010330006", "Google Voice SIP Link Premier"),
    ),
    _product(
        "101043",
        "Google Workspace Additional Storage",
        ("1010430002", "Google Workspace Additional Storage 100 GB"),
        ("1010430003", "Google Workspace Additional Storage 1TB"),
        ("1010430001", "Google Workspace Additional Storage 10TB"),
    ),
    _product("101001", "Cloud Identity", ("1010010001", "Cloud Identity")),
    _product("101005", "Cloud Identity Premium", ("1010050001", "Cloud Identity Premium")),
    _product(
        "101038",
        "AppSheet",
        ("1010380001", "AppSheet Core"),
        ("1010380002", "AppSheet Enterprise Standard"),
        ("1010380003", "AppSheet Enterprise Plus"),
    ),
    _product("101054", "AppSheet User Pass", ("1010540001", "AppSheet User Pass")),
    _product("101036", "Google Meet Global Dialing", ("1010360001", "Google Meet Global Dialing")),
    _product(
        "101039",
        "Assured Controls",
        ("1010390001", "Assured Controls"),
        ("1010390002", "Assured Controls Plus"),
    ),
    _product("101040", "Chrome Enterprise Premium", ("1010400001", "Chrome Enterprise Premium")),
    _product("101035", "Cloud Search", ("1010350001", "Cloud Search Platform")),
    _product(
        "101052", "Google Chat Interoperability", ("1010520001", "Google Chat Interoperability")
    ),
    _product("101050", "Colaboratory", ("1010500001", "Colab Pro"), ("1010500002", "Colab Pro+")),
    _product("101049", "Endpoint Education Upgrade", ("1010490001", "Endpoint Education Upgrade")),
)
CATALOGUE_BY_PRODUCT_ID = {product.product_id: product for product in LICENSE_CATALOGUE}


@dataclass(frozen=True)
class LicenseSkuSummary:
    sku_id: str
    sku_name: str
    catalogued: bool
    assigned_count: int


@dataclass(frozen=True)
class LicenseProductSummary:
    product_id: str
    product_name: str
    availability: Availability
    unavailable_reason: UnavailableReason | None
    # For "incomplete" products this is a lower bound; None when nothing could be counted.
    assigned_count: int | None
    skus: tuple[LicenseSkuSummary, ...]


@dataclass(frozen=True)
class LicenseInventory:
    products: tuple[LicenseProductSummary, ...]
    incomplete: bool
    google_request_count: int


@dataclass(frozen=True)
class UserLicenseAssignment:
    product_id: str
    product_name: str
    sku_id: str
    sku_name: str


@dataclass(frozen=True)
class LicenseUser:
    id: str
    primary_email: str
    full_name: str | None


@dataclass(frozen=True)
class UserLicenseInventory:
    user: LicenseUser
    assignments: tuple[UserLicenseAssignment, ...]
    unavailable_product_ids: tuple[str, ...]
    incomplete: bool
    unchecked_sku_count: int
    checked_product_count: int
    google_request_count: int


GetState = Literal["assigned", "not_assigned", "unavailable", "unchecked"]


@dataclass(frozen=True)
class _GetOutcome:
    state: GetState
    response: Any = None


_NOT_ASSIGNED = _GetOutcome("not_assigned")
_UNCHECKED = _GetOutcome("unchecked")
TRANSIENT_ITEM_ERRORS = frozenset(
    {
        GoogleWorkspaceErrorCode.GOOGLE_RATE_LIMITED,
        GoogleWorkspaceErrorCode.GOOGLE_SERVICE_UNAVAILABLE,
        GoogleWorkspaceErrorCode.GOOGLE_TIMEOUT,
    }
)


@dataclass
class _LookupBudget:
    deadline: float
    remaining_requests: int
    request_count: int = 0


# Public names for the shared batch helper (LIC-001.2 reuses it for its write preflight).
LicenseGetOutcome = _GetOutcome
LicenseLookupBudget = _LookupBudget
UNCHECKED_OUTCOME = _UNCHECKED


class _ProductUnavailable(Exception):
    def __init__(self, reason: UnavailableReason) -> None:
        super().__init__(reason)
        self.reason = reason


def run_license_get_batches(
    client: Any,
    products: Sequence[LicenseProduct],
    keys: Sequence[tuple[int, int]],
    primary_email: str,
    budget: LicenseLookupBudget,
    outcomes: dict[tuple[int, int], LicenseGetOutcome],
    *,
    monotonic: Callable[[], float],
) -> None:
    """Send ``licenseAssignments.get`` for ``keys`` in bounded batches; record outcomes.

    ``keys`` are ``(product index, SKU index)`` pairs into ``products``. Keys that do not fit the
    request or time budget are left out of ``outcomes`` and must be treated as unchecked. A
    batch-level failure (HTTP status of the batch itself, transport, malformed multipart) fails
    the whole lookup, like a failed single request. Shared by the LIC-001.1 read family and the
    LIC-001.2 write preflight so both classify Google's answers identically.
    """

    position = 0
    while position < len(keys):
        if budget.remaining_requests <= 0 or monotonic() >= budget.deadline:
            return
        size = min(USER_LOOKUP_BATCH_SIZE, budget.remaining_requests, len(keys) - position)
        chunk = keys[position : position + size]
        position += size
        raw: dict[str, tuple[Any, Exception | None]] = {}

        def record(
            request_id: str,
            response: Any,
            exception: Exception | None,
            store: dict[str, tuple[Any, Exception | None]] = raw,
        ) -> None:
            store[request_id] = (response, exception)

        batch = client.new_batch_http_request(callback=record)
        for number, (product_index, sku_index) in enumerate(chunk):
            product = products[product_index]
            batch.add(
                client.licenseAssignments().get(
                    productId=product.product_id,
                    skuId=product.skus[sku_index].sku_id,
                    userId=primary_email,
                    fields=GET_FIELDS,
                ),
                request_id=str(number),
            )
        budget.remaining_requests -= size
        budget.request_count += size
        # BatchHttpRequest.execute has no backoff retries; googleapiclient only re-sends
        # items that came back 401 once after a credential refresh.
        batch.execute()
        for number, key in enumerate(chunk):
            if str(number) not in raw:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)
            response, exception = raw[str(number)]
            outcomes[key] = classify_license_get(response, exception, first_sku=key[1] == 0)


def classify_license_get(
    response: Any, exception: Exception | None, *, first_sku: bool
) -> LicenseGetOutcome:
    """Classify one batched get the same way a single request is classified.

    404 means the user lacks the SKU. 400/403 (without a scope/quota reason) on a product's
    first SKU means the tenant lacks the product. On a later SKU of an available product a 400
    means that SKU is not assignable here (not assigned); a 403 leaves the SKU unchecked so a
    permission problem is never reported as "not assigned". Per-item rate limits, 5xx and
    timeouts leave that SKU unchecked (incomplete) instead of failing the whole lookup; scope,
    API-enablement and other errors fail closed.
    """

    if exception is None:
        return LicenseGetOutcome("assigned", response)
    if not isinstance(exception, HttpError):
        raise licensing_error(map_google_api_error(exception))
    status_code = getattr(exception.resp, "status", None)
    if status_code == 404:
        return _NOT_ASSIGNED
    mapped = map_google_api_error(exception)
    if status_code == 400:
        return LicenseGetOutcome("unavailable") if first_sku else _NOT_ASSIGNED
    if mapped.code == GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN:
        # A 403 on a later SKU of an available product may be a permission problem; never
        # report it as "not assigned".
        return LicenseGetOutcome("unavailable") if first_sku else _UNCHECKED
    if mapped.code in TRANSIENT_ITEM_ERRORS:
        return _UNCHECKED
    raise licensing_error(mapped)


def licensing_error(error: GoogleWorkspaceError) -> GoogleWorkspaceError:
    return GoogleWorkspaceLicensing._licensing_error(error)


class GoogleWorkspaceLicensing:
    """Read license assignments for one verified customer without persisting them."""

    def __init__(
        self,
        db: Session,
        client_factory: GoogleWorkspaceClientFactory,
        user_lookup: GoogleWorkspaceUserLookup,
        *,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.db = db
        self.client_factory = client_factory
        self.user_lookup = user_lookup
        self.monotonic = monotonic

    @classmethod
    def from_settings(cls, db: Session) -> GoogleWorkspaceLicensing:
        factory = GoogleWorkspaceClientFactory.from_settings(db)
        return cls(db, factory, GoogleWorkspaceUserLookup(factory))

    @staticmethod
    def select_products(product_ids: Sequence[str] | None) -> tuple[LicenseProduct, ...]:
        if not product_ids:
            return LICENSE_CATALOGUE
        requested: list[str] = []
        for product_id in product_ids:
            if product_id not in CATALOGUE_BY_PRODUCT_ID:
                raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.LICENSING_PRODUCT_UNSUPPORTED)
            if product_id not in requested:
                requested.append(product_id)
        return tuple(
            product for product in LICENSE_CATALOGUE if product.product_id in set(requested)
        )

    def summarize(
        self,
        *,
        actor: User,
        organization_id: UUID,
        product_ids: Sequence[str] | None = None,
    ) -> LicenseInventory:
        products = self.select_products(product_ids)
        customer_id = self._verified_customer_id(actor, organization_id)
        client: Any | None = None
        request_count = 0
        deadline = self.monotonic() + MAX_SUMMARY_SECONDS
        summaries: list[LicenseProductSummary] = []
        try:
            client = self._client(actor, organization_id)
            for product in products:
                if request_count >= MAX_SUMMARY_REQUESTS or self.monotonic() >= deadline:
                    summaries.append(self._not_checked(product))
                    continue
                counts: Counter[str] = Counter()
                google_names: dict[str, str] = {}
                availability: Availability = "available"
                unavailable_reason: UnavailableReason | None = None
                page_token: str | None = None
                pages = 0
                while True:
                    if (
                        pages >= MAX_PAGES_PER_PRODUCT
                        or request_count >= MAX_SUMMARY_REQUESTS
                        or self.monotonic() >= deadline
                    ):
                        availability = "incomplete"
                        break
                    arguments: dict[str, Any] = {
                        "productId": product.product_id,
                        "customerId": customer_id,
                        "maxResults": LIST_PAGE_SIZE,
                        "fields": LIST_FIELDS,
                    }
                    if page_token is not None:
                        arguments["pageToken"] = page_token
                    request_count += 1
                    pages += 1
                    try:
                        response = self._execute(
                            client.licenseAssignments().listForProduct(**arguments)
                        )
                    except _ProductUnavailable as unavailable:
                        if pages == 1:
                            availability = "not_available"
                            unavailable_reason = unavailable.reason
                        else:
                            # Losing a product mid-pagination is not a clean "not available".
                            availability = "incomplete"
                        break
                    items, page_token = self._list_page(response)
                    for item in items:
                        sku_id, sku_name = self._list_item(item, product.product_id)
                        counts[sku_id] += 1
                        if sku_name is not None:
                            google_names.setdefault(sku_id, sku_name)
                    if page_token is None:
                        break
                summaries.append(
                    self._summary(product, availability, unavailable_reason, counts, google_names)
                )
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise self._licensing_error(map_google_api_error(error)) from None
        finally:
            self._close_client(client, organization_id)
        return LicenseInventory(
            products=tuple(summaries),
            incomplete=any(
                summary.availability in {"incomplete", "not_checked"} for summary in summaries
            ),
            google_request_count=request_count,
        )

    def list_user_licenses(
        self,
        *,
        actor: User,
        organization_id: UUID,
        user_id: str,
        product_ids: Sequence[str] | None = None,
    ) -> UserLicenseInventory:
        """Read one user's catalogued assignments with batched ``licenseAssignments.get`` calls.

        Two phases, each sent as License Manager batch requests (``/batch``, at most
        ``USER_LOOKUP_BATCH_SIZE`` gets per HTTP round trip): first one get for the first SKU of
        every product, which also tells whether the tenant has the product at all; then the
        remaining SKUs of the products that are available. Batches are sent sequentially from a
        single client (no threads), so the number of HTTP round trips drops from one per SKU to
        typically two, while the request (quota) count stays bounded by the same budget.
        """

        products = self.select_products(product_ids)
        normalized_id = user_id.strip()
        if not normalized_id.isdigit() or len(normalized_id) > 30:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_RESOURCE_ID_INVALID)
        user = self.user_lookup.lookup_by_id(
            actor=actor, organization_id=organization_id, user_id=normalized_id
        )
        primary_email = user.primary_email
        client: Any | None = None
        budget = _LookupBudget(
            deadline=self.monotonic() + MAX_USER_LOOKUP_SECONDS,
            remaining_requests=MAX_USER_LOOKUP_REQUESTS,
        )
        outcomes: dict[tuple[int, int], _GetOutcome] = {}
        try:
            client = self._client(
                actor, organization_id, timeout_seconds=USER_LOOKUP_BATCH_TIMEOUT_SECONDS
            )
            first_keys = [(index, 0) for index, product in enumerate(products) if product.skus]
            self._run_get_batches(client, products, first_keys, primary_email, budget, outcomes)
            remaining_keys = [
                (index, sku_index)
                for index, product in enumerate(products)
                if outcomes.get((index, 0), _UNCHECKED).state != "unavailable"
                for sku_index in range(1, len(product.skus))
            ]
            self._run_get_batches(client, products, remaining_keys, primary_email, budget, outcomes)
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise self._licensing_error(map_google_api_error(error)) from None
        finally:
            self._close_client(client, organization_id)

        assignments: list[UserLicenseAssignment] = []
        unavailable: list[str] = []
        unchecked = 0
        checked_products = 0
        for index, product in enumerate(products):
            if outcomes.get((index, 0), _UNCHECKED).state == "unavailable":
                # The tenant lacks this product; its other SKUs were deliberately not requested.
                unavailable.append(product.product_id)
                checked_products += 1
                continue
            product_unchecked = 0
            for sku_index, sku in enumerate(product.skus):
                outcome = outcomes.get((index, sku_index), _UNCHECKED)
                if outcome.state == "unchecked":
                    product_unchecked += 1
                elif outcome.state == "assigned":
                    self._verify_assignment(outcome.response, product, sku, primary_email)
                    assignments.append(
                        UserLicenseAssignment(
                            product_id=product.product_id,
                            product_name=product.name,
                            sku_id=sku.sku_id,
                            sku_name=sku.name,
                        )
                    )
            unchecked += product_unchecked
            if product_unchecked == 0:
                checked_products += 1
        return UserLicenseInventory(
            user=LicenseUser(id=user.id, primary_email=primary_email, full_name=user.full_name),
            assignments=tuple(assignments),
            unavailable_product_ids=tuple(unavailable),
            incomplete=unchecked > 0,
            unchecked_sku_count=unchecked,
            checked_product_count=checked_products,
            google_request_count=budget.request_count,
        )

    def _run_get_batches(
        self,
        client: Any,
        products: Sequence[LicenseProduct],
        keys: Sequence[tuple[int, int]],
        primary_email: str,
        budget: _LookupBudget,
        outcomes: dict[tuple[int, int], _GetOutcome],
    ) -> None:
        run_license_get_batches(
            client, products, keys, primary_email, budget, outcomes, monotonic=self.monotonic
        )

    def _client(
        self,
        actor: User,
        organization_id: UUID,
        *,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
    ) -> Any:
        try:
            return self.client_factory.for_licensing_reads(
                actor=actor,
                organization_id=organization_id,
                scopes=(LICENSING_SCOPE,),
                request_timeout_seconds=timeout_seconds,
            )
        except GoogleWorkspaceError as error:
            raise self._licensing_error(error) from None

    def _execute(self, request: Any, *, not_found_is_unavailable: bool = True) -> Any:
        """Run one read with retries disabled and classify per-product unavailability.

        Returns None for a 404 when ``not_found_is_unavailable`` is false (a user without that
        SKU). Raises ``_ProductUnavailable`` for products the tenant does not have, and a typed,
        licensing-specific error for scope, API-enablement and transport failures.
        """

        try:
            return request.execute(num_retries=0)
        except HttpError as error:
            status_code = getattr(error.resp, "status", None)
            if status_code == 404:
                if not_found_is_unavailable:
                    raise _ProductUnavailable("not_found") from None
                return None
            if status_code == 400:
                raise _ProductUnavailable("not_found") from None
            mapped = map_google_api_error(error)
            if mapped.code == GoogleWorkspaceErrorCode.GOOGLE_FORBIDDEN:
                raise _ProductUnavailable("forbidden") from None
            raise self._licensing_error(mapped) from None
        except GoogleWorkspaceError:
            raise
        except Exception as error:
            raise self._licensing_error(map_google_api_error(error)) from None

    @staticmethod
    def _licensing_error(error: GoogleWorkspaceError) -> GoogleWorkspaceError:
        if error.code in {
            GoogleWorkspaceErrorCode.DELEGATION_REJECTED,
            GoogleWorkspaceErrorCode.MISSING_SCOPE_OR_PERMISSION,
            GoogleWorkspaceErrorCode.GOOGLE_UNAUTHORIZED,
        }:
            return GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSING_SCOPE_NOT_GRANTED,
                google_reason=error.google_reason,
            )
        if error.code == GoogleWorkspaceErrorCode.GOOGLE_API_UNAVAILABLE:
            return GoogleWorkspaceError(
                GoogleWorkspaceErrorCode.LICENSING_API_NOT_ENABLED,
                google_reason=error.google_reason,
            )
        return error

    def _verified_customer_id(self, actor: User, organization_id: UUID) -> str:
        connector = self.db.scalar(
            select(ConnectorConfig).where(
                ConnectorConfig.organization_id == organization_id,
                ConnectorConfig.connector_type == "google_workspace",
            )
        )
        if connector is None or not connector.admin_subject_email:
            raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.CONNECTOR_NOT_CONFIGURED)
        administrator = self.user_lookup.lookup(
            actor=actor,
            organization_id=organization_id,
            email=connector.admin_subject_email,
        )
        return administrator.customer_id

    @staticmethod
    def _not_checked(product: LicenseProduct) -> LicenseProductSummary:
        return LicenseProductSummary(
            product_id=product.product_id,
            product_name=product.name,
            availability="not_checked",
            unavailable_reason=None,
            assigned_count=None,
            skus=(),
        )

    @staticmethod
    def _summary(
        product: LicenseProduct,
        availability: Availability,
        unavailable_reason: UnavailableReason | None,
        counts: Counter[str],
        google_names: dict[str, str],
    ) -> LicenseProductSummary:
        if availability == "not_available":
            return LicenseProductSummary(
                product_id=product.product_id,
                product_name=product.name,
                availability=availability,
                unavailable_reason=unavailable_reason,
                assigned_count=None,
                skus=(),
            )
        catalogued_ids = {sku.sku_id for sku in product.skus}
        skus = [
            LicenseSkuSummary(
                sku_id=sku.sku_id,
                sku_name=sku.name,
                catalogued=True,
                assigned_count=counts.get(sku.sku_id, 0),
            )
            for sku in product.skus
        ]
        skus.extend(
            LicenseSkuSummary(
                sku_id=sku_id,
                sku_name=google_names.get(sku_id, sku_id),
                catalogued=False,
                assigned_count=count,
            )
            for sku_id, count in sorted(counts.items())
            if sku_id not in catalogued_ids
        )
        return LicenseProductSummary(
            product_id=product.product_id,
            product_name=product.name,
            availability=availability,
            unavailable_reason=None,
            assigned_count=sum(counts.values()),
            skus=tuple(skus),
        )

    @classmethod
    def _list_page(cls, response: Any) -> tuple[list[Any], str | None]:
        if not isinstance(response, dict):
            cls._invalid_response()
        items = response.get("items", [])
        if items is None:
            items = []
        if not isinstance(items, list) or len(items) > LIST_PAGE_SIZE:
            cls._invalid_response()
        token = response.get("nextPageToken")
        if token in (None, ""):
            return items, None
        if not isinstance(token, str) or len(token) > MAX_PAGE_TOKEN_LENGTH:
            cls._invalid_response()
        return items, token

    @classmethod
    def _list_item(cls, item: Any, product_id: str) -> tuple[str, str | None]:
        if not isinstance(item, dict):
            cls._invalid_response()
        if item.get("productId") != product_id:
            cls._invalid_response()
        sku_id = cls._identifier(item.get("skuId"))
        return sku_id, cls._optional_name(item.get("skuName"))

    @classmethod
    def _verify_assignment(
        cls, response: Any, product: LicenseProduct, sku: LicenseSku, primary_email: str
    ) -> None:
        if not isinstance(response, dict):
            cls._invalid_response()
        if response.get("productId") != product.product_id or response.get("skuId") != sku.sku_id:
            cls._invalid_response()
        returned_user = response.get("userId")
        if not isinstance(returned_user, str) or (
            returned_user.strip().casefold() != primary_email.casefold()
        ):
            cls._invalid_response()

    @classmethod
    def _identifier(cls, value: Any) -> str:
        if not isinstance(value, str) or not IDENTIFIER_PATTERN.fullmatch(value):
            cls._invalid_response()
        return value

    @staticmethod
    def _optional_name(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        normalized = " ".join(value.split())
        if not normalized or any(ord(char) < 32 for char in normalized):
            return None
        return normalized[:MAX_SKU_NAME_LENGTH]

    @staticmethod
    def _invalid_response() -> None:
        raise GoogleWorkspaceError(GoogleWorkspaceErrorCode.GOOGLE_API_ERROR)

    @staticmethod
    def _close_client(client: Any | None, organization_id: UUID) -> None:
        if client is None:
            return
        try:
            close = getattr(client, "close", None)
            if callable(close):
                close()
        except Exception:
            logger.warning(
                "License Manager client close failed organization_id=%s", organization_id
            )
