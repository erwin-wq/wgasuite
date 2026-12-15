# DIR-001.2 recovery checkpoint

- Branch: `feature/dir-0012-user-alias-lifecycle`
- Baseline: `f9bc9b0187624e2fdb6dc036127495293404207a`
- Asana task: `1221501287232710`
- Backend checkpoint: `b547f83` (`feat: add guarded user alias backend`).
- Frontend checkpoint: `fe59471` (`feat: add guarded user alias management UI`).
- Documentation checkpoint: `90a3501` (`docs: record user alias lifecycle safeguards`).
- Release-coverage checkpoint: `f00bead` (`test: complete user alias release coverage`).
- Completed: baseline and official API review; confirmation-table extension; authoritative alias
  inventory; guarded add/remove service; immutable-ID targeting; verified-domain, protected-user,
  collision, deleted-user, quota, state-fingerprint, atomic confirmation, no-retry and bounded
  reconciliation controls; responsive alias-management UI; immutable-ID refresh; tenant-switch
  cancellation; frontend and PostgreSQL concurrency regression coverage.
- Current validation: the last full backend suite passed 751 tests with 11 opt-in PostgreSQL skips;
  every PostgreSQL-only test passed separately (11/11), and 58 focused backend security tests pass
  after the final coordination cases were added. The full frontend suite passed 258 tests. Ruff,
  Python compilation, frontend lint/typecheck/build, both zero-vulnerability npm audits and
  deterministic 709-capability parity validation passed. The isolated API smoke environment passed
  and removed its temporary resources. Full Chrome QA passed 69 tests with 18 intentional skips,
  including desktop 1440x1000, laptop 1280x800 and mobile 390x844 alias flows with WCAG AA,
  overflow, console, double-submit, conflict, forbidden, expiry, uncertain-outcome and
  unexpected-write assertions.
- Migration validation: fresh and restored-current PostgreSQL databases passed
  `0026 -> 0027 -> 0026 -> 0027`; an isolated unresolved alias evidence row correctly blocked an
  unsafe downgrade. The persistent database remains at `0026` pending protected publication.
- Migration: `0027_google_user_alias_lifecycle` added but not applied to persistent PostgreSQL.
- Live boundary: no Google Workspace write was performed or authorized.
- Next action: commit the final browser/coordination evidence, rerun the full backend gate, complete
  the security review, publish through the protected PR, then deploy and reconcile.
