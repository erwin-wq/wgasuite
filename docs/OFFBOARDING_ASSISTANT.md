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
| 6 | Organizational unit | Moves the user to a unit you choose. **Keep the current unit** skips the step. |
| 7 | Licenses | Last, because removing a license can delete data. |

The order is advice, with one exception: the license actions open only when every other step is done
or skipped.

Two steps behave differently from what you may expect:

- **Mailbox delegates after the suspension.** Gmail no longer answers for a suspended owner. If the
  last read before the suspension showed no delegates, the step stays *Done*, says that this cannot
  be checked again now, and keeps the time of that earlier read, also in the report. That proof is
  kept in memory only. It is gone after a reload, after opening any other page of WGASuite or after
  leaving the user, and when a later read of the active account finds delegates or fails, or a
  delegate change is submitted after it. The step is then *Blocked*, as it is for a user who was already suspended when you opened the page: skip
  it, or reactivate the account to read the delegates.
- **Organizational unit.** WGASuite does not know which unit is right. The step is done only when a
  read shows another unit than when the page was opened. That starting point is not kept: after a
  reload or a visit to another page the step is open again. Use **Keep the current unit** then.

**Any navigation inside WGASuite leaves the page**, not only a reload: an unresolved change, the
proof about the delegates and the starting unit are lost, while the skipped steps are kept. **Open
group** asks first and names the steps with an unresolved change; the menu and the back button do not
ask. If the user owns groups, arrange another owner and change the role of the user in the group
**before** you suspend the account.

## Statuses

| Status | Meaning |
| --- | --- |
| Reading | Not read yet, or being read again after a change. |
| To do (*Open* in the report) | A complete read shows something is still to do, and WGASuite can act on it. |
| Done | A complete read shows nothing left to do. For delegates of a suspended user this is the last read before the suspension. |
| Blocked | The read succeeded, but WGASuite cannot act. The step says why and what to do instead. |
| Unknown | The read failed, was cut off or was incomplete. |

- Only **Done** counts as finished. Failed or incomplete reads never do.
- **Done** is an observation at the time of the read. It does not say that WGASuite made the change,
  and the state can change afterwards.
- **Skipped** is a choice of the administrator, not a status from Google. The report shows a skipped
  step as skipped, with its state and what was still attached. A skipped step that a read proves done
  counts as done.
- A step with a running or unresolved change is never handled, also not when it is skipped: the
  license actions stay locked and the offboarding is not complete. The skip counts again afterwards.
- While a move to another unit is running or unresolved, the license step cannot be done either,
  because Google can assign licenses by organizational unit.

## Report

**Print report** opens the print dialog of the browser, which can also save a PDF. Printing with
Ctrl+P gives the same report. The time of the report is set at the moment of printing; every step
also shows the time of its own read.

The headline is *Complete* only when all seven steps are done, *Complete with N skipped* when the
other steps were skipped, and *Not complete* in every other case. The button is disabled while a step
is being read. Ctrl+P cannot be disabled; a report printed at that moment says *Not complete*.

## Limits

Not covered:

- transferring Drive files, calendars or other data to someone else;
- forwarding mail or setting an automatic reply;
- removing administrator roles; do this first in the Google Admin console;
- revoking several apps at once.

Known refusals:

The page shows a step as *Blocked*, with the reason, for every refusal below that it can recognize.

- **Administrators:** suspension, OU move and license removal refuse super administrators and
  delegated administrators, and accounts whose administrator status Google does not report. Revoking
  an app or deleting an app password of an administrator needs a WGASuite platform administrator;
  for a platform administrator these two steps are not blocked.
- **Your own account, the delegated administrator and the service identity of the connection:**
  suspension, app, app password, OU and license changes are refused, also for a platform
  administrator.
- **Guests,** and accounts whose guest status Google does not report: app, app password, OU and
  license changes are refused.
- **Archived users:** suspension, app, app password, license and OU changes are refused.
- **Not visible beforehand:** WGASuite also refuses an app or app password change by a customer
  administrator when the user holds an administrator role that Google reports only in the role
  assignments. The refusal then appears in the dialog.
- **Another account behind the address:** a suspension or OU move is refused before the confirmation
  when the preview is for another immutable user ID than the user on the page.
- **Groups:** an owner must first be made a member, and the last direct owner is protected.
  External and indirect memberships cannot be removed here.
- **Licenses:** the check covers only the catalogue reviewed in
  [LIC-001_LICENSING.md](LIC-001_LICENSING.md). A license outside it is not seen, and neither is one
  for a product that is not available to the tenant or could not be read; the step says so, also when
  it is done.
- **License types that WGASuite only reads,** such as archived-user, education and Gemini licenses:
  remove these in the Google Admin console. With only such licenses left the step is *Blocked*. With
  others next to them it is *To do* and names the ones to remove there. When WGASuite cannot read
  which types it can remove, the step is *Unknown*.

## Privacy

- `sessionStorage` holds only the organization ID, the immutable Google user ID, the skipped steps
  and a version number, under `wgasuite.offboarding.v1`. It is removed when you leave the user, change
  the organization or sign out, and the browser drops it when the tab closes.
- After a reload the page looks the user up again by ID and reads every step again. This works only
  for the organization that WGASuite selects at startup. If you worked in another organization, the
  progress is dropped and you start again with the address.
- Names, addresses and read results are not put in browser storage, the URL, the page title or the
  console.
- The report is made in the browser and is not sent to or stored by WGASuite. The printed page or
  PDF does contain personal data; whoever prints it is responsible for keeping it safe.

## When an outcome is unknown

After a timeout Google may still have applied the change. WGASuite never sends it again by itself.

While a change is unresolved, its step stays *Unknown* on the page and in the report, whatever a new
read shows.

1. Stay on the page. Reading again or hiding the actions of a step keeps the unresolved change;
   leaving the user, opening another page, reloading or changing the organization loses it.
2. If a correlation ID is shown, keep it. It is also in the audit log.
3. Check or resolve the change in the step itself:

| Change | Way out |
| --- | --- |
| Suspend, OU move | **Check status** or **Check again**, or resolve by correlation ID. After **Leave unresolved** a notice with the correlation ID stays; **Resolve this change** opens it again. It can also be done under **Resolve an earlier unknown user change** on the user lookup page. |
| App, app password | Resolve in the dialog. After closing it, a notice with the correlation ID stays; **Resolve this change** opens it again ([DIR-0015_RECOVERY.md](DIR-0015_RECOVERY.md)). |
| License | The same dialog and notice ([LIC-001.2_RECOVERY.md](LIC-001.2_RECOVERY.md)). |
| Delegate, group membership | **Check status** or **Check current state**. When WGASuite can no longer check it, **Stop checking and refresh** reads the list again; this claims nothing about the outcome. If the item is still there, review the removal again. |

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
