# Secure Workspace connection replacement

MT-002.5 adds customer-admin-only staged credential rotation, delegated-administrator change, and
repair of an existing **active** Google Workspace connector. It does not reconnect a disconnected
tenant, alter Google IAM or Domain-Wide Delegation (DWD), or prove write scopes.

## Safety contract

The current connector remains authoritative while a creator-owned candidate is prepared. Candidate
managed JSON is stored beneath an unpredictable candidate UUID in the backend-only credential
volume. External references remain operator-owned. Ordinary Workspace operations cannot resolve a
candidate reference.

Every candidate binds the connector, Organization, Customer, creator, expected active revision,
independent candidate revision, provider ownership, safe service-account metadata, delegated
administrator, exact selected read checks, sanitized evidence, and Google's immutable Customer ID.
Editing the credential, administrator, or capability selection increments the candidate revision
and invalidates prior identity evidence. Candidate retention has no automatic expiry until an
owner-approved policy exists. Cancellation deletes only exclusively owned candidate material.

## Verification and comparison

Identity verification performs one no-retry `users.get` using the candidate configuration and
`admin.directory.user.readonly`. The returned primary email and immutable Google Customer ID must
exactly match the candidate subject and active tenant identity. A mismatch cannot rebind the tenant.

Supported capability checks reuse the MT-002.4 contracts. Each is explicitly selected and
initiated, and makes at most one read-only request with `num_retries=0`. Promotion fails closed if
any capability verified on the active revision lacks current successful candidate evidence. Gmail
remains unsupported as a generic diagnostic. No evidence proves Google write permissions or a
complete DWD grant.

## Promotion and continuity

Promotion locks connector and candidate rows separately, avoiding PostgreSQL's nullable outer-join
`FOR UPDATE` restriction. It verifies actor/tenant ownership, active lifecycle, Customer status,
both revisions, immutable identity, required evidence, and absence of unexpired mutation
confirmations. A client idempotency key makes successful replay return the prior result.

For a managed candidate, a new unpredictable active reference is written before the database
transaction. The transaction atomically changes the binding and delegated administrator, increments
the configuration revision, carries current candidate evidence forward, and creates post-commit
cleanup jobs. A failed commit removes the staged active file and leaves the prior binding usable.
Requests already holding an operation-scoped Google client may finish on the old configuration;
new operations resolve the new revision. Zero downtime cannot be promised if an external key is
revoked prematurely.

## Cleanup and recovery

Cleanup jobs contain an exact managed storage owner and credential reference plus explicit tenant,
connector, candidate, provider, and WGASuite ownership. Cleanup runs only after promotion commit.
Before unlinking, it rechecks the tenant boundary, explicit ownership, safe reference syntax,
filesystem containment, symlink resistance, and active/open-candidate references. External material
is never unlinked.

Jobs persist as `pending`, `completed`, or `failed` and are idempotent. The authorized UI can retry
pending or failed local cleanup after restart. A cleanup failure does not falsely roll back a
successful promotion; the new active binding remains authoritative and shows an attention state.

## Legacy compatibility

Initial configuration of an unverified connector and guided onboarding remain available. Once a
connector is active with verified immutable identity, Organization connector upsert, connector
PATCH, managed upload, and external selection reject credential or administrator changes with
`staged_replacement_required`. Non-sensitive metadata updates remain compatible.

## Google-side responsibilities

Local promotion or cleanup does not revoke a Google service-account key, edit DWD, change Google
administrator roles, or delete an external credential. After verified promotion and local cleanup,
an authorized operator must separately remove obsolete keys and review DWD where appropriate.

## Acceptance boundary

Automated tests use temporary credential roots, isolated databases, and mocked Google clients. No
real credential was rotated and no delegated administrator was changed in the connected tenant.
Live replacement requires a separately approved test environment and explicit authorization.
