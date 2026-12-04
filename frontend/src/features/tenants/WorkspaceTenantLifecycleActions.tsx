import { CirclePause, Link2Off, Play, RotateCcw } from "lucide-react";
import { useState } from "react";

import {
  disableWorkspaceTenant,
  disconnectWorkspaceTenant,
  resumeWorkspaceTenant,
  retryWorkspaceTenantLifecycleCleanup
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Textarea } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type { WorkspaceTenant } from "../../types";

type LifecycleAction = "disable" | "resume" | "disconnect";

interface WorkspaceTenantLifecycleActionsProps {
  tenant: WorkspaceTenant;
  onChanged: () => Promise<void>;
  onReconnect: () => void;
}

const actionCopy: Record<LifecycleAction, { title: string; description: string; submit: string }> = {
  disable: {
    title: "Disable Workspace tenant",
    description: "Pause new connector operations while preserving the verified binding and history.",
    submit: "Disable tenant"
  },
  resume: {
    title: "Resume Workspace tenant",
    description: "Run one bounded read-only identity check before restoring ordinary operations.",
    submit: "Verify and resume"
  },
  disconnect: {
    title: "Disconnect Workspace tenant",
    description: "Remove the local active binding without deleting Google Workspace or business history.",
    submit: "Disconnect tenant"
  }
};

export function WorkspaceTenantLifecycleActions({
  tenant,
  onChanged,
  onReconnect
}: WorkspaceTenantLifecycleActionsProps) {
  const [action, setAction] = useState<LifecycleAction | null>(null);
  const [reason, setReason] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function close() {
    if (busy) return;
    setAction(null);
    setReason("");
    setConfirmation("");
    setError(null);
  }

  async function submit() {
    if (!action) return;
    setBusy(true);
    setError(null);
    try {
      if (action === "disable") await disableWorkspaceTenant(tenant, reason);
      if (action === "resume") await resumeWorkspaceTenant(tenant, reason);
      if (action === "disconnect") await disconnectWorkspaceTenant(tenant, reason);
      setAction(null);
      setReason("");
      setConfirmation("");
      await onChanged();
    } catch (operationError) {
      setError((operationError as Error).message || "The lifecycle transition failed.");
    } finally {
      setBusy(false);
    }
  }

  async function retryCleanup() {
    setBusy(true);
    setError(null);
    try {
      await retryWorkspaceTenantLifecycleCleanup(tenant);
      await onChanged();
    } catch (operationError) {
      setError((operationError as Error).message || "Credential cleanup could not be retried.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="tenant-lifecycle-actions" aria-labelledby="tenant-lifecycle-actions-title">
      <h3 id="tenant-lifecycle-actions-title">Lifecycle management</h3>
      <p>Lifecycle state and connection health are independent. These actions never delete Google Workspace resources.</p>
      {error && !action ? <Alert variant="danger">{error}</Alert> : null}
      <div className="tenant-detail-actions">
        {tenant.available_actions.includes("disable") ? (
          <Button variant="secondary" onClick={() => setAction("disable")}>
            <CirclePause aria-hidden="true" /> Disable
          </Button>
        ) : null}
        {tenant.available_actions.includes("resume") ? (
          <Button onClick={() => setAction("resume")}>
            <Play aria-hidden="true" /> Resume
          </Button>
        ) : null}
        {tenant.available_actions.includes("disconnect") ? (
          <Button variant="danger" onClick={() => setAction("disconnect")}>
            <Link2Off aria-hidden="true" /> Disconnect
          </Button>
        ) : null}
        {tenant.available_actions.includes("reconnect") ? (
          <Button onClick={onReconnect}>
            <RotateCcw aria-hidden="true" /> Reconnect
          </Button>
        ) : null}
        {tenant.available_actions.includes("retry_cleanup") ? (
          <Button variant="secondary" loading={busy} onClick={() => void retryCleanup()}>
            <RotateCcw aria-hidden="true" /> Retry local cleanup
          </Button>
        ) : null}
      </div>

      <Modal
        open={action !== null}
        onClose={close}
        title={action ? actionCopy[action].title : "Tenant lifecycle"}
        description={action ? actionCopy[action].description : undefined}
        closeDisabled={busy}
        className="tenant-lifecycle-dialog"
        footer={
          action ? (
            <>
              <Button variant="secondary" disabled={busy} onClick={close}>Cancel</Button>
              <Button
                variant={action === "disconnect" ? "danger" : "primary"}
                loading={busy}
                disabled={action === "disconnect" && confirmation !== "DISCONNECT"}
                onClick={() => void submit()}
              >
                {actionCopy[action].submit}
              </Button>
            </>
          ) : null
        }
      >
        {error ? <Alert variant="danger">{error}</Alert> : null}
        <dl className="tenant-lifecycle-impact">
          <div><dt>Current lifecycle</dt><dd>{tenant.lifecycle_state}</dd></div>
          <div><dt>Credential ownership</dt><dd>{tenant.credential_ownership}</dd></div>
          <div><dt>Open candidates</dt><dd>{tenant.open_candidate_count}</dd></div>
          <div><dt>Tracked activity</dt><dd>{tenant.pending_activity.join(", ") || "None"}</dd></div>
          <div><dt>Configuration revision</dt><dd>{tenant.connection_config_revision}</dd></div>
          <div><dt>Lifecycle revision</dt><dd>{tenant.lifecycle_revision}</dd></div>
        </dl>
        {tenant.open_candidate_count || tenant.pending_activity.length ? (
          <Alert variant="warning">The server will refuse this transition while tracked work or an open connection candidate remains.</Alert>
        ) : null}
        {action === "disconnect" ? (
          <>
            <Alert variant="warning">
              Customer, Organization, assessments, findings, DREAD scores, audit events, immutable tenant identity and historical evidence are retained. Exclusively owned managed credentials are cleaned after commit; external files are never deleted.
            </Alert>
            <ul className="tenant-revocation-checklist">
              <li>Review the related Google Cloud service-account keys.</li>
              <li>Revoke an unused key only after checking every dependency.</li>
              <li>Review Domain-Wide Delegation and remove grants manually only when safe.</li>
              <li>Review externally managed credential usage separately.</li>
            </ul>
            <p>WGASuite does not revoke Google keys, DWD grants, OAuth authorization or administrator roles.</p>
            <Input
              label="Type DISCONNECT to continue"
              value={confirmation}
              autoComplete="off"
              onChange={(event) => setConfirmation(event.target.value)}
            />
          </>
        ) : null}
        {action === "resume" ? (
          <Alert variant="info">Resume uses the preserved credential only for one no-retry read-only users.get and activates the tenant only if the immutable Google customer identity still matches.</Alert>
        ) : null}
        <Textarea
          label="Reason"
          optional
          maxLength={500}
          rows={3}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
        />
      </Modal>
    </section>
  );
}
