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
- Migration: additive revision `0029_group_alias_lifecycle` (down revision
  `0028_user_password_lifecycle`) creates `google_workspace_group_alias_confirmations`; downgrade
  refuses to drop a non-empty table. Renumber if a parallel branch takes `0029` first.
- Shared code: address-normalization, eligible-domain and deleted-user checks were extracted to
  `google_workspace_address_claims.py`; user aliases delegate to it without behavior change.
- Validation: `make backend-checks` passed (816 passed, 14 opt-in PostgreSQL skips, 709-capability
  parity valid); 14 PostgreSQL-only tests passed against disposable PostgreSQL 16; revision 0029
  passed `upgrade head -> downgrade -1 -> upgrade head` on a fresh disposable database. ESLint,
  TypeScript, 276 frontend unit tests and the production build passed; Playwright passed 76 tests
  with 20 intentional skips, including axe checks on the group alias panel and dialog.
- Known limits: user creation, rename and user-alias previews do not yet check pending group
  alias claims (Google conflict responses remain authoritative); synthetic cleanup tooling does
  not cover the new table.
- Live boundary: mocked writes only; no Google Workspace write was performed or authorized.
- Next action: owner decision on the `admin.directory.group` delegation grant, merge after
  GW-007 with migration renumbering if needed, then complete DIR-002.1 in Asana.
