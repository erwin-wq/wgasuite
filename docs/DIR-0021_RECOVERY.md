# DIR-002.1 recovery checkpoint

- Branch: `feature/dir-0021-group-aliases`
- Baseline: `2cd082d` (Playwright dev-server port configurable)
- Asana: parent DIR-002 task `1218820278584110` (no separate DIR-002.1 subtask id recorded)
- Scope: list, add and remove email aliases of an existing Google Workspace group. Group create,
  update and delete and group member changes are out of scope.
- Contract: immutable group id target; customer-admin authorization; Directory customer must match
  the connector; alias domain must be a verified tenant domain; primary address, non-editable
  aliases, the 30-alias limit, existing users, user aliases, deleted users, other groups and
  pending local user/group claims are rejected before a token is issued. Previews are
  digest-only, five-minute, single-use confirmations bound to tenant, actor, exact bearer
  session, connector id and `connection_config_revision`, Google customer id, group id and the
  current alias state fingerprint.
- Execute: all local bindings (session, connector id, revision, customer) are re-validated before
  any Google call; Google state is re-read and compared with the fingerprint, then exactly one
  `groups.aliases.insert` or `groups.aliases.delete` request is sent with `num_retries=0` using
  only `admin.directory.group`. Ambiguous transport failures record `unknown` and expose
  read-only reconciliation.
- Scope decision: reads keep `admin.directory.group.readonly`; alias writes request the broader
  `admin.directory.group` scope alone. The tenant's domain-wide delegation grant must be
  extended by the owner before live use.
- Migration: additive revision `0030_group_alias_lifecycle` (down revision
  `0029_google_group_member_role` from GW-007.1) creates `google_workspace_group_alias_confirmations`;
  downgrade refuses to drop a non-empty table. Originally numbered `0029`; renumbered to `0030`
  after merging GW-007.1 (#78), which took `0029` first.
- Shared code: address-normalization, eligible-domain and deleted-user checks were extracted to
  `google_workspace_address_claims.py`; user aliases delegate to it without behavior change.
- Validation (after merging GW-007.1 and renumbering): `make backend-checks` passed (848 passed,
  16 opt-in PostgreSQL skips, 709-capability parity valid); 16 PostgreSQL-only tests passed against
  disposable PostgreSQL 16; on a fresh disposable database `upgrade head -> downgrade -1 -> upgrade
  head` and `downgrade 0028_user_password_lifecycle -> upgrade head` both passed across 0029 and
  0030 with a single head. ESLint, TypeScript, 282 frontend unit tests and the production build
  passed; Playwright passed 80 tests with 22 intentional skips, including axe checks on the group
  alias panel and dialog.
- Known limits: synthetic cleanup tooling does not cover the new table. (The earlier limit that
  user creation, rename and user-alias previews ignored group-alias claims was closed by the
  post-release fixes below.)
- Live boundary: mocked writes only; no Google Workspace write was performed or authorized.
- Next action: owner decision on the `admin.directory.group` delegation grant, merge (GW-007.1
  already merged and migration renumbered to 0030), then complete DIR-002.1 in Asana.

## Post-release fixes (branch `fix/group-mutation-hardening`, baseline `342fcbd`)

- Transient errors no longer burn a valid confirmation: during the pre-write checks only
  eligibility codes (quota, domain, address conflict, already exists, deleted-user conflict,
  state changed) mark it `rejected`; timeouts, network errors, 429 and 5xx re-raise and leave it
  `pending`, matching user aliases.
- No permanent lock: reconciliation authorizes first, is refused after the confirmation expires
  (`google_group_alias_reconciliation_expired`, 409) and concludes from a successful read — the
  approved state is `reconciled` (`observed_unattributed`); the opposite state at the end of the
  bounded window is `failed` (new status `observed_not_applied`). Transitions are conditional on
  the row still being `unknown`/`executing`, and an `executing` row is only concluded negatively
  once its write cannot still be running (since 2026-12-23: the kernel execution lease, ten
  minutes after consumption; before that five minutes, and a match closed it at once).
- Privileged escape: `POST /organizations/{id}/google-workspace/groups/aliases/resolve-unknown`
  with `{"correlation_id": ..., "typed_acknowledgement": "RESOLVE UNKNOWN"}`. Any customer
  administrator of the tenant can close an `unknown` (or stale `executing`) confirmation by its
  correlation id, without the original token, after one fresh read-only alias observation (a
  deleted group counts as "no aliases"). Nothing is resubmitted; audited as
  `google_workspace.group_alias.unknown_resolved`. There is no UI for it yet.
- Address claims both ways: user creation, primary-email rename and user-alias previews reject an
  address claimed by a pending or unresolved group-alias confirmation through the shared
  `group_alias_claim_exists` helper in `google_workspace_address_claims.py`.
- The deleted-user query escapes backslashes and `'` (`quote_directory_query_value`), so
  `o'brien@...` no longer produces a Google 400.
- Group-alias endpoints map fail-closed tenant states to 4xx (409 for lifecycle/identity/
  inactive) and `recovery_lockdown` to 503 instead of 502.
- Frontend: after an ambiguous execute the consumed preview and typed confirmation are cleared,
  the reconciliation outcome is shown as warning/info (not error), the inventory is reloaded and
  `onAliasesChanged()` runs; late results are dropped and a group/tenant switch clears `busy`.
- No migration (statuses and columns already existed).
