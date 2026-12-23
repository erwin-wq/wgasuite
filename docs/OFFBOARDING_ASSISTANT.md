# Offboarding assistant

One guided page, `/directory/users/offboarding`, for customer administrators. Pick one user by full
address, see what is still attached to the account, handle seven steps one at a time and print a
report.

The assistant adds no write, endpoint, scope, table or migration. Every change runs through the
existing guarded flow for that single item, with its own preview, confirmation and outcome; see
[MUTATION_SAFETY.md](MUTATION_SAFETY.md). There is no bulk action.

> **Not verified live.** The assistant has been tested with mocked data only and has never run
> against a Google tenant. See [What has not been verified live](#what-has-not-been-verified-live).

## Steps and order

| # | Step | Why here |
| --- | --- | --- |
| 1 | Mailbox delegates | Gmail refuses to read or change the delegates of a suspended or archived mailbox owner, so this comes before the suspension. |
| 2 | Suspend the account | Stops access early, before the slower cleanup. |
| 3 | Connected apps | Each app is revoked separately. Revoking does not block the app. |
| 4 | App passwords | Each app password is deleted separately. |
| 5 | Group memberships | Direct memberships in groups of the organization. |
| 6 | Organizational unit | Moves the user to the unit chosen for former users. |
| 7 | Licenses | Last, because removing a license can delete data. |

The order is advice, except where Google or WGASuite refuses a change in another state.

## Statuses

| Status | Meaning |
| --- | --- |
| Loading | Not read yet, or being read again after a change. |
| Open | A complete read shows something is still attached, and WGASuite can act on it. |
| Done | A complete, fresh read shows nothing left to do. |
| Blocked | The read succeeded, but WGASuite cannot act. The step says why and what to do instead. |
| Unknown | The read failed, was cut off or was incomplete. |

- Only **Done** counts as finished. Failed or incomplete reads never do.
- **Done** is an observation at the time of the read. It does not say that WGASuite made the change,
  and the state can change afterwards.
- **Skipped** is a choice of the administrator, not a status from Google. The report shows a skipped
  step as skipped, with its state and what was still attached.

## Report

**Print report** opens the print dialog of the browser, which can also save a PDF. Printing with
Ctrl+P gives the same report. The time of the report is set at the moment of printing; every step
also shows the time of its own read.

The headline is *Complete* only when all seven steps are done, *Complete with N skipped* when the
rest was skipped, and *Not complete* in every other case. The button is disabled while a step is
being read. Ctrl+P cannot be disabled; a report printed at that moment says *Not complete*.

## Limits

Not covered:

- transferring Drive files, calendars or other data to someone else;
- forwarding mail or setting an automatic reply;
- removing administrator roles; do this first in the Google Admin console;
- revoking several apps at once.

Known refusals:

- **Administrators:** suspension, OU move and license removal refuse super administrators and
  delegated administrators, and accounts whose administrator status Google does not report. Revoking
  an app or deleting an app password of an administrator needs a WGASuite platform administrator.
- **Archived users:** app, app password, license and OU changes are refused.
- **Groups:** an owner must first be made a member, and the last direct owner is protected.
  External and indirect memberships cannot be removed here.
- **Licenses:** the check covers only the catalogue reviewed in
  [LIC-001_LICENSING.md](LIC-001_LICENSING.md). A license outside it is not seen.

## Privacy

- `sessionStorage` holds only the organization ID, the immutable Google user ID, the skipped steps
  and a version number, under `wgasuite.offboarding.v1`. The browser drops it when the tab closes.
- Names, addresses and read results are not put in browser storage, the URL, the page title or the
  console.
- The report is made in the browser and is not sent to or stored by WGASuite. The printed page or
  PDF does contain personal data; whoever prints it is responsible for keeping it safe.

## When an outcome is unknown

After a timeout Google may still have applied the change. WGASuite never sends it again by itself.

1. Stay on the page and use **Check status**, where the step offers it. This only reads.
2. If a correlation ID is shown, keep it. It is also in the audit log.
3. If the check gives no answer:

| Change | Way out |
| --- | --- |
| Suspend, OU move | Resolve by correlation ID, on this step or under **Resolve an earlier unknown user change** on the user lookup page. |
| App, app password | Resolve by correlation ID ([DIR-0015_RECOVERY.md](DIR-0015_RECOVERY.md)). |
| License | Resolve by correlation ID ([LIC-001.2_RECOVERY.md](LIC-001.2_RECOVERY.md)). |
| Delegate, group membership, group role | Wait until the five-minute confirmation has expired (ten minutes if the request itself was interrupted) and make a new preview. If the change was already applied, a new read shows that and nothing is left to do. |

Resolving only records what Google shows; it does not prove what caused it. A step becomes **Done**
only through a new read.

## What has not been verified live

- The assistant as a whole: the order, the reads between steps and the report.
- Revoking an app or deleting an app password, on any user. How Google responds to this for a
  suspended user is not known.
- Removing a license.

Some underlying flows, such as suspension and the OU move, were accepted live on their own earlier;
[PROJECT_LOG.md](PROJECT_LOG.md) and [parity/capabilities.yaml](parity/capabilities.yaml) hold that
evidence. It is not evidence for the assistant.
