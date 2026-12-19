# DIR-001.3 recovery checkpoint

- Branch: `feature/dir-0013-password-lifecycle`
- Baseline: `c76267f92234763720467fa0b7c98d0e4e46f1dd`
- Asana task: `1221541628690622`
- Checkpoint A completed: clean baseline and healthy deployment at Alembic 0027; official Google
  User, users.update, authorization and administrator-role contracts reviewed; existing
  user-creation secret handling, shared user-mutation claims, protected-user policy and tenant
  removal reauthentication architecture inspected.
- Contract: separate password-reset and next-login-setting operations; fixed reason categories;
  immutable target; customer-admin authorization; protected-account and effective role checks;
  recent server-verified reauthentication bound to the exact bearer session, actor, tenant,
  target and operation; digest-only confirmation; one no-retry users.update request.
- Secret boundary: password material is accepted only at reset execution, is absent from previews,
  confirmation state, audit, logs and reconciliation, and is cleared from frontend state on every
  exit path. No reusable password hash or digest will be persisted.
- Unknown outcome: a password reset can never be verified from users.get or the next-login flag.
  Ambiguous resets remain unknown until an authorized operator records a non-success disposition;
  a later reset requires fresh reauthentication and confirmation.
- Live boundary: mocked and isolated writes only; no real password or next-login mutation is
  authorized.
- Checkpoint B completed locally: additive revision 0028; connector-revision and exact-session
  bound reauthentication grants; separate reset and next-login-setting routes; exact allowlisted
  no-retry `users.update` payloads; effective delegated-role validation; stale-state, expiry,
  replay and recovery-lockdown enforcement; non-inferable reset reconciliation; sanitized audit
  metadata; validation-error input redaction; lifecycle invalidation and credential-replacement
  coordination.
- Focused validation: Ruff and Python compilation passed; 77 surrounding backend mutation,
  lifecycle and replacement tests passed; the dedicated password suite contains 15 passing tests.
  Revision 0028 still requires disposable PostgreSQL upgrade/downgrade validation before release.
- Checkpoint C completed locally: User Detail reset and independent next-login dialogs; Web Crypto
  generation; deliberate reveal/copy; local reauthentication; no-store API calls; transient secret
  clearing; explicit unknown-outcome disposition; tenant/user-switch cancellation; responsive
  styling; documentation and partial parity mapping.
- Frontend focused validation: ESLint, TypeScript and production build passed; 32 related unit tests
  passed; the mocked password preview passed Chrome accessibility/responsive checks at 1440×1000,
  1280×800 and 390×844 without executing the reset endpoint. The fixture contains synthetic data
  only and no live Google write is authorized.
- Workstation transfer (2026-12-18): the branch was restored from the transfer bundle at
  `f318cd3`. The persistent development database was restored from the 2026-12-15 snapshot into a
  new empty volume and upgraded non-destructively from `0027` to `0028`; the five managed
  credential files were restored into a new volume and remain checksum-identical with 0700
  UID/GID 10001 ownership.
- Release-gate prerequisites merged to `main` first: vite 6.4.6 / semver 6.3.2 security update and
  the alias success-refresh fix (#73), and reduced-motion Playwright emulation for stable axe
  contrast checks (#74). `main` was merged into this branch without conflicts.
- Checkpoint D completed: Ruff, Python compilation and 770 backend tests passed (12 opt-in
  PostgreSQL skips); all 12 PostgreSQL-only tests passed against disposable PostgreSQL;
  deterministic 709-capability parity validation passed; revision `0028` passed
  `upgrade head -> downgrade -1 -> upgrade head` on a fresh disposable database and upgraded the
  restored database; the isolated API smoke environment passed and removed its resources.
  ESLint, TypeScript, 268 frontend unit tests, the production build and both npm audits (0
  vulnerabilities) passed. Full Chrome release QA passed 72 tests with 18 intentional skips in
  three consecutive runs across desktop 1440x1000, laptop 1280x800 and mobile 390x844.
- Live boundary: no Google Workspace write was performed or authorized.
- Next action: publish through the protected PR, then complete DIR-001.3 in Asana; keep DIR-001,
  GW-006, AUTH-001, HARD-001, MT-001 and the Administration release gate open.
- Post-release fixes (branch `fix/password-lifecycle-runtime`, from `342fcbd`): the password routes
  passed the sensitive-looking audit key `password_operation` to the fail-closed mutation metadata
  validator, so every password route returned HTTP 500 (on reset/change-required after the Google
  write). The key is now `operation`, and route-level tests cover success and failure of all six
  endpoints plus a static guard over every router `mutation_audit_metadata` key. Also fixed:
  orphaned `executing` password confirmations are moved to `unknown` and the reconcile finalize
  result is checked; password errors use the shared Directory HTTP mapping (429/503/504/409);
  reconcile/resolve-unknown failures are audited; all API error responses carry
  `Cache-Control: no-store`; profile/rename reconcile is scoped to its own operations; the
  password preview keeps the session on a 401 reauthentication response; and the typed
  confirmation is cleared whenever a preview is discarded or replaced. No migration; mocks only.
  The reported `release-gate.spec.ts:152` timeout (one occurrence, default port 4174 in the shared
  checkout during a concurrent isolated Docker smoke build) did not reproduce in repeated desktop
  runs under CPU stress, randomized API latency, 20x browser CPU throttling or a cold Vite cache;
  the spec was left unchanged rather than adding speculative waits.
