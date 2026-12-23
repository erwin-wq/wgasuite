# WGASuite Engineering History

This document records significant product, architecture, security and release-engineering
decisions. It is intentionally a curated history rather than a transcript of individual development
sessions. DREAD references describe the risk-assessment methodology and compatibility-sensitive
data model; WGASuite is the current product name.

## 2026-12-23 — Guided offboarding of one user

- Added `/directory/users/offboarding` for customer administrators: seven steps for one user
  (delegates, suspend, connected apps, app passwords, groups, OU, licenses) and a printable report.
- Decision: a guide over the existing guarded single-item flows, not a new operation. No write,
  endpoint, scope, table or migration was added, and there is no bulk action.
- Decision: delegates come before the suspension, because Gmail refuses delegate reads and changes
  for a suspended owner; licenses come last, because removing one can delete data.
- Decision: a step is done only on a complete, fresh read. Failed, cut-off or incomplete reads are
  unknown, and a skipped step is never reported as done.
- Decision: only IDs and the skipped steps are kept, in `sessionStorage`. The report is not stored.
- Limits, statuses and recovery are in `docs/OFFBOARDING_ASSISTANT.md`. Mock-tested only; no live
  Google call was made.

## 2026-12-23 — Stuck user changes can be closed by a read-only observation

- Closes the 2026-12-22 follow-up. A suspend, reactivation or user OU move that timed out while
  Google applied it could not be reconciled after five minutes nor previewed again, and its row
  blocked every other write workflow of that user.
- Decision: a customer-admin resolver by correlation ID (`users/changes/resolve-unknown`, typed
  `ACKNOWLEDGE UNKNOWN`), the pattern already used for OU delete, licenses, group changes and user
  security, instead of letting reconcile accept expired tokens: a lost token or an absent original
  actor would still have left the row stuck. It covers status, OU move, profile, rename and user
  alias rows. Conclusions other than "requested state visible" wait for the ten-minute execution
  lease, and a state that was overtaken is reported as not visible now, not as not applied. All
  covered previews audit the correlation ID, so an interrupted request is findable. No migration.
  Rules per observed state are in `docs/MUTATION_SAFETY.md`.
- Same class, fixed here: profile/rename reconcile now closes the row it verified; group alias
  resolution uses the kernel execution lease instead of its own five minutes, so it can no longer
  close a live request; the user conflict check reads all rows instead of one arbitrary row per
  table; OU creation reconcile stores the created OU ID within the guarded transition. The profile
  preview route returned HTTP 500 on every valid change (response schema could not read the
  service result); it now has an endpoint-level test.
- Consequence: a stale row of the other status operation (for example an old suspend next to a
  new reactivation) now always blocks until it is resolved; before, that depended on row order.
- UI: the user detail offers the resolution next to an unknown suspension or move, and the lookup
  page has "Resolve an earlier unknown user change", which also works when the user is gone.
- Left open: unresolved standard-user creation rows (closing one is an address-claim decision).
- Mock-tested only (backend, PostgreSQL race, vitest, Playwright/axe); no live Google call.

## 2026-12-22 — First live reads of DIR-001.4 and the DIR-003.7 emptiness check

- The owner added the `admin.directory.user.security` and
  `admin.directory.device.chromeos.readonly` DWD grants. The user security panel loaded every
  section for one user. The OU emptiness check ran on the empty synthetic OU `/WGASuite-Create-QA`
  and reported zero for users, child OUs, ChromeOS devices and OU-scoped role assignments.
- Neither result was cross-checked in the Admin console, so no parity row is marked live verified.
  The ChromeOS positive control (an OU with at least one device) and a live delete are still open.
  No writes were issued.
- Fixed the emptiness wording "scoped to this OUs".
- Known follow-up: when a suspend or user OU move times out but Google applied it, and nobody
  reconciles within five minutes, the stale row keeps blocking the other write workflows of that
  user. Reconcile should be able to conclude such a row after expiry.

## 2026-12-20 — DIR-001.5 guarded revoke of one connected app and delete of one app password

- Added two guarded single-item user-security writes for one verified user (immutable ID):
  revoke one connected OAuth app (`tokens.delete(userKey, clientId)`) and delete one app-specific
  password (`asps.delete(userKey, codeId)`). One no-retry delete per digest-only, single-use,
  five-minute confirmation; new table and Alembic revision `0037_user_security_writes`, one row
  per (user, operation, item).
- Same isolated `admin.directory.user.security` scope as the DIR-001.4 panel, but writes go only
  through a separate, customer-admin-gated `for_user_security_writes` factory; the read factory is
  unchanged and still backs the list calls. No scope was added or broadened.
- Preview needs a user- and operation-bound reauthentication grant and fingerprints the user
  identity, admin flags and the item (client ID + scope digest; code ID + name + creation time).
  Execute requires typed `REVOKE APP <clientId>` / `DELETE APP PASSWORD <codeId>` and re-reads the
  item under the `user:<id>` advisory lock immediately before the write. Unknown outcomes are
  reconciled read-only (absent = observed, present = not applied) or closed via resolve-unknown.
- Decisions: customer administrator, as for the sibling password and status writes; administrator
  targets (super admin, delegated admin or any role assignment) additionally need the platform
  administrator role; the delegated subject, self, service account, guests, archived and deleted
  users are always refused; the delegated subject must be a customer-scoped super admin. Revoking
  is documented and shown in the UI as **not** blocking the app (re-authorization and
  domain-wide-delegation apps are unaffected; app access control is a separate Admin console
  setting).
- Mock-tested only (backend, PostgreSQL constraints/concurrency, vitest, Playwright/axe); no live
  write was performed. Live acceptance plan on a synthetic user with a synthetic app password in
  `docs/DIR-0015_RECOVERY.md`.

## 2026-12-20 — Hardening: cross-workflow OU claim, lock order, conditional transitions

- Closed the DIR-003.7 follow-up: user OU move, OU create, OU description, standard-user creation
  and user restore take the same `orgunit:<id>` advisory claim as the OU delete and refuse with
  the new `google_orgunit_delete_pending` (409) while a delete of that OU is pending, executing or
  unknown, at preview and again under the claim before consumption (no Google write). The delete
  now also sees a pending user creation into the OU.
- Decision: one global claim-lock order `user < group < group-member < group-owners < address <
  orgunit`, enforced fail-closed by the kernel before locking (all dialects) and by a static AST
  test. It follows the existing user/group-before-address pattern instead of an address-first
  order, so no existing workflow had to be reordered.
- Decision: no unconditional confirmation status writes. `set_confirmation_status` is now a
  compare-and-set from the legal prior state (post-write only from `executing`, `reconciled` only
  from `unknown`, rejections only from `pending`); new kernel helpers
  `finish_confirmation_execution` and `conclude_unknown_confirmation`. A concurrent
  reconcile/resolve can no longer be overwritten by a late post-write outcome. Per-family race
  tests and an AST guard cover it (group changes and user security writes are hardened in their
  own branches).
- Decision: a preview re-issues an existing confirmation row only through the conditional
  kernel helper `reissue_confirmation` (same status and token digest as read, never
  `executing`/`unknown`, never a row refreshed since the read). This closes a lost-update race in
  all 16 families that, with conditional post-write transitions, could otherwise have left a
  written row `pending` with a fresh token and allowed a second write. User status execute now
  also takes the per-user claim.
- Decision (review follow-up): every kernel transition is bound to the token digest of the
  attempt the caller holds, so a late outcome, reconcile or rejection of an earlier attempt can
  never close a later attempt that re-issued the same per-target row. Concluding transitions must
  check their result: user alias reconcile now concludes only `unknown` or lease-expired
  `executing` rows and refuses instead of reporting a conclusion it did not write; user password
  no longer turns a live `executing` row into `unknown`. Stale-lease finalizers (license, OU
  delete, user lifecycle, group alias) use one kernel helper, `conclude_unresolved_confirmation`.
- Decision: the seven families without a resolver (Gmail delegation, group membership, group
  member role, OU create, OU description, user OU move, user status) recover from a timeout by a
  new preview again, via an explicit opt-in: an `unknown` row once its five-minute window expired,
  an `executing` row only past the 10-minute execution lease. Without it, the strict re-issue rule
  would have blocked such a target (and an OU delete) forever. Families with a resolver stay
  strict. Alias operations were not added to the platform-admin user mutation resolver: its
  result contract (`observed_state`) and UI are lifecycle-specific; that is a separate story.
- The claim-lock order check now tracks the set of held keys (any held key may be re-acquired;
  a new lower key is still refused). Known limit: the static lock-order test is per function.
- LIC-001.2's per-product state read now reuses the LIC-001.1 License Manager batch helper (one
  round trip instead of one `get` per SKU) with identical classification; any incomplete evidence
  still refuses preview and execute.
- No migration, scope or parity change. Mock-tested only (backend incl. PostgreSQL); no live
  Google call was made.

## 2026-12-20 — DIR-002.3 guarded delete of one Google group

- Added a guarded single-group delete (`groups.delete` by immutable ID) on the DIR-002.2
  group-change confirmation table (operation `group_delete`, revision `0036_group_delete` only
  widens two check constraints). Same customer-administrator role as the other group writes;
  the write reuses `admin.directory.group`, evidence reads use the group read-only and role
  management read-only scopes. No scope was added or broadened.
- Evidence is read at check, at preview and again under the `group:<id>` lock right before the
  write, and is part of the fingerprint: identity and etag, exact paginated direct members
  (budget 2,000; owners/managers/nested groups counted), aliases (deleted with the group), the
  DIR-004.6 administrator role assignments held by the group, and parent groups (shown; a
  parent holding an admin role refuses). Exceeding the member or parent budget is a permanent
  refusal (`group_too_large_to_verify`). Product rule: a group that holds any administrator role assignment is refused
  (deleting it would silently revoke admin rights), as are dynamic/special groups, groups with an
  unresolved WGASuite group change, and any unverifiable evidence.
- Execution needs a purpose-scoped password reauthentication grant, the typed
  `DELETE GROUP <address>` and a single-use digest confirmation; one no-retry write. Unknown
  outcomes (including a 404 from the write itself) reuse the shared reconcile/resolve-unknown
  endpoints; a 404 only counts as deleted when the observer is verified as same-customer with a
  customer-scoped groups-read or super-admin role; a still-present
  group stays unknown for 10 minutes (Google eventual consistency) and only then counts as not
  applied. An executing/unknown deletion keeps the group's address claimed for other workflows
  until the deletion is observed.
- Decision: group deletion is presented as not restorable through WGASuite; any Google Admin
  restore window is not relied on. UI: a "Delete group" danger section after "Edit details" with
  an evidence list, disabled delete when refused, reauthentication, typed confirmation and the
  shared unknown-resolution panel. Mock-tested only; no live group delete was performed.
- After merging the kernel hardening (#102): the group create/update/delete family binds every
  transition to the attempt's token digest, concludes reconciliations through
  `conclude_unresolved_confirmation` (checked), re-issues previews via the strict
  `reissue_confirmation` (history-row move kept), and is now covered by the AST guard, the
  re-issue race and the late-outcome tests. `transition_confirmation_status` requires
  `token_digest`.

## 2026-12-20 — DIR-002.2 guarded single-group create and name/description update

- Added guarded creation of one group (`groups.insert`: email, name, description) and guarded
  update of one group's name and/or description (`groups.patch` with only those fields). One
  no-retry write per digest-only, single-use, five-minute confirmation bound to customer,
  connector ID and revision, bearer session and target; new table and Alembic revision
  `0035_group_changes`.
- Create requires a content-bound WGASuite reauthentication grant and the typed acknowledgement
  `CREATE GROUP <email>`; the preview checks the address against users, user aliases, groups,
  group aliases, recently deleted users and pending local claims, and fingerprints "absent".
  Pending group creates in turn block the address in user creation, rename, user/group aliases
  and undelete. Update binds name, description and etag, shows a before/after diff and uses a
  lighter impact checkbox. Email rename, description clearing, group settings and delete are out
  of scope.
- Ambiguous outcomes stay `unknown` and are reconciled read-only (by address for create, by
  immutable ID for update) or closed by a customer administrator via resolve-unknown;
  conflicting observations are left for manual follow-up. Because Google can take minutes to show
  a new group, an absent create stays unknown (address still claimed) and can only be closed as
  not applied via resolve-unknown at least 10 minutes after submission.
- Decision: group addresses are limited to verified primary/secondary domains; domain aliases
  are excluded until a group primary address on an alias domain is proven supported.
- Writes reuse `admin.directory.group` and the customer-administrator role of the existing group
  writes; no scope was added or broadened. Mock-tested only (backend, PostgreSQL
  constraints/concurrency, vitest, Playwright/axe); no live group write was performed.

## 2026-12-20 — DIR-003.7 guarded delete of one proven-empty Organizational Unit

- Added a guarded single-OU delete (`orgunits.delete` by immutable ID). Product rule: an OU can
  only be deleted when WGASuite proves it empty: zero direct users (exact paginated count), zero
  child OUs, zero ChromeOS devices and zero OU-scoped admin role assignments. A check that cannot
  run or is incomplete is `unverifiable` and blocks the delete; "could not check" never counts as
  empty. Evidence is gathered at preview and again right before the write and is part of the
  confirmation's state fingerprint.
- New optional DWD grant `admin.directory.device.chromeos.readonly` with its own scope set and the
  admin-gated `for_orgunit_delete_checks` factory; existing scope sets unchanged. Without the grant
  the device check is unverifiable and deletes stay blocked.
- Root and Workspace Guests are protected. Requires a customer administrator, a delegated subject
  with a customer-scoped super-admin role (stricter than other OU writes because list calls only
  show what the delegated admin can see), purpose-bound reauthentication, typed
  `DELETE OU <path>` and a single-use digest confirmation; exactly one no-retry delete. Unknown
  outcomes are reconciled read-only or via resolve-unknown. New table and Alembic revision
  `0034_orgunit_delete`.
- Mobile devices (follow their user), Chrome browsers, shared drives and directly applied settings
  are documented limitations; Google's own refusal (400/409/412) maps to a structured failure.
- Review follow-ups: the ChromeOS filter uses the immutable OU ID (`id:<id>`), never the path;
  users returned for the OU but not attributable to it make the user check unverifiable; reconcile
  and resolve-unknown re-verify the Google customer and the super-admin role before closing a row.
- Mock-tested only (backend, PostgreSQL constraints/concurrency, vitest, Playwright/axe). Live
  acceptance with a mandatory ChromeOS positive control is pending (`docs/DIR-0037_RECOVERY.md`).

## 2026-12-20 — DIR-001.4 read-only user security panel

- Added an on-demand **Security** section to the exact user detail: 2-Step Verification
  enrollment/enforcement, connected OAuth apps (name, client ID, type, expandable scopes), app
  passwords (name, created, last used) and the number of available backup verification codes.
  New endpoint `POST .../google-workspace/users/security` (customer administrator, same as the
  user profile; `no-store`).
- 2SV comes from the existing read-only `users.get` (field allowlist extended with
  `isEnrolledIn2Sv,isEnforcedIn2Sv`), which also verifies immutable ID and customer. Tokens, ASPs
  and backup codes need `admin.directory.user.security`; Google has no read-only variant, so it is
  isolated in its own scope set and a customer-admin-gated `for_user_security_reads` factory, and
  only `tokens.list`, `asps.list` and `verificationCodes.list` are called (one Directory batch,
  `num_retries=0`, explicit field masks). Dynamic and static tests guard against any write method.
- Decision: backup codes are secrets. They are requested with `fields=items(kind)` so Google does
  not send the values, and only counted; values are never returned, logged or audited (tested).
- Each section fails independently: a missing DWD grant, permission error, rate limit or malformed
  response shows "unavailable" with a reason instead of failing the panel. Audit metadata carries
  counts and section states only. Mock-tested (backend, vitest, Playwright/axe); no live read yet.
- Out of scope (follow-ups): revoke token, delete ASP, generate/invalidate backup codes, sign-out
  and turning off 2SV.

## 2026-12-19 — LIC-001.2 guarded single-user license assign, reassign and remove

- Added guarded assign (`licenseAssignments.insert`), reassign within one product (`patch` with the
  new `skuId`) and remove (`delete`) for one user by immutable ID, limited to a reviewed subset of
  per-user SKUs. One no-retry write per digest-only, single-use, five-minute confirmation bound to
  customer, connector ID and revision, bearer session, target, product/SKU(s) and a fingerprint of
  the user's assignments for the product; new table and Alembic revision `0033_license_changes`.
- Remove and reassign require an SKU-bound WGASuite reauthentication grant and a typed
  confirmation, and protect administrators. Seat shortages are reported explicitly
  (`license_seats_unavailable`); ambiguous outcomes stay `unknown` and are only reconciled
  read-only or closed by a customer administrator via resolve-unknown.
- Writes use a new customer-admin-gated `for_licensing_writes` factory; reads keep
  `for_licensing_reads`. Role: customer administrator, as for other Directory user writes.
- Mock-tested only (backend, PostgreSQL constraints/concurrency, vitest, Playwright/axe). No live
  license write was performed; live acceptance is planned on a dedicated synthetic test user only.

## 2026-12-19 — DIR-003.6 follow-up: admin-coverage change in the user OU move preview

- The guarded single-user OU move preview now shows which OU-scoped admin role assignments gain,
  lose or keep scope over the user (current OU chain versus destination chain), with role name,
  assignee type/ID and scope path, plus the customer-wide count. It reuses the DIR-003.6 hierarchy
  and role-inventory reads with existing read-only scopes; no new scope.
- Decision: the coverage is informational and **not** part of the confirmation bindings. Role
  assignments change independently of WGASuite and are not written by the move; binding them would
  only let unrelated role churn or a failing role read block a move. Any failure of the read
  (missing role-management scope, Google error) yields "Admin coverage unavailable" with the error
  code; the preview and confirmation still work.
- Audit metadata carries counts and status only; the response stays `no-store`. Mock-tested
  (backend unit and endpoint tests, vitest, Playwright axe); live check pending.

## 2026-12-19 — Faster per-user license lookup (LIC-001.1 follow-up)

- The per-user lookup now sends its `licenseAssignments.get` calls as License Manager batch
  requests in two phases (first SKU per product, then the remaining SKUs of available products):
  2 HTTP round trips instead of 70 for the full catalogue. Quota use, budgets, customer
  verification, assignment verification, audit and response shape are unchanged.
- Per-item 429/5xx/timeouts now leave only that SKU unchecked (explicit incomplete state) instead
  of failing the whole lookup; scope, API-enablement and unknown errors still fail closed. Nothing
  is retried. A thread pool and customer-wide listing were rejected (see
  `docs/LIC-001_LICENSING.md`). Mock-tested, including the real googleapiclient batch path against
  an offline HTTP stub; live timing still to be confirmed.

## 2026-12-19 — Unique token id for access tokens

- Access tokens now carry a random `jti`. Previously two logins of the same user within the same
  second produced identical tokens and therefore the same session binding, so parallel sessions
  could share high-impact reauthentication grants and guarded-mutation confirmations.
- Decoding requires a `jti`. With an 8-hour token lifetime, tokens issued before this change are
  simply rejected and users log in again; no transition window. There is still no server-side
  logout/revocation list; a future one can key on `jti`.

## 2026-12-19 — Live read-only acceptance of LIC-001.1 and DIR-003.6

- The owner added `https://www.googleapis.com/auth/apps.licensing` to the DWD client and enabled the
  Enterprise License Manager API. The license summary (2 Business Starter assignments, 20 catalogued
  products readable) matched Admin console billing; a per-user lookup matched the user's license.
  The per-user lookup is slow (~30–40 s, one `get` per SKU); speeding it up is a follow-up.
- OU occupancy for `/` (2 direct and subtree users, 3 child OUs) and `/WGASuite-Create-QA` (empty)
  matched the Admin Console user list across all OUs. OU-scoped admin coverage reported none, with
  2 customer-wide assignments; the Admin Console roles page could not be read automatically, so this
  part was not independently cross-checked.
- Parity rows for the licensing reads and `directory.usercountsbyorgunit.list` are marked live
  verified. No writes were issued.

## 2026-12-19 — LIC-001.1 read-only license inventory

- Added a tenant license summary (per catalogued product/SKU assignment counts via
  `licenseAssignments.listForProduct`) and a per-user license lookup (`licenseAssignments.get` per
  catalogued SKU, user resolved by immutable ID), a Directory › Licenses page and an on-demand
  Licenses section on the user detail view. Nothing is persisted; audits carry aggregates only.
- The Enterprise License Manager API only offers `https://www.googleapis.com/auth/apps.licensing`,
  which also permits writes. It is isolated in its own scope set and read-only client factory;
  WGASuite issues only read calls with `num_retries=0`.
- Products the tenant lacks (400/403/404) are reported as not available; page, request and time
  budgets yield an explicit incomplete state. The 70-SKU catalogue comes from Google's public
  Product and SKU IDs page (retrieved 2026-12-19) and is not yet confirmed live.
- Mock-tested only. Live acceptance needs the owner to add `apps.licensing` to the DWD client and
  enable the Enterprise License Manager API. LIC-001.2 (guarded single-user assign/reassign/remove)
  is designed in `docs/LIC-001_LICENSING.md`; no real license may be removed without explicit owner
  authorization.

## 2026-12-19 — DIR-003.6 OU occupancy and admin-coverage impact (read-only)

- Added an on-demand, read-only occupancy read for one selected OU: direct and subtree user counts,
  child and descendant OU counts, and OU-scoped admin role assignments on the OU and its ancestors
  (customer-wide and descendant-scoped assignments are counted). It composes `orgunits.list`,
  bounded no-retry `users.list` pages with an always-quoted `orgUnitPath` query, and
  `roles.list`/`roleAssignments.list`, using only the existing read-only OU, user and
  role-management scopes; no new DWD grant.
- Counts beyond the 20 x 500-user budget are an explicit `incomplete` lower bound. Counts and IDs
  only: no user list is returned or persisted; the response is `no-store` and the audit event
  carries counts and statuses only. A failed role-management read degrades admin coverage to
  `unavailable` without hiding the user counts; tenant-context failures still fail closed.
- Evidence is mocked (backend service/route tests incl. cross-tenant denial, vitest, Playwright
  with axe). Live read-only acceptance against the QA OUs is owner-run and still pending. The
  admin-coverage change in the user OU move preview remains a follow-up.

## 2026-12-19 — DIR-003.4 closure: OU descriptions cannot be cleared in Google

- Owner-run check in the Google Admin Console on `/WGASuite-Create-QA`: saving an empty
  description leaves the existing value unchanged, while a non-empty edit (one character removed)
  is applied. Google therefore does not support clearing an OU description through the Admin
  Console either, consistent with the two earlier API attempts (`""` and `null`) that left the value
  unchanged.
- The owner accepted the resulting non-empty description `WGASuite DIR-003.4 live acceptance` as the
  new baseline of the QA OU; no further write is needed. WGASuite refuses empty descriptions at
  preview since DIR-003.5 (#85). DIR-003.4 is closed: non-empty description editing is live
  verified, clearing is documented as unsupported by Google.

## 2026-12-15 — DIR-001.3 secret-safe password lifecycle

- Added separate guarded workflows for a standard-user Google password reset and an independent
  `changePasswordAtNextLogin` update, with immutable target identity, protected-account checks and
  operation-specific delegated administrator privileges.
- Added exact-session recent reauthentication, connector-revision binding, fixed reason categories,
  digest-only single-use confirmations and one allowlisted `users.update` call with zero retries.
  Password material is accepted only at reset execution and is absent from previews, persistence,
  audit and error responses.
- Ambiguous reset results remain explicitly unknown because Directory reads cannot verify a
  password. The workflow never retries or authenticates as the target and supports only an
  operator acknowledgement that does not claim success. Automated and browser acceptance use
  mocked Google writes; no live password reset or next-login mutation is claimed.

## 2026-11-22 — DIR-003.4 description clearing correction

- Live acceptance verified one guarded nonempty OU description update, but the separately
  authorized restoration sent JSON `{"description": ""}` and Google returned the original
  description unchanged. WGASuite correctly kept the consumed confirmation `unknown`, made no
  retry and limited follow-up to bounded read-only reconciliation.
- Corrected the description-only PATCH so the already-normalized clearing value is preserved as
  Python `None`, which google-api-python-client serializes as JSON
  `{"description": null}`. The public required-string request, tenant and immutable-identity
  checks, protected OUs, confirmation contract, zero retries, audit redaction and reconciliation
  behavior are unchanged.
- Added regression coverage for exact null serialization, required request validation, unchanged
  Google responses, failed/unknown error classes, one-write enforcement and sanitized ambiguous
  audits. JSON-null clearing remains mocked and is not live-verified; DIR-003.4 stays open and a
  new read-only preflight plus separate authorization are required before another restoration.

## 2026-11-13 — DIR-003.4 guarded Organizational Unit description editing

- Added a tenant-scoped, description-only OU patch workflow using immutable target identity,
  current-description stale-state detection, protected root/Workspace Guests paths and the broad
  operation-scoped OU grant.
- Reused the shared mutation-safety kernel for five-minute digest-only confirmations, atomic
  single-use consumption, one `orgunits.patch` with only `description` and zero retries, plus
  bounded read-only reconciliation for ambiguous outcomes.
- Added a responsive, keyboard-operable details dialog, migration `0018`, sanitized audit events
  and backend/frontend regression coverage. Automated tests use fakes; live update and separate
  restoration acceptance remain required before this partial capability may be marked verified.

## 2026-11-12 — DIR-003.3 live Organizational Unit creation acceptance

- Independently verified one guarded creation of an authorized empty child OU beneath the tenant
  root, using the broad operation-scoped Directory OU grant only after separate operator approval.
- Confirmed one Google `orgunits.insert`, zero automatic retries, an atomically consumed single-use
  confirmation, successful sanitized audit evidence and an identifier-only read-back of the new OU.
- Confirmed the new OU had no direct users, the three pre-existing OUs and existing users remained
  in place, credentials were unchanged and the connector, application and database stayed healthy.
  Effective inherited policy behavior was not independently evaluated. Parity is now
  `verified/partial`; bulk and CSV creation remain unsupported.

## 2026-11-07 — DIR-003.2 live Organizational Unit move acceptance

- Independently verified one guarded move of an authorized noncritical account from the root to
  an ordinary test OU and a separately authorized restoration to the original root placement.
- Confirmed one Google write per approved operation, zero automatic retries, single-use
  confirmations, successful audit evidence, and read-only reconciliation of the user path and
  destination direct-user count after each write.
- Confirmed that the account state and credential files remained intact and that the temporary
  test OU was left in place. Parity is now `verified/partial`; bulk selectors, CSV execution and
  effective OU-policy comparison remain outside the implemented workflow.

## 2026-10-31 — DIR-003.2 guarded user Organizational Unit moves

- Added a tenant-scoped single-user OU relocation flow using immutable Google user and OU IDs,
  target revalidation, one-time confirmations, exact one-write execution and bounded read-only
  reconciliation for ambiguous results.
- Extended the user detail interface with a responsive, keyboard-operable destination picker,
  explicit source/destination preview, policy-impact warning and post-success refresh.
- Added additive confirmation persistence in migration `0016`; automated tests use fakes. Live
  move-and-restoration acceptance was subsequently completed on 2026-11-07.

## 2026-10-30 — DIR-003.1 read-only Organizational Units

- Added customer-verified `orgunits.list(type=allIncludingParent)` and identifier-only
  `orgunits.get` endpoints using the dedicated `admin.directory.orgunit.readonly` DWD scope.
- Normalized unordered Google results into a stable hierarchy and failed closed on duplicate,
  orphaned, inconsistent or cyclic structures without persisting or caching OU data.
- Added an accessible responsive tree/detail interface, explicit read-only limitations, DWD setup
  guidance, stale-response protection and mocked backend/frontend edge-case coverage.
- Live tenant acceptance confirmed delegated token acquisition, the current hierarchy of one root
  and one immediate child, identifier-only detail lookup and responsive UI; no deeper nesting was
  present to verify. The raw Google response matched WGASuite normalization, but no Google Admin
  Console visual comparison was performed. Parity is now `verified/partial`. No Workspace mutation,
  database schema change or credential modification was performed.

## 2026-10-29 — ARCH-002 standardized mutation safety controls

- Consolidated confirmation issuance/digests/expiry, expiry-aware atomic consumption, outcome
  classification, bounded read-only reconciliation timing and mutation-audit metadata validation
  into a shared safety kernel used by Gmail delegates, Groups membership and user status.
- Preserved each operation's tenant validation, canonical identity checks, eligibility rules and
  least-privilege Google scopes; endpoint contracts and database schema remain unchanged.
- Added same-tick frontend mutation locks and regression coverage for concurrency, expiry races,
  stale group state, rate limits, upstream ambiguity and audit secret rejection. All Google writes
  remain mocked; ARCH-002 performed no live tenant mutation.

## 2026-10-18 — QA-CLEANUP-001 guarded synthetic cleanup

- Added a short-lived Phase A review plan bound to the exact PostgreSQL cluster/database, Alembic
  revision, selected UUID graph, row identities, counts and retained audit contents.
- Added an offline-only Phase B executor requiring checksum-verified private artifacts, a complete
  database/credential recovery attestation, separately supplied human approval, exact UUID
  repetitions and a full-digest typed confirmation.
- Made execution serializable and one-time, with advisory/row locks, a fresh strict analysis,
  exact post-delete and audit-detachment checks, rollback on drift and a durable aggregate audit
  marker. Uncertain commits are never retried and have a read-only reconciliation command.
- Exercised committed deletion only in a random disposable PostgreSQL project, including restore,
  drift, concurrency, replay, audit retention and unrelated-customer checks. No normal WGASuite
  database records or Google credential volume are used by that harness.

## 2026-10-17 — QA-FIX-001 isolated API smoke data

- Replaced the live-stack API smoke target with a random, disposable Compose project whose
  PostgreSQL service is not published and whose backend has no real Google credential mounts.
- Added fail-closed direct-run guards and guaranteed project-scoped cleanup so fixture records never
  enter the normal WGASuite database and the running development stack is preserved.
- Strengthened legacy smoke-record analysis with correlated script fingerprints, complete dependent
  graphs, credential/membership/confirmation checks and cross-tenant relationship blockers.
- Added an ignored, permission-restricted exact-UUID manifest plus safe aggregate checksum output.
  Audit rows are explicitly retained and distinguished from future deletion candidates.
- Added sentinel-guarded cascade validation for isolated restored backups. Candidate deletion is
  exercised only inside an unconditionally rolled-back transaction; no committed cleanup mode was
  introduced.

## 2026-10-14 — GW-005 safe user suspension and reactivation

- Added customer-admin-only suspension and reactivation to the central user detail, using canonical
  Directory identity, immutable Google user IDs and opaque Google customer ownership checks.
- Isolated the new `admin.directory.user` write scope from all read-only clients and limited writes
  to one `users.update` payload containing only the `suspended` property with no automatic retry.
- Protected administrator, configured DWD, identifiable self, service, archived/deleted and
  already-target-state accounts; reactivation fails closed unless Google reports an `ADMIN`
  suspension reason.
- Added five-minute hashed, actor/tenant/connector/user/action/state-bound confirmations with atomic
  consumption, separate audit outcomes and bounded read-only reconciliation after ambiguous writes.
- Integrated responsive preview/confirmation, explicit unknown-state checking and safe DWD setup
  guidance. All automated writes are mocked; no live Google user was suspended or reactivated.

## 2026-10-13 — GW-004 central user detail and direct group memberships

- Extended the existing exact user detail with Directory admin flags/timestamps and bounded,
  read-only reverse group membership pages while preserving Gmail delegation behavior.
- Resolved aliases to canonical immutable users, verified every `groups.list(userKey)` candidate
  through the trusted customer boundary, and used `members.get` to establish only direct
  MEMBER/MANAGER/OWNER roles.
- Added opaque pagination, strict operation budgets, safe external/indirect filtering, tenant-safe
  auditing, responsive table containment and navigation into the existing Groups detail tool.
- Reused only existing Directory user/group read-only scopes; no Google mutation or persistent
  profile/membership copy was added.

## 2026-10-13 — GW-003 read-only Google Workspace user directory

- Added a customer-ID-scoped `users.list` service with bounded Google-backed search and filters,
  supported sorting, opaque pagination, strict result tenant validation and no automatic retries.
- Added a responsive Directory-first users interface with explicit loading, empty and safe error
  states; selecting a canonical result reuses the existing exact lookup and related detail tools.
- Reused only `admin.directory.user.readonly`, persisted no profiles, queries or page tokens, and
  kept audit metadata limited to safe filter categories and result counts. No user mutation was
  introduced.

## 2026-10-11 — CORE-003 Google Groups membership management

- Added customer-ID-scoped `groups.list` discovery, verified `groups.get` details and paginated
  direct-only `members.list` results across multi-domain tenants.
- Added separate `admin.directory.group.readonly` and `admin.directory.group.member` clients, with
  canonical internal-user validation and no automated DWD changes.
- Added one-time add/remove confirmations, MEMBER-only creation, owner/nested/external protections,
  no mutation retries, and bounded read-only reconciliation after ambiguous outcomes.
- Added a responsive Groups administration tab with group/member pagination, read-only operator
  mode, explicit limitations, organization-switch stale-response protection and safe error states.
- Mocked every group membership mutation in tests. No live tenant membership was changed.

## 2026-10-11 — CORE-FIX-002 safe Gmail mutation reconciliation

- Preserved the 20-second Gmail mutation timeout and `num_retries=0`; ambiguous create/delete
  responses now retain an explicit unknown state instead of implying definitive failure.
- Added actor, tenant, operation and canonical-identity-bound reconciliation endpoints that perform
  only bounded `delegates.list` polling and can never resubmit the original mutation.
- Distinguished direct success, state verified after ambiguity, unknown outcome and definitive
  failure in the responsive UI, including automatic reconciliation and a manual **Check status**.
- Added safe correlation IDs and separate mutation/reconciliation audit events without storing raw
  confirmation tokens or Google responses.

## 2026-10-10 — CORE-002 Gmail mailbox delegation management

- Added Gmail delegate list/create/remove services with canonical Directory resolution, Google
  customer identity comparison, and mailbox-owner DWD impersonation through a restricted client
  factory.
- Kept list and mutation scopes separate (`gmail.settings.basic` and
  `gmail.settings.sharing`), preserved the Directory scope, and added distinct onboarding status
  and copyable authorization guidance.
- Added five-minute, actor/tenant/operation-bound confirmations with atomic one-time consumption,
  pre-write revalidation, no automatic mutation retries, and sanitized success/failure auditing.
- Integrated responsive mailbox delegate listing, alias validation, grant/revoke confirmation,
  stale-response protection, propagation guidance and actionable configuration/error states into
  the existing user lookup.
- Mock-tested all write behavior. No real Google tenant delegate creation or deletion was performed
  without separate human approval.

## 2026-10-10 — UX-001 Workspace administration interface cleanup

- Refocused standard navigation on Dashboard, Customer Context, Organizations, Google Workspace
  and authorized Platform Admin access; preserved mock assessment code behind a development-only,
  production-disabled flag.
- Replaced the always-visible connected wizard with a compact persisted status and an explicit
  **Manage connection** disclosure while keeping unconfigured setup and failure inspection clear.
- Promoted the existing real User & Alias Lookup into a wide, three-column read-only administration
  surface with responsive stacking and tenant-switch stale-result protection.
- Replaced mock risk and finding metrics on the Dashboard with active customer/organization,
  connector state, truthful **Not assessed** messaging and a direct User Lookup action.
- Added an aggregate-only, transaction-read-only smoke-record inventory and documented a separate,
  approval-gated cleanup procedure. No database or credential data was deleted.

## 2026-10-10 — CORE-001 real Google Workspace user and alias lookup

- Added an administrator-only, organization-scoped exact Directory `users.get` workflow that
  resolves primary emails, editable aliases, and non-editable aliases across verified domains.
- Reused the existing credential provider, delegated client factory, bounded timeout, and sole
  `admin.directory.user.readonly` scope with a minimal partial response and no automatic retries.
- Added typed, minimal account results, distinct sanitized not-found/permission/quota/network
  errors, and audit events that omit searched addresses and returned profiles.
- Added an integrated responsive lookup panel with validation, Enter submission, clear behavior,
  explicit mailbox semantics, and stale-request protection across searches and tenant switches.
- Kept user profiles out of PostgreSQL and kept Group lookup, Gmail delegation, user mutation,
  bulk inventory, and security scans outside this delivery.

## 2026-10-09 — GW-002 connection wizard and secure credential lifecycle

- Added a five-step, resumable setup wizard for Google Cloud preparation, credential selection,
  Domain-Wide Delegation, delegated administrator configuration, and the existing real test.
- Added customer-admin-only JSON credential import with strict validation, safe metadata exposure,
  tenant-partitioned atomic storage, connection-state invalidation, and secret-safe auditing.
- Preserved the operator-provisioned read-only file provider as an alternative wizard path.
- Added a backend-only persistent Docker volume and an unprivileged backend runtime, plus recovery,
  rotation, troubleshooting, and live-verification guidance.
- Added frontend component testing to both CI pipelines while retaining the read-only Directory API
  scope and keeping broader scans and administration mock-only or unimplemented.

## 2026-10-09 — GW-002 real Google Workspace connection test

- Replaced the placeholder connector test with one Admin SDK Directory API `users.get` probe for
  the delegated administrator, using only `admin.directory.user.readonly`, a partial response, a
  bounded timeout, and no automatic retries.
- Persisted sanitized success/failure state and machine-readable errors. Configuration revisions
  and test generations prevent changed configuration or older concurrent tests from being
  overwritten by stale results.
- Made connector status server-owned, invalidated prior verification when authentication-critical
  metadata changes, and audited every authorized test outcome without credential references,
  profiles, tokens, or raw Google bodies.
- Updated the connector UI for testing, persisted timestamps and errors, plus setup,
  troubleshooting, and live-verification documentation.
- Kept user search, Gmail delegate management, and all broader Google administration out of scope.
  Automated tests mock Google access; live tenant verification requires separately supplied secure
  credentials and DWD authorization.

## 2026-09-24 — GW-001 Google Workspace connector foundation

- Added an organization-partitioned, read-only file credential provider and a provider abstraction
  for future secret backends. Connector rows store only provider/reference metadata.
- Added supported Google service-account credential construction, explicit scope normalization,
  Domain-Wide Delegation and an uncached generic discovery-client factory.
- Reused customer connector-operation authorization before credential resolution and added typed,
  secret-safe Google authentication and API errors.
- Added reversible migration `0010_google_credentials`, secret-free configuration audit metadata,
  Docker secret-directory mounting guidance and comprehensive isolation/regression tests.
- Kept connection testing, account search and Gmail delegate operations out of scope; GW-002 is the
  next connector task.

## 2026-09-20 — v0.2 product strategy

- Competitive and product-gap research was promoted into a concise public product strategy without
  copying time-sensitive competitor statistics into the repository.
- Direct official Google APIs were selected as the primary integration architecture. GAM remains a
  respected coverage benchmark; it is not the WGASuite execution engine or part of the `v0.2.0`
  roadmap. An isolated optional adapter may be reconsidered for long-tail workflows later.
- The first integration vertical was defined as read-only Google Workspace user inventory with
  search, detail and related group membership context. Guarded suspend/restore follows only after
  the read path and its security boundaries are proven.
- The `v0.2.0` roadmap was focused on eight dependency-ordered deliverables: production identity,
  secure connector credentials, connector validation, a direct Directory API foundation, user
  inventory, group membership context, guarded suspend/restore and selected evidence-based checks.
- README positioning remains explicit that `v0.1.0` is early, mock-only for Google Workspace and
  not production-ready. Architecture and original PRD documentation now link to the strategy as
  the source of truth for future integration direction.
- This documentation-only change was validated with Markdown link checks, terminology and claim
  review, `git diff --check`, and repository status checks. No application code, dependencies,
  database schema or migrations changed.

Next step: implement the roadmap through separately reviewed vertical slices, beginning with the
production identity and secure connector trust boundaries rather than Google administration code.

## 2026-09-19 — Private GitHub staging and public-release hardening

- The validated open-source release candidate was staged in a private GitHub repository while the
  existing GitLab remote and history were preserved.
- GitHub community files, CI, repository metadata, dependency security features and Apache-2.0
  license detection were verified. CI retained separate `Backend checks` and `Frontend checks`.
- Docker development ports for PostgreSQL, the API and the frontend were restricted to
  `127.0.0.1`; internal Compose service networking remained available.
- Repository guidance was separated by audience: `CONTRIBUTING.md` covers the human contribution
  workflow, `AGENTS.md` contains coding-agent guidance and `docs/DEVELOPMENT_RULES.md` contains
  durable technical constraints.
- Deprecated Node.js 20 GitHub Actions were upgraded to supported releases without changing job
  names, workflow permissions or validation behavior.
- Backend dependency intent remains in the top-level requirements files, while separate generated
  Python 3.12 production and development constraint locks make Docker, CI and contributor installs
  reproducible without introducing a new package manager.
- A final public-source review corrected stale portal-status documentation and found no release
  blocker in tracked source, repository metadata, licensing or the focused source-security review.
- The release-hardening validation completed with 99 backend tests, Ruff, Python compilation,
  frontend lint/build, zero npm audit findings, Docker smoke testing and clean Gitleaks and
  TruffleHog scans.

The staging repository remained private. Branch protection and private vulnerability reporting
were left as explicit repository-administration steps for the eventual public launch.

## 2026-09-18 — WGASuite open-source release preparation

### Final product identity

- The final public product name became WGASuite, with the description "Open-source administration
  and security for Google Workspace."
- AdminDeck is retained only as historical context and in the one-time browser-storage migration
  key `admindeck.authToken:v1` used to move existing local sessions to `wgasuite.authToken`.
- DREAD terminology remains in scoring, reports, schemas, API fields and database identifiers
  because it names the risk methodology and preserves compatibility.
- The internal PostgreSQL database and user name `dread` were also retained to avoid breaking
  existing development databases and migration history.

### Open-source repository foundation

- `README.md`, `CONTRIBUTING.md`, `SECURITY.md`, issue forms, a pull-request template and GitHub
  Actions CI were added and aligned with the project's early-development status.
- Documentation distinguishes implemented assessment and administration foundations from mock-only
  Google Workspace checks and planned real integrations.
- The standard Apache License 2.0 text was added as `LICENSE`; no copyright holder was invented.
- Frontend installs use `package-lock.json` and `npm ci`. A focused lockfile refresh remediated six
  development-tooling audit findings through compatible transitive updates, leaving both full and
  production npm audits at zero findings without a major upgrade.

### Credential and authentication hardening

- Built-in frontend login credentials and visible demo credential instructions were removed.
- PostgreSQL, token-signing and development-admin secrets became explicit environment
  configuration. Docker Compose fails closed when required secrets are absent.
- Backend settings use secret-aware types, validate signing-key strength and construct the Compose
  database URL from separately supplied PostgreSQL fields without duplicating the password.
- Development-admin creation is an explicit, idempotent setup operation. Passwords are hashed
  before persistence, are never returned through the API and are not logged.
- Smoke testing reuses the configured development account without printing its password.
- Fixed credentials remain only in isolated automated test fixtures.

### Legacy credential remediation

- Historical migration `0003_auth_foundation.py` remains unchanged as part of the immutable
  migration record.
- Migration `0009_public_auth_cleanup.py` detects the historical seeded account only when its
  stored password hash still matches the legacy seed. It then deactivates the account and replaces
  the hash with a non-verifiable marker.
- An account whose password was already rotated is left unchanged. Downgrade does not restore the
  unsafe credential.
- Tests covered a fresh migration chain, an existing installation at `0008` with the old seed and
  an installation where the credential had already been rotated.

### Release validation

- The release candidate passed 99 backend tests, Ruff, Python compilation, Alembic head checks,
  frontend lint/build and both npm audits.
- Docker startup, PostgreSQL health, migrations, development-admin setup and the complete API smoke
  flow passed.
- Gitleaks found no secrets in the reachable Git history or tracked source. TruffleHog found no
  verified or unverified secrets in the source snapshot.
- `.env`, virtual environments, dependency directories, build output, caches and generated scan
  reports remained untracked.

## 2026-06-21 — Tenant isolation, auditability and platform operations

### Customer memberships and roles

- Migration `0007_customer_memberships.py` introduced customer memberships, customer roles and
  active/inactive membership state.
- Platform roles became `platform_admin` and `platform_support`; customer roles became
  `customer_admin`, `customer_user` and `customer_viewer`.
- Platform administrators received membership-management endpoints, while `/auth/me` began
  returning the current user's memberships.

### Customer data scoping

- Central authorization helpers enforce active memberships and customer read, write, admin and
  connector-operation access.
- Customer, organization, assessment, report, asset, finding, connector and scan-run endpoints were
  scoped according to the role model.
- Platform support is read-only apart from the explicitly permitted connector test operation;
  customer viewers are read-only and inactive memberships grant no access.
- Dedicated tests cover cross-customer isolation and role boundaries.

### Audit log foundation

- Migration `0008_audit_events.py` added structured audit events for actor, customer, action,
  object, outcome, reason, metadata and timestamp.
- Audit metadata is sanitized before persistence to remove sensitive fields such as passwords,
  tokens, secrets, private keys and API keys.
- Platform roles and customer administrators can read the audit records permitted by their scope.
  Relevant support reads, report views and connector operations generate audit events.

### Platform Admin overview

- A read-only overview was added for `platform_admin` and `platform_support`, with totals, customer
  summaries, connector status, recent scan runs and recent audit events.
- The overview does not expose connector secrets, permit customer impersonation or introduce
  administrative writes.
- The implementation brought the backend suite to 99 tests and extended the API smoke flow to
  verify the platform overview.

## 2026-06-20 — Authentication, customer administration and mock Workspace foundations

### Authentication and customer administration

- Migration `0003_auth_foundation.py` added the initial user/authentication foundation and protected
  API routes. This development authentication model was never presented as production identity
  management.
- Migration `0004_customer_admin_foundation.py` added customer administration and customer-linked
  organizations while preserving the assessment workflow.
- Subsequent public-security work remediated the historical development credential through the new
  `0009` migration rather than rewriting `0003`.

### Mock Google Workspace workflow

- Migration `0005_mock_google_workspace_scan.py` introduced scan runs and a mock scanner that
  creates fictional findings from an in-repository check catalog.
- The catalog grew to seven security checks with implementation status and remediation guidance.
- Migration `0006_connector_config.py` added metadata-only Google Workspace connector records and
  protected CRUD/test endpoints.
- Connector testing deliberately returns `not_implemented`. No Google API, OAuth flow, token,
  private key or service-account JSON is used or stored.

### Application navigation and portal direction

- The frontend evolved from a single workspace into Dashboard, Customer context, Organizations,
  Assessment workspace, Google Workspace and Reports sections.
- Portal and role design documented the intended separation between customer users and platform
  administration, including least-privilege access and support audit requirements.
- The dashboard and connector workflow were clarified so mock data and planned real integrations
  cannot be mistaken for production Google Workspace access.

## 2026-06-19 — Initial application foundation

### Architecture and data model

- The initial stack used FastAPI, SQLAlchemy, Alembic and PostgreSQL for the backend, with React,
  TypeScript and Vite for the frontend.
- Migration `0001_initial_schema.py` established the first schema. Migration
  `0002_backend_core_crud.py` added the core customer, organization, assessment, asset, finding and
  DREAD score workflow.
- DREAD scoring validates five dimensions from 0 through 10, calculates the average score and maps
  it to a risk level.
- A browser-printable assessment report was added with assets, findings, DREAD dimensions, totals
  and risk levels.

### Development and frontend foundations

- Docker Compose, environment validation, Alembic migration commands and an API smoke script were
  established for local development.
- The frontend gained the initial dashboard, responsive navigation, customer/assessment workflow,
  finding entry and reporting interface.
- Project documentation established the architecture, product requirements, roadmap and durable
  development rules.

## Continuing constraints

- WGASuite remains an early-development, pre-production project.
- Real Google Workspace API access and production identity management are not implemented.
- Historical Alembic migrations are immutable; compatibility or security corrections require new
  migrations.
- Customer scoping, least privilege, auditability and secret-free source control remain mandatory
  design constraints.
