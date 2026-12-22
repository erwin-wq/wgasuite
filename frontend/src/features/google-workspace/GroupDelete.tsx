import { AlertTriangle, CheckCircle2, CircleHelp, Loader2, Trash2, XCircle } from "lucide-react";
import { FormEvent, useEffect, useRef, useState } from "react";

import {
  ApiError,
  checkGoogleWorkspaceGroupDelete,
  executeGoogleWorkspaceGroupDelete,
  previewGoogleWorkspaceGroupDelete,
  reauthenticateGoogleWorkspaceGroupDelete,
  reconcileGoogleWorkspaceGroupChange
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Card } from "../../components/ui/Card";
import { Alert, Badge } from "../../components/ui/Feedback";
import { Input } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceGroup,
  GoogleWorkspaceGroupChangeReconciliationResult,
  GoogleWorkspaceGroupDeleteCheck,
  GoogleWorkspaceGroupDeleteEvidence,
  GoogleWorkspaceGroupDeletePreview
} from "../../types";
import { GroupChangeUnknownResolution, type UnresolvedGroupChange } from "./GroupChangeUnknownResolution";
import { groupChangeError } from "./groupChangeErrors";

interface GroupDeleteProps {
  organizationId: string;
  group: GoogleWorkspaceGroup;
  canMutate: boolean;
  /** Called once Google confirmed (or WGASuite observed) that the group is gone. */
  onDeleted: (message: string) => Promise<void> | void;
}

type CheckState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; value: GoogleWorkspaceGroupDeleteCheck };

type ItemStatus = "ok" | "info" | "blocking" | "unverifiable";

interface EvidenceItem {
  key: string;
  label: string;
  status: ItemStatus;
  value: string;
  detail?: string;
  list?: string[];
}

function count(value: number | null): string {
  return value === null ? "Not verifiable" : String(value);
}

function evidenceItems(evidence: GoogleWorkspaceGroupDeleteEvidence): EvidenceItem[] {
  const refusal = (code: string) => evidence.refusals.find((item) => item.code === code);
  const memberRefusal = refusal("members_unverifiable");
  const roleRefusal = refusal("admin_role_assignments") ?? refusal("admin_role_assignments_unverifiable");
  const parentRefusal = refusal("parent_groups_unverifiable");
  const aliases = [...evidence.aliases, ...evidence.non_editable_aliases];
  const items: EvidenceItem[] = [
    {
      key: "members",
      label: "Direct members",
      status: memberRefusal || evidence.direct_member_count === null ? "unverifiable" : "info",
      value: count(evidence.direct_member_count),
      detail: memberRefusal
        ? memberRefusal.detail
        : `${evidence.owner_count ?? 0} owner(s), ${evidence.manager_count ?? 0} manager(s), ${evidence.nested_group_count ?? 0} nested group(s). All memberships end.`
    },
    {
      key: "owners",
      label: "Owners",
      status: memberRefusal || evidence.owner_count === null ? "unverifiable" : "info",
      value: count(evidence.owner_count)
    },
    {
      key: "aliases",
      label: "Aliases deleted with the group",
      status: "info",
      value: String(aliases.length),
      list: aliases
    },
    {
      key: "roles",
      label: "Administrator role assignments",
      status: roleRefusal ? (roleRefusal.code === "admin_role_assignments" ? "blocking" : "unverifiable") : "ok",
      value: count(evidence.admin_role_assignment_count),
      detail: roleRefusal?.detail ?? "The group holds no administrator role assignments.",
      list: evidence.admin_role_names
    },
    {
      key: "parents",
      label: "Member of other groups",
      status: parentRefusal || evidence.parent_group_count === null ? "unverifiable" : "info",
      value: count(evidence.parent_group_count),
      detail: parentRefusal?.detail ?? "The group is removed from these groups. This does not block the deletion.",
      list: evidence.parent_groups.map((parent) => parent.email)
    }
  ];
  const blockingLabels = {
    special_group: "Special group",
    group_change_in_progress: "Unresolved group change",
    group_too_large_to_verify: "Too large to verify",
    parent_group_holds_admin_role: "Parent group holds an administrator role"
  } as const;
  for (const code of Object.keys(blockingLabels) as Array<keyof typeof blockingLabels>) {
    const item = refusal(code);
    if (item) {
      items.push({
        key: code,
        label: blockingLabels[code],
        status: "blocking",
        value: "Blocks deletion",
        detail: item.detail
      });
    }
  }
  return items;
}

function statusBadge(status: ItemStatus) {
  if (status === "ok") return <Badge variant="success" icon={<CheckCircle2 aria-hidden="true" />}>Clear</Badge>;
  if (status === "blocking") return <Badge variant="danger" icon={<XCircle aria-hidden="true" />}>Blocks deletion</Badge>;
  if (status === "unverifiable") return <Badge variant="warning" icon={<CircleHelp aria-hidden="true" />}>Not verifiable</Badge>;
  return <Badge variant="neutral">Shown only</Badge>;
}

export function GroupDeleteEvidenceList({
  evidence,
  labelledBy
}: {
  evidence: GoogleWorkspaceGroupDeleteEvidence;
  labelledBy?: string;
}) {
  return (
    <ul className="ou-delete-checks group-delete-evidence" aria-labelledby={labelledBy}>
      {evidenceItems(evidence).map((item) => (
        <li key={item.key} className={`ou-delete-check group-delete-evidence--${item.status}`}>
          <div className="ou-delete-check__heading">
            <strong>{item.label}</strong>
            {statusBadge(item.status)}
          </div>
          <span className="ou-delete-check__count">{item.value}</span>
          {item.detail ? <p>{item.detail}</p> : null}
          {item.list && item.list.length > 0 ? (
            <ul className="group-delete-evidence__list">
              {item.list.map((entry) => <li key={entry}>{entry}</li>)}
            </ul>
          ) : null}
        </li>
      ))}
    </ul>
  );
}

/** DIR-002.3 guarded deletion of one group: check → reauthenticate → typed confirmation → result. */
export function GroupDelete({ organizationId, group, canMutate, onDeleted }: GroupDeleteProps) {
  const [check, setCheck] = useState<CheckState>({ kind: "idle" });
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceGroupDeletePreview | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ variant: "warning" | "info"; message: string } | null>(null);
  const [unresolved, setUnresolved] = useState<UnresolvedGroupChange | null>(null);
  const controller = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const inFlight = useRef(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const passwordField = useRef<HTMLInputElement>(null);
  const safeId = group.id.replace(/[^A-Za-z0-9_-]/g, "-");
  const headingId = `group-delete-heading-${safeId}`;
  const evidenceHeadingId = `group-delete-evidence-heading-${safeId}`;

  function resetDialog() {
    setPassword("");
    setPreview(null);
    setTypedConfirmation("");
    setError(null);
    setBusy(false);
    inFlight.current = false;
  }

  useEffect(() => {
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    setCheck({ kind: "idle" });
    setOpen(false);
    setNotice(null);
    setUnresolved(null);
    resetDialog();
  }, [organizationId, group.id]);

  useEffect(() => () => controller.current?.abort(), []);

  async function runCheck() {
    const current = ++generation.current;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    setCheck({ kind: "loading" });
    setNotice(null);
    try {
      const value = await checkGoogleWorkspaceGroupDelete(organizationId, group.id, nextController.signal);
      if (generation.current === current) setCheck({ kind: "loaded", value });
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setCheck({ kind: "error", message: groupChangeError(requestError) });
      }
    } finally {
      if (generation.current === current) controller.current = null;
    }
  }

  function openDialog() {
    resetDialog();
    setOpen(true);
  }

  function close() {
    if (busy && preview) return;
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    setOpen(false);
    resetDialog();
  }

  async function finish(message: string) {
    setOpen(false);
    resetDialog();
    setCheck({ kind: "idle" });
    setUnresolved(null);
    await onDeleted(message);
  }

  async function prepare(event: FormEvent) {
    event.preventDefault();
    if (!password || busy) return;
    const current = ++generation.current;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    const transientPassword = password;
    setPassword("");
    setBusy(true);
    setError(null);
    try {
      const grant = await reauthenticateGoogleWorkspaceGroupDelete(
        organizationId,
        { group_google_id: group.id, password: transientPassword },
        nextController.signal
      );
      const result = await previewGoogleWorkspaceGroupDelete(
        organizationId,
        { group_google_id: group.id, reauthentication_token: grant.reauthentication_token },
        nextController.signal
      );
      if (generation.current === current) {
        setTypedConfirmation("");
        setPreview(result);
      }
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setError(groupChangeError(requestError));
      }
    } finally {
      if (generation.current === current) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  async function execute() {
    if (!preview || busy || inFlight.current) return;
    if (typedConfirmation !== preview.typed_confirmation) return;
    if (Date.parse(preview.expires_at) <= Date.now()) {
      setPreview(null);
      setTypedConfirmation("");
      setError("The approval expired. Reauthenticate and review again.");
      return;
    }
    inFlight.current = true;
    const current = ++generation.current;
    const nextController = new AbortController();
    controller.current = nextController;
    const approved = preview;
    setBusy(true);
    setError(null);
    try {
      const result = await executeGoogleWorkspaceGroupDelete(
        organizationId,
        {
          group_google_id: group.id,
          confirmation_token: approved.confirmation_token,
          typed_confirmation: typedConfirmation
        },
        nextController.signal
      );
      if (generation.current === current) await finish(result.message);
    } catch (requestError) {
      if (nextController.signal.aborted || generation.current !== current) return;
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        const target = approved.evidence.primary_email;
        let stillUnknown: UnresolvedGroupChange | null = null;
        let outcome: { variant: "warning" | "info"; message: string };
        try {
          const result = await reconcileGoogleWorkspaceGroupChange(
            organizationId,
            approved.confirmation_token,
            nextController.signal
          );
          if (generation.current !== current) return;
          if (result.status === "observed_applied_unattributed") {
            await finish(`${result.message} Reference: ${result.correlation_id}.`);
            return;
          }
          outcome = {
            variant: result.status === "observed_not_applied" ? "info" : "warning",
            message: `${result.message} Reference: ${result.correlation_id}.`
          };
          if (result.status === "unknown") {
            stillUnknown = { correlationId: result.correlation_id, operation: "group_delete", target };
          }
        } catch (reconciliationError) {
          if (generation.current !== current) return;
          outcome = {
            variant: "warning",
            message: `The outcome remains unknown and was not resubmitted. ${groupChangeError(reconciliationError)}`
          };
          if (requestError.correlationId) {
            stillUnknown = { correlationId: requestError.correlationId, operation: "group_delete", target };
          }
        }
        setOpen(false);
        resetDialog();
        setCheck({ kind: "idle" });
        setNotice(outcome);
        setUnresolved(stillUnknown);
      } else {
        setError(groupChangeError(requestError));
        setPreview(null);
        setTypedConfirmation("");
      }
    } finally {
      inFlight.current = false;
      if (generation.current === current) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  async function handleResolved(result: GoogleWorkspaceGroupChangeReconciliationResult) {
    if (result.status === "observed_applied_unattributed") {
      await finish(`${result.message} Reference: ${result.correlation_id}.`);
      return;
    }
    setUnresolved(null);
    setNotice({
      variant: result.status === "observed_not_applied" ? "info" : "warning",
      message: `${result.message} Reference: ${result.correlation_id}.`
    });
  }

  const loaded = check.kind === "loaded" ? check.value : null;
  const deletable = canMutate && loaded?.evidence.deletable === true && unresolved === null;

  return (
    <Card as="section" className="group-delete" padding="md" aria-labelledby={headingId} aria-busy={check.kind === "loading"}>
      <div className="ou-delete-heading">
        <h3 id={headingId}>
          <Trash2 aria-hidden="true" /> Delete group
        </h3>
        {canMutate ? (
          <Button variant="secondary" size="sm" disabled={check.kind === "loading" || unresolved !== null} onClick={() => void runCheck()}>
            {check.kind === "loading" ? <Loader2 className="spin" aria-hidden="true" /> : null}
            {loaded ? "Check again" : "Check"}
          </Button>
        ) : null}
      </div>
      <p className="ou-delete-hint">
        Deleting {group.primary_email} removes the group, its address and all its aliases, ends every membership, and
        ends access granted through the group. WGASuite cannot restore a deleted group. A group that holds
        administrator role assignments, or whose checks cannot be verified, cannot be deleted here.
      </p>
      {!canMutate ? <p className="group-safety-note">Only customer administrators can delete groups.</p> : null}
      {check.kind === "error" ? <Alert variant="danger">{check.message}</Alert> : null}
      {notice ? <Alert variant={notice.variant}>{notice.message}</Alert> : null}
      {canMutate && unresolved ? (
        <GroupChangeUnknownResolution
          key={unresolved.correlationId}
          idPrefix="group-delete"
          organizationId={organizationId}
          change={unresolved}
          onResolved={handleResolved}
          onDismiss={() => setUnresolved(null)}
        />
      ) : null}
      {loaded ? (
        <>
          <h4 id={evidenceHeadingId} className="sr-only">Deletion checks for {loaded.evidence.primary_email}</h4>
          <GroupDeleteEvidenceList evidence={loaded.evidence} labelledBy={evidenceHeadingId} />
          {!loaded.evidence.deletable ? (
            <Alert variant="warning" title="Deletion unavailable">
              {loaded.evidence.refusals.some((item) => item.code === "admin_role_assignments")
                ? "This group holds administrator role assignments. Deleting it would silently revoke administrator rights. Remove the assignments in Google Admin first, then check again."
                : "Resolve the checks marked “Blocks deletion” or “Not verifiable”, then check again."}
            </Alert>
          ) : null}
          <details className="ou-delete-limitations">
            <summary>Known limitations</summary>
            <ul>
              {loaded.known_limitations.map((item) => <li key={item}>{item}</li>)}
            </ul>
          </details>
        </>
      ) : null}
      {canMutate ? (
        <Button ref={trigger} variant="danger" disabled={!deletable} onClick={openDialog} aria-describedby={headingId}>
          <Trash2 aria-hidden="true" /> Delete group…
        </Button>
      ) : null}

      <Modal
        open={open}
        onClose={close}
        title={`Delete ${group.primary_email}`}
        description="One no-retry groups.delete request after a separate, expiring approval. All checks run again immediately before the request."
        initialFocusRef={passwordField}
        restoreFocusRef={trigger}
        closeDisabled={busy && preview !== null}
        className="user-lifecycle-modal"
        footer={preview ? (
          <>
            <Button variant="secondary" onClick={close} disabled={busy}>Cancel</Button>
            <Button
              variant="danger"
              onClick={() => void execute()}
              loading={busy}
              loadingLabel="Deleting group"
              disabled={typedConfirmation !== preview.typed_confirmation}
            >
              Delete group once
            </Button>
          </>
        ) : undefined}
      >
        {!preview ? (
          <form className="user-lifecycle-form" onSubmit={(event) => void prepare(event)}>
            <Alert variant="danger" icon={<AlertTriangle aria-hidden="true" />} title="Not restorable in WGASuite">
              WGASuite cannot restore a deleted group, and Google offers no restore through its API. Re-creating the
              address produces a new, empty group with a new ID.
            </Alert>
            <Input
              ref={passwordField}
              label="Your WGASuite password"
              type="password"
              value={password}
              required
              autoComplete="current-password"
              hint="Required for recent server-verified reauthentication. It is not sent to Google."
              onChange={(event) => setPassword(event.target.value)}
            />
            {error ? <Alert variant="danger">{error}</Alert> : null}
            <div className="user-lifecycle-form-actions">
              <Button variant="secondary" onClick={close}>Cancel</Button>
              <Button type="submit" loading={busy} disabled={!password || busy}>
                Reauthenticate and review
              </Button>
            </div>
          </form>
        ) : (
          <div className="user-lifecycle-preview">
            <dl className="user-lifecycle-summary">
              <div><dt>Group</dt><dd>{preview.evidence.name}</dd></div>
              <div><dt>Address</dt><dd>{preview.evidence.primary_email}</dd></div>
              <div><dt>Immutable ID</dt><dd><code>{preview.evidence.group_google_id}</code></dd></div>
            </dl>
            <GroupDeleteEvidenceList evidence={preview.evidence} />
            <Alert variant="danger" icon={<AlertTriangle aria-hidden="true" />} title="One no-retry delete request">
              {preview.effect} This approval expires at {new Date(preview.expires_at).toLocaleTimeString()}.
            </Alert>
            <Input
              label={`Type “${preview.typed_confirmation}” to confirm`}
              value={typedConfirmation}
              autoComplete="off"
              spellCheck={false}
              onChange={(event) => setTypedConfirmation(event.target.value)}
            />
            {error ? <Alert variant="danger">{error}</Alert> : null}
          </div>
        )}
      </Modal>
    </Card>
  );
}
