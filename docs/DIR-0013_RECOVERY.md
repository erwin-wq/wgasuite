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
- Next action: implement additive persistence, session-bound reauthentication, guarded backend
  services/routes and focused security tests.
