# Google Workspace password lifecycle

DIR-001.3 adds two separate single-user workflows to **Directory → User lookup → User Detail**:

1. reset an eligible standard user's Google password and explicitly choose whether Google should
   require another password change at next sign-in;
2. change only `changePasswordAtNextLogin`, without accepting or changing a password.

Both workflows are implemented and covered with mocked Google responses. They are not live-Google
verified, and this document does not claim that a real tenant password has been changed.

## Google contract

The execution boundary uses Admin SDK Directory API `users.update` with the immutable Google user
ID, the verified tenant connector and the broad operation scope:

```text
https://www.googleapis.com/auth/admin.directory.user
```

The reset payload is allowlisted to `password` and `changePasswordAtNextLogin`. The independent
setting payload contains only `changePasswordAtNextLogin`. Each accepted execution submits exactly
one request with `num_retries=0`.

WGASuite checks customer-scoped delegated-role evidence before issuing a preview. The next-login
setting requires `USERS_FORCE_PASSWORD_CHANGE`, `USERS_RETRIEVE`, and
`ORGANIZATION_UNITS_RETRIEVE`. A reset additionally requires `USERS_RESET_PASSWORD`. A verified
customer-scoped super-administrator role satisfies these checks. Google remains authoritative for
API authorization and tenant password-policy rejection.

External identity providers are outside this workflow. Changing a Google password or Google's
next-login flag does not claim to update OneLogin, Microsoft Entra ID or another IdP, revoke active
sessions, suspend the account or force sign-out.

## Authorization and confirmation

Only a WGASuite customer administrator or platform administrator may start these operations. The
shared protected-standard-user policy rejects self, delegated/super administrators, the configured
delegated subject, service accounts, guests, archived/deleted users and identities with direct or
indirect administrator-role evidence.

Before a preview, the actor must re-enter the current WGASuite password. The server verifies it and
issues a short-lived digest-only grant bound to:

- actor and exact authenticated bearer session;
- customer, organization and connector revision;
- immutable Google user ID; and
- password operation type.

The grant is single-use. The resulting confirmation is also digest-only, expires after five
minutes and binds the non-secret intent, current authoritative state, connector revision and typed
target confirmation. Tenant lifecycle transitions invalidate pending password confirmations and
unconsumed reauthentication grants; credential replacement refuses a pending password mutation.
PostgreSQL advisory locking and atomic confirmation consumption coordinate password work with the
other guarded user-mutation workflows.

## Secret boundary

The new Google password is generated with Web Crypto or entered by the operator. It remains in
transient component/request memory and is accepted by the backend only on the reset execution
request. It is intentionally absent from:

- the preview and reauthentication grant;
- confirmation and operation evidence;
- database and audit records;
- URLs, persistent browser storage and frontend caches;
- validation/error responses and reconciliation; and
- application logs and Google response persistence.

Generated passwords are revealed or copied only after a deliberate operator action. The frontend
clears secret state on submission, cancellation, dialog close, account/tenant switch and unmount.
Neither JavaScript nor Python claims guaranteed memory zeroization.

## Outcomes and reconciliation

A normal successful Google response must match the immutable user ID, customer ID and requested
next-login flag before the operation is recorded as successful. A deterministic Google rejection
is recorded as failed, without the password or raw response.

Password-reset reconciliation is intentionally limited. Google never returns the current password,
so `users.get` cannot establish that the submitted password was accepted. A network timeout or
other ambiguous reset therefore remains **unknown**, even if `changePasswordAtNextLogin` happens to
match. WGASuite performs zero target-authentication attempts, never resubmits automatically and
offers an explicit operator acknowledgement that records the unknown disposition without claiming
success. Any later reset requires a new authorization, reauthentication and confirmation.

For the independent next-login setting, bounded read-only lookup may show the requested flag. Such
evidence is labelled `observed_unattributed`: it proves the observed state, not that the uncertain
WGASuite request caused it. The confirmation is finalized atomically; if another request already
finalized it, the result stays `unknown` instead of claiming the observation.

A confirmation left in `executing` (for example after a worker stopped mid-request) is moved to
`unknown` by reconciliation, so it can be reconciled or acknowledged instead of blocking the target
user in every guarded workflow. Reconciliation and acknowledgement failures are audited like other
password events, and every password error response (like every API error response) is sent with
`Cache-Control: no-store`.

## Deliberate exclusions

DIR-001.3 does not implement bulk password resets, emailed passwords, forced sign-out, token
revocation, recovery-contact changes, 2-Step Verification management, deleted-user recovery,
external-IdP password changes, user deletion or license management.
