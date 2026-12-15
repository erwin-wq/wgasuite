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
- Next action: run full suites, disposable PostgreSQL concurrency/migration validation, audits,
  isolated smoke and complete Chrome release QA before publication.
