# LIC-001 — Google Workspace licensing

Status (2026-12-19): **LIC-001.1 read-only license inventory implemented and covered by automated
tests with mocked Google clients, and live read-only verified by the owner on 2026-12-19 (see §6).**
**LIC-001.2 guarded single-user assign/reassign/remove implemented and covered by automated tests
with mocked Google clients only (see §5 and §7); no live license write has been performed.**
Recovery checkpoint: `docs/LIC-001.2_RECOVERY.md`.

Asana: LIC-001 `1218820050773699` — "read-only SKU and assignment inventory first; safe
single-user assign/remove where supported … Bulk parity deferred; never remove a real license
without explicit authorization".

## 1. Inventory before this change

- `docs/DIR-001_USER_ADMINISTRATION_INVENTORY.md` recorded license information and assignment as
  **not implemented**: no License Manager client, endpoint or UI, and a separate `apps.licensing`
  scope plus a safety design were required.
- The parity catalogue listed all `licensing.*` capabilities as `missing` (roadmap epic LIC-001).
- User creation, suspension, deletion and restore documentation already warns that Google tenant
  policy can assign licenses or continue charges; none of those workflows touches licenses.

## 2. Scope risk

The Enterprise License Manager API (`licensing` v1) has **one** OAuth scope:

```text
https://www.googleapis.com/auth/apps.licensing
```

There is no read-only variant. A Domain-Wide Delegation (DWD) grant for this scope therefore lets
the service account, impersonating the delegated administrator, also insert, patch, update and
delete license assignments. WGASuite limits that risk in code rather than in the grant:

- the scope is isolated in its own allowed-scope set (`LICENSING_SCOPE`,
  `LICENSING_ALLOWED_SCOPE_SETS` in `backend/app/connectors/google_workspace_credentials.py`); it
  cannot be combined with any other scope and no other family can request it;
- a dedicated client factory method, `for_licensing_reads`, builds a fresh, uncached `licensing`
  v1 client after the usual tenant checks (organization access, recovery lockdown, active
  customer, active lifecycle, verified Google customer identity);
- LIC-001.1 only calls `licenseAssignments.listForProduct` and `licenseAssignments.get`. List pages
  run with `num_retries=0` and a 10-second per-request timeout; per-user gets are sent as License
  Manager batch requests (no backoff retries, 20-second timeout per batch). The read path references
  no write method;
- the LIC-001.2 write path has its own factory method, `for_licensing_writes`, which requires
  customer-administrator access (not connector-operation access) before any credential lookup, and
  is used only by `google_workspace_license_changes.py` through the mutation-safety kernel. Reads in
  that service (state fingerprint, reconciliation) keep using `for_licensing_reads`.

Granting `apps.licensing` is an explicit owner decision. Tenants that do not grant it keep every
other WGASuite feature; the license views show a "scope not granted" message instead.

## 3. Product/SKU catalogue

`LICENSE_CATALOGUE` in `backend/app/services/google_workspace_licensing.py` is a bounded, explicit
list of 20 products and 70 SKUs. Source: Google, *Product and SKU IDs* for the Enterprise License
Manager API, <https://developers.google.com/workspace/admin/licensing/v1/how-tos/products>,
retrieved 2026-12-19. The IDs were copied from the page's HTML tables (not from memory) and are
verified against that page only; they are **not yet confirmed against a live tenant**.

| Product ID | Product | SKUs (count) |
| --- | --- | --- |
| `Google-Apps` | Google Workspace | Business Starter/Standard/Plus (`1010020027`/`1010020028`/`1010020025`), Enterprise Essentials/Starter/Standard/Plus, Essentials, Enterprise Essentials Plus, Frontline Starter/Standard/Plus, Business Continuity (+Plus), legacy G Suite SKUs, Education Fundamentals/Gmail Only, Nonprofits (22) |
| `101034` | Google Workspace Archived User | 7 |
| `101031` | Google Workspace for Education | Standard/Plus variants incl. legacy (8) |
| `101037` | Education: Teaching and Learning | 1 |
| `101047` | Gemini (add-ons, incl. education) | 6 |
| `101068` | Gemini Business | 1 |
| `Google-Vault` | Google Vault | `Google-Vault`, `Google-Vault-Former-Employee` |
| `101033` | Google Voice | 5 |
| `101043` | Additional Storage | 3 |
| `101001` / `101005` | Cloud Identity / Cloud Identity Premium | 1 / 1 |
| `101038` / `101054` | AppSheet / AppSheet User Pass | 3 / 1 |
| `101036`, `101039`, `101040`, `101035`, `101052`, `101050`, `101049` | Meet Global Dialing, Assured Controls, Chrome Enterprise Premium, Cloud Search, Chat Interoperability, Colab, Endpoint Education Upgrade | 1, 2, 1, 1, 1, 2, 1 |

Deliberate exclusions: Chromebook software (`Google-Chrome-Device-Management`), which Google
lists as domain-wide/device SKUs rather than per-user assignments. Nonprofit editions reuse the
general SKU IDs and are listed once, plus `Google-Apps-For-Nonprofits`.

A SKU returned by Google for a catalogued product but absent from the catalogue is still counted
and shown as "Not in WGASuite's catalogue" with Google's sanitized `skuName`; products outside the
catalogue are never requested. Requests may narrow the read to a subset of catalogued products
(`product_ids`); any other product ID is refused (`licensing_product_unsupported`, HTTP 422).

## 4. Read design (LIC-001.1)

### Endpoints

Both live in `backend/app/api/v1/licensing.py` (a separate router included in `app/main.py`).
Authorization is the same as the domain and admin-role inventories: connector-operation access
(`require_customer_connector_operation_access`: platform admin/support, customer admin or customer
user of the organization's customer); a rejected actor is audited and never reaches the service.
Both responses are `Cache-Control: no-store`.

| Endpoint | Google calls | Result |
| --- | --- | --- |
| `POST /api/v1/organizations/{id}/google-workspace/licenses/summary` (body `{"product_ids": []}`) | one Directory `users.get` of the delegated admin to read and verify the customer ID, then `licenseAssignments.listForProduct(productId, customerId, maxResults=1000, fields=items(productId,skuId,skuName),nextPageToken)` per product, paginated | Per product: `availability` (`available`, `not_available`, `incomplete`, `not_checked`), assigned count and per-SKU counts |
| `POST /api/v1/organizations/{id}/google-workspace/users/licenses/list` (body `{"user_id": "<immutable id>"}`) | Directory `users.get` by immutable ID (customer verified), then `licenseAssignments.get(productId, skuId, userId=<verified primary email>)` per catalogued SKU, sent in batches (see "Per-user lookup performance") | The user's catalogued assignments, products skipped as unavailable, completeness |

The tenant summary deliberately requests no `userId` field: it returns, stores and audits counts
only. The per-user lookup verifies every returned assignment's product, SKU and user (case-folded
primary email) and fails closed on a mismatch.

### Missing scope, missing products and budgets

| Condition | Handling |
| --- | --- |
| DWD grant for `apps.licensing` missing (token refresh `unauthorized_client` → `delegation_rejected`), 403 `insufficientPermissions`, or 401 | `licensing_scope_not_granted` (HTTP 403). The UI says: add `https://www.googleapis.com/auth/apps.licensing` to the connector's DWD client. Directory failures before the licensing call keep their own codes. |
| Enterprise License Manager API not enabled in the Cloud project (403 `accessNotConfigured`) | `licensing_api_not_enabled` (HTTP 409) |
| Product the tenant does not have: 404 or 400 on the first page | Product `not_available` (`unavailable_reason=not_found`), not a failure |
| 403 without a scope/quota reason | Product `not_available` (`unavailable_reason=forbidden`); the UI warns when every product is forbidden (likely missing license-management privilege of the delegated admin) |
| Per-user `get` returns 404 | User does not hold that SKU |
| Per-user `get` returns 400/403 (no scope/quota reason) | On a product's first SKU: product listed as unavailable and its other SKUs are not requested. On a later SKU of an available product: 400 → that SKU is reported as not assigned; 403 → that SKU is left unchecked (`incomplete=true`), so a permission problem is never shown as "not assigned" |
| Per-user batch item returns 429, 403 rate-limit reason, 5xx or times out | That SKU is left unchecked (`incomplete=true`, counted in `unchecked_sku_count`); the other items still count. Not retried |
| Per-user batch item returns another error (scope, API not enabled, 401 after the library's single credential-refresh resend, 409, …) | The whole lookup fails closed with the mapped code |
| Per-user batch request itself fails (HTTP status, timeout, network, malformed multipart) or an item has no response | The whole lookup fails (`google_api_error` for a missing item) |
| Product lost mid-pagination | Product `incomplete` |
| Budgets: 25 pages (25,000 assignments) per product, 120 requests and 60 s per summary; 100 requests and 45 s per user lookup | Over budget → product `incomplete` (count is a lower bound) or `not_checked`; the response has `incomplete=true`; per-user responses report `unchecked_sku_count` |
| 429, 5xx, timeout, network (summary pages) | The whole read fails with the shared sanitized code; nothing is retried |
| Malformed or cross-product data | `google_api_error`, fail closed |

### Per-user lookup performance

The first live lookup (2026-12-19) sent one `licenseAssignments.get` per catalogued SKU,
sequentially: 70 HTTP round trips for the full catalogue (plus the Directory `users.get`), roughly
30–40 seconds. The lookup now uses License Manager batch requests
(`https://licensing.googleapis.com/batch`, the `batchPath` in the licensing v1 discovery document;
Google allows up to 1000 calls per batch) via `new_batch_http_request()` on the same client,
in two phases:

1. one batch with the first SKU of every requested product (20 gets for the full catalogue), which
   also shows whether the tenant has the product at all (400/403 → unavailable, rest skipped);
2. batches of at most `USER_LOOKUP_BATCH_SIZE` = 50 gets for the remaining SKUs of the available
   products (at most 50 for the current catalogue).

| Full catalogue (20 products, 70 SKUs) | HTTP round trips to License Manager | Google requests (quota) |
| --- | --- | --- |
| Before (sequential) | 70 | 70 (fewer when products are unavailable) |
| After (batched) | 2 | 70 (fewer when products are unavailable) |

Expected wall time is a few seconds (two round trips; Google may execute batch items in any order
and in parallel). Each item still counts as one request against quota, so the existing 100-request
and 45-second budgets apply per item and are checked before every batch; items that do not fit are
reported as unchecked. Alternatives considered: a thread pool (googleapiclient/httplib2 objects are
not thread-safe, so it needs one authorized HTTP client per worker and still pays one round trip
per SKU, only in parallel) and a per-user list call (License Manager has none: `listForProduct` and
`listForProductAndSku` are customer-wide, which would page every assignment in the tenant and read
other users' identities). Batching is single-threaded, keeps one client and the same per-item error
semantics. The batch timeout is 20 seconds (the connector maximum) because one HTTP call now
carries up to 50 gets. Live timing is still to be confirmed.

### Audit

`google_workspace.license_inventory.listed` and `google_workspace.user_licenses.listed`, object ID
= organization, with only aggregate metadata (`read_only`, product/assignment counts, incomplete,
request count, product-filter size). No user identities, SKU lists, page tokens or raw Google
responses are audited. Failures record the sanitized error code and safe Google reason.

### Frontend

- **Directory › Licenses** (`/directory/licenses`, `LicensesInventory.tsx`): read-only notice with
  the scope risk, on-demand "Load license summary" (no automatic tenant-wide scan), summary cards,
  one table row per assigned SKU (zero-count SKUs are hidden; an available product without
  assignments shows "No assignments"), status badges, "At least N" for incomplete counts.
- **User detail** (`UserLicenses.tsx` in the exact-lookup detail view): on-demand "Load licenses"
  by immutable user ID.
- `licensingPresentation.ts` maps error codes to friendly messages; `scopes.ts` exports
  `LICENSING_SCOPE`.

No database migration was needed: nothing is persisted.

## 5. LIC-001.2 design — guarded single-user assign / reassign / remove (implemented 2026-12-19)

The design below is implemented as written, with the decisions recorded in §5.1.

Follows `docs/MUTATION_SAFETY.md`. Bulk, CSV, selectors and SKU synchronization stay out of scope.

1. **Operations.** `insert` (assign one catalogued SKU to one user), `patch` (reassign one user
   from SKU A to SKU B within the same product) and `delete` (remove one SKU from one user). Only
   catalogued per-user SKUs; archived-user and Gemini/education add-ons are allowed only after a
   per-SKU review flag is set in the catalogue.
2. **Authorization.** Customer administrator (as other writes) for assign/reassign; remove
   additionally requires a separate `google_workspace_license_remove` reauthentication grant bound
   to session, connector revision, target and SKU. A separate admin-gated factory method
   (`for_licensing_writes`) is the only way to obtain a client for writes.
3. **Preview.** Resolve the user by immutable ID (customer verified), read the user's current
   assignments for the product with `get`, and show explicit impact text:
   - *assign*: "Google may start billing this license; the user gains access to the SKU's
     services";
   - *reassign*: "Services not included in the target SKU stop working for this user";
   - *remove*: "The user loses access to the services of this SKU; for the last Google Workspace
     SKU the user can no longer use Gmail/Drive/etc.; data is retained per Google policy but may be
     inaccessible; billing changes follow the subscription's plan".
   Protected targets: the delegated admin subject, the acting administrator, super admins (remove
   and reassign), service identities, and users with a pending/unknown license write.
4. **Confirmation.** Random five-minute secret, only its SHA-256 digest stored, single use via the
   atomic `pending → executing` transition, bound to actor, customer, organization, connector ID +
   `connection_config_revision`, bearer session, target immutable ID, product, SKU(s) and a state
   fingerprint of the user's observed assignments for that product. Typed confirmation of the user
   address for remove. Any difference at execution → rejected, no Google call.
5. **Execution.** Re-read the state fingerprint, then exactly **one** write (`insert`, `patch` or
   `delete`) with `num_retries=0`. 429 and explicit rejections are definitive failures; timeouts,
   network errors and 5xx are `unknown`.
6. **Unknown outcome.** Read-only reconciliation with a bounded number of `get` calls for the
   involved SKU(s); never resubmits and never claims causation. Customer-admin closure by
   correlation ID after one fresh observation, as for other families.
7. **Audit.** Separate preview, mutation and reconciliation events with product/SKU IDs, immutable
   target ID, outcome and correlation ID; no secrets or raw responses.
8. **Live acceptance.** Only on a dedicated synthetic test user. **Never remove a real user's
   license without explicit, written authorization of the tenant owner for that specific user and
   SKU.** Assign/remove of a paid SKU may incur charges; the owner must approve the SKU and test
   user before any live write.

### 5.1 What is built (LIC-001.2)

Files: `backend/app/services/google_workspace_license_changes.py` (service),
`backend/app/api/v1/license_changes.py` (router, included in `app/main.py`),
`backend/app/schemas/google_workspace_license_change.py`,
`backend/app/models/google_workspace_license_change_confirmation.py`, Alembic revision
`0033_license_changes`, `for_licensing_writes` in `google_workspace_client.py`, and the frontend
`UserLicenseChanges.tsx` rendered in the user detail Licenses section.

| Endpoint (`/api/v1/organizations/{id}/google-workspace/...`) | Purpose | Google calls |
| --- | --- | --- |
| `GET licenses/changes/catalogue` | Reviewed, writable product/SKU subset for the picker | none |
| `POST users/licenses/changes/reauthenticate` | Remove/reassign only: WGASuite password → grant | Directory `users.get` (target + delegated admin) |
| `POST users/licenses/changes/preview` | Validate, read state, issue confirmation | Directory `users.get` ×2, `licenseAssignments.get` per catalogued SKU of the product |
| `POST users/licenses/changes/execute` | Re-validate and write once | same reads, then one `insert`/`patch`/`delete` |
| `POST users/licenses/changes/reconcile` | Original actor, by token: bounded read-only observation | `licenseAssignments.get` (1–2 per attempt) |
| `POST users/licenses/changes/resolve-unknown` | Any customer admin, by correlation ID + `ACKNOWLEDGE UNKNOWN` | one observation |

Decisions:

- **Role.** Every endpoint requires customer-administrator access to the organization's customer
  (`require_user_status_admin`, the same rule as user delete, suspend, password and profile
  writes); platform administrators pass this check. License changes are not restore-like, so the
  `platform_admin`-only rule of user restore does not apply. Resolve-unknown is also
  customer-admin, consistent with group-alias resolve-unknown, so a lost token cannot lock a user's
  license changes forever.
- **Writable SKUs.** `WRITABLE_SKUS` in the service is an explicit, reviewed subset of the read
  catalogue: Google Workspace Business Starter/Standard/Plus, Enterprise
  Essentials/Starter/Standard/Plus, Essentials, Enterprise Essentials Plus, Frontline
  Starter/Standard/Plus; Google Vault (both SKUs); Google Voice; Additional Storage; Cloud
  Identity and Cloud Identity Premium; AppSheet and AppSheet User Pass. Archived-user (`101034`),
  education (`101031`, `101037`, education Google-Apps SKUs), Gemini (`101047`, `101068`), legacy
  G Suite and nonprofit SKUs and the smaller add-ons stay read-only (`license_sku_not_writable`).
- **Operations.** Assign requires that the user holds no catalogued SKU of the product
  (`license_already_assigned` otherwise; use reassign). Reassign moves from a held SKU to another
  reviewed SKU of the same product with `licenseAssignments.patch(productId, skuId=<old>,
  userId, body={"skuId": <new>})`. Remove deletes one held SKU.
- **Protected targets.** All operations: the delegated admin subject (ID or any address), the
  acting WGASuite administrator, the connector service identity, guests (or unknown guest
  status), archived and deleted users, users outside the verified Google customer. Remove and
  reassign: also super and delegated administrators (or unknown admin status) —
  `license_target_protected`. Assign to an administrator is allowed. A user with an `executing`
  or `unknown` license change (`license_change_unresolved`) or an active user-lifecycle claim
  (delete, rename, alias, password, OU move, status) cannot get a new preview.
- **Bindings.** The confirmation row (one per organization + user) stores only the SHA-256 token
  digest and binds actor, customer, organization, connector ID + `connection_config_revision`,
  bearer-session digest, verified Google customer, target immutable ID + primary email,
  operation, product, SKU, new SKU, an intent digest (including the impact acknowledgement) and a
  state fingerprint (`id`, customer, primary email, archived/guest/admin flags, product and the
  sorted held SKU IDs). The reauthentication grant (WGASuite password, consumed at preview) is
  bound to actor, session, tenant, connector revision, target, operation and — because the grant
  table has no SKU columns — a purpose `google_workspace_license_{remove|reassign}:<digest>` whose
  digest covers operation, product, SKU and new SKU. A grant for another SKU, session or operation
  is refused.
- **Execution.** Intent digest, status, expiry, then local bindings (customer, connector ID and
  revision, session, grant) are checked from the database before any Google client; the typed
  confirmation (`REMOVE LICENSE <address>` / `CHANGE LICENSE <address>`) next; then the target and
  product state are re-read and the fingerprint compared (`license_change_state_changed`, row
  `rejected`, no write). The local bindings are re-checked under the per-user advisory lock before
  the atomic `pending → executing` consumption.
- **Errors.** 412 (or 400/403 with reason `limitExceeded`) → `license_seats_unavailable`; 409 →
  `license_already_assigned`; 404 → `license_assignment_not_found` (remove/reassign) or
  `license_product_not_available` (assign); other 400 → `license_change_rejected`; missing grant /
  401 / `insufficientPermissions` → `licensing_scope_not_granted`; `accessNotConfigured` →
  `licensing_api_not_enabled`; 403 → `google_forbidden`; 429 → `google_rate_limited`. All are
  definitive (`failed`). Timeouts, network errors, 5xx and an insert/patch response that does not
  show the approved product/SKU are `unknown` with a correlation ID. A state read over its 45 s
  budget fails closed with `license_state_incomplete`.
- **Reconciliation.** Assign: target SKU held? Remove: SKU no longer held? Reassign: new SKU held
  and old SKU not held? Applied → `reconciled` (`observed_applied_unattributed`), observed but not
  applied after the bounded window → `failed` (`observed_not_applied`), no observation → stays
  `unknown`. Resolve-unknown accepts `unknown` rows and `executing` rows past the 10-minute lease.
- **Audit.** `google_workspace.license_change.{reauthenticated,previewed,executed,reconciled,resolved}`
  with the target immutable ID as object, and metadata limited to operation, product/SKU IDs,
  counts, outcome, correlation ID and states. No tokens, passwords, addresses or raw responses.
- **Lifecycle coverage.** The new table is included in tenant lifecycle invalidation, the
  connection-replacement pending guard, tenant removal (archive + allowlisted FK tables).

Known limitations: the state read is one `get` per catalogued SKU of the product (up to 22 for
Google Workspace) at preview and again at execution; SKUs outside the catalogue are invisible to
the fingerprint (Google then refuses an assign with 409). License changes do not appear in the
user-lifecycle conflict check of other families (only the reverse is enforced).

## 6. Owner actions for live acceptance of LIC-001.1

1. In Google Admin → Security → Access and data control → API controls → Manage Domain-Wide
   Delegation, add `https://www.googleapis.com/auth/apps.licensing` to the WGASuite service
   account's client ID (keep the existing scopes). Remember: this scope also permits license
   writes; WGASuite only reads.
2. Enable the **Enterprise License Manager API** in the service account's Google Cloud project.
3. The delegated administrator needs license-read privileges (a super admin works).
4. Open Directory › Licenses, load the summary and compare per-SKU counts with Admin console →
   Billing → Licenses; then load licenses for one test user and compare with the user's Licenses
   panel. Record which catalogue IDs were observed live.

Read-only acceptance performs no license write.

**Result (2026-12-19):** steps 1–4 done. The summary reported 2 assignments of Google Workspace
Business Starter (`Google-Apps` / `1010020027`) and 0 for the other catalogued products (all 20
products readable), matching Admin console → Billing → Subscriptions ("2 assigned"). A per-user
lookup returned Business Starter for a test user; one product was skipped as not available. Only
`1010020027` was observed live; the other catalogue IDs remain unconfirmed. Observation: the
per-user lookup issues one `licenseAssignments.get` per catalogued SKU and took roughly 30–40
seconds. Follow-up done the same day: the lookup now uses batch requests (2 instead of 70 HTTP
round trips, see "Per-user lookup performance"); live timing still to be re-checked.

## 7. Owner live-acceptance plan for LIC-001.2 (not performed)

Only on a **dedicated synthetic test user** created for this purpose (no mailbox data, no real
person). **Never remove or change a real user's license without explicit, written authorization of
the tenant owner for that specific user and SKU.** Assigning a paid SKU can create charges: the
owner approves the SKU and the test user before any live write.

1. Create a synthetic test user (for example through WGASuite user creation) in a test OU. Confirm
   in Admin console → Billing that at least one unassigned seat of the chosen SKU exists (on a
   Flexible Plan an assignment is billed).
2. The DWD grant for `apps.licensing` already exists from LIC-001.1; the delegated administrator
   must be allowed to manage licenses (a super admin works).
3. Load the test user's licenses, then **Assign** the approved SKU: check the preview impact text,
   confirm once, and compare with the user's Licenses panel in the Admin console.
4. Optional, only if a second reviewed SKU of the same product is approved and has a free seat:
   **Change** to it (reauthentication + typed `CHANGE LICENSE <address>`), then verify.
5. **Remove** the license from the test user (reauthentication + typed `REMOVE LICENSE <address>`)
   and verify the seat is released.
6. Negative checks without writes: try to remove a license from an administrator (refused), and
   let a preview expire before confirming (refused).
7. Record the outcome in `docs/PROJECT_LOG.md` and the parity rows (`live_google` evidence), then
   delete or suspend the synthetic test user.
