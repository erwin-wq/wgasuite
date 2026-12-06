import { AlertTriangle, FileCheck2, ShieldAlert, Trash2 } from "lucide-react";
import { useState } from "react";

import {
  approveWorkspaceTenantRemoval,
  createWorkspaceTenantRemovalPlan,
  executeWorkspaceTenantRemoval,
  getActiveWorkspaceTenantRemovalPlan,
  reauthenticateWorkspaceTenantRemoval
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert, Badge } from "../../components/ui/Feedback";
import { Input, Select } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  WorkspaceTenant,
  WorkspaceTenantRemovalApproval,
  WorkspaceTenantRemovalPlan,
  WorkspaceTenantRemovalReceipt,
  WorkspaceTenantRemovalVariant
} from "../../types";

interface WorkspaceTenantRemovalProps {
  tenant: WorkspaceTenant;
  onRemoved: () => Promise<void>;
}

function CountList({ values }: { values: Record<string, number> }) {
  return (
    <dl className="tenant-removal-counts">
      {Object.entries(values).map(([name, count]) => (
        <div key={name}><dt>{name.replace(/_/g, " ")}</dt><dd>{count}</dd></div>
      ))}
    </dl>
  );
}

export function WorkspaceTenantRemoval({ tenant, onRemoved }: WorkspaceTenantRemovalProps) {
  const [open, setOpen] = useState(false);
  const [variant, setVariant] = useState<WorkspaceTenantRemovalVariant>("connector_only");
  const [backupSetId, setBackupSetId] = useState("");
  const [attestationDigest, setAttestationDigest] = useState("");
  const [databaseRecovery, setDatabaseRecovery] = useState(false);
  const [credentialRecovery, setCredentialRecovery] = useState(false);
  const [plan, setPlan] = useState<WorkspaceTenantRemovalPlan | null>(null);
  const [approval, setApproval] = useState<WorkspaceTenantRemovalApproval | null>(null);
  const [receipt, setReceipt] = useState<WorkspaceTenantRemovalReceipt | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function close() {
    if (busy) return;
    setOpen(false);
    setError(null);
  }

  async function createPlan() {
    setBusy(true);
    setError(null);
    try {
      const result = await createWorkspaceTenantRemovalPlan(tenant.id, variant, {
        backup_set_id: backupSetId,
        attestation_digest: attestationDigest,
        verified_at: new Date().toISOString(),
        database_recovery_verified: databaseRecovery,
        credential_recovery_verified: credentialRecovery
      });
      setPlan(result);
      setApproval(null);
      setTypedConfirmation("");
    } catch (operationError) {
      setError((operationError as Error).message || "The removal plan could not be created.");
    } finally {
      setBusy(false);
    }
  }

  async function resumePlan() {
    setBusy(true);
    setError(null);
    try {
      setPlan(await getActiveWorkspaceTenantRemovalPlan(tenant.id));
    } catch (operationError) {
      setError((operationError as Error).message || "No active plan could be loaded.");
    } finally {
      setBusy(false);
    }
  }

  async function approve() {
    if (!plan) return;
    setBusy(true);
    setError(null);
    try {
      const reauthentication = await reauthenticateWorkspaceTenantRemoval(password);
      const result = await approveWorkspaceTenantRemoval(
        plan,
        reauthentication.reauthentication_token,
        typedConfirmation
      );
      setApproval(result);
      setPassword("");
    } catch (operationError) {
      setError((operationError as Error).message || "Approval failed.");
    } finally {
      setBusy(false);
    }
  }

  async function execute() {
    if (!plan) return;
    setBusy(true);
    setError(null);
    try {
      const result = await executeWorkspaceTenantRemoval(plan, password, typedConfirmation);
      setReceipt(result);
      setPassword("");
      await onRemoved();
    } catch (operationError) {
      setError((operationError as Error).message || "Permanent removal failed.");
    } finally {
      setBusy(false);
    }
  }

  const expectedConfirmation = String(plan?.target.typed_confirmation ?? "");
  const ready = approval?.ready_to_execute || (
    plan !== null && plan.approval_count >= plan.required_approvals
  );

  return (
    <section className="tenant-removal-zone" aria-labelledby="tenant-removal-title">
      <h3 id="tenant-removal-title"><ShieldAlert aria-hidden="true" /> Danger zone</h3>
      <p>Permanent local removal is available only for disconnected tenants and never changes Google Workspace.</p>
      <Button variant="danger" onClick={() => setOpen(true)}>
        <Trash2 aria-hidden="true" /> Permanently remove local tenant
      </Button>
      <Modal
        open={open}
        onClose={close}
        closeDisabled={busy}
        title="Permanent tenant removal"
        description="This irreversible local workflow is manifest-bound, reauthenticated, approved and audited."
        className="tenant-removal-dialog"
        footer={<Button variant="secondary" disabled={busy} onClick={close}>{receipt ? "Close" : "Cancel"}</Button>}
      >
        {error ? <Alert variant="danger">{error}</Alert> : null}
        {!plan && !receipt ? (
          <div className="tenant-removal-plan-form">
            <Alert variant="warning">
              Local removal does not revoke service-account keys, DWD, IAM or OAuth at Google. Backups may retain prior records and credential material under existing retention policy.
            </Alert>
            <Select
              label="Removal scope"
              value={variant}
              onChange={(event) => setVariant(event.target.value as WorkspaceTenantRemovalVariant)}
              options={[
                { value: "connector_only", label: "Remove connector only" },
                { value: "connector_and_organization", label: "Remove connector and Organization" }
              ]}
            />
            <Input label="Verified backup set ID" value={backupSetId} onChange={(event) => setBackupSetId(event.target.value)} />
            <Input
              label="Backup attestation SHA-256"
              value={attestationDigest}
              pattern="[0-9a-f]{64}"
              spellCheck={false}
              autoComplete="off"
              onChange={(event) => setAttestationDigest(event.target.value.trim().toLowerCase())}
            />
            <label className="tenant-removal-check"><input type="checkbox" checked={databaseRecovery} onChange={(event) => setDatabaseRecovery(event.target.checked)} /> Database recovery was verified</label>
            <label className="tenant-removal-check"><input type="checkbox" checked={credentialRecovery} onChange={(event) => setCredentialRecovery(event.target.checked)} /> Credential recovery was verified</label>
            <div className="tenant-removal-buttons">
              <Button variant="secondary" loading={busy} onClick={() => void resumePlan()}><FileCheck2 aria-hidden="true" /> Resume active plan</Button>
              <Button
                variant="danger"
                loading={busy}
                disabled={!backupSetId || attestationDigest.length !== 64 || !databaseRecovery || !credentialRecovery}
                onClick={() => void createPlan()}
              >Generate impact plan</Button>
            </div>
          </div>
        ) : null}
        {plan && !receipt ? (
          <div className="tenant-removal-manifest">
            <header><div><span>Server-generated impact manifest</span><h4>{tenant.display_name}</h4></div><Badge variant={plan.blockers.length ? "danger" : "warning"}>{plan.blockers.length ? "Blocked" : "Approval required"}</Badge></header>
            <p><strong>Expires:</strong> {new Date(plan.expires_at).toLocaleString()}</p>
            <p className="tenant-removal-digest"><strong>Digest:</strong> <code>{plan.manifest_digest}</code></p>
            {plan.blockers.length ? <Alert variant="danger"><strong>Removal is blocked.</strong><ul>{plan.blockers.map((blocker) => <li key={blocker.code}>{blocker.message} <code>{blocker.code}</code></li>)}</ul></Alert> : null}
            <div className="tenant-removal-impact-grid">
              <section><h5>Explicitly removed</h5><CountList values={plan.remove} /></section>
              <section><h5>Retained history</h5><CountList values={plan.retain} /></section>
            </div>
            <Alert variant="info">
              The immutable Google Customer ID remains reserved to this Customer. Re-registration requires fresh credentials, fresh read-only identity verification and explicit authorization.
            </Alert>
            <Input label={`Type ${expectedConfirmation}`} value={typedConfirmation} autoComplete="off" onChange={(event) => setTypedConfirmation(event.target.value)} />
            <Input label={ready ? "Re-enter password to execute" : "Password for recent reauthentication"} type="password" value={password} autoComplete="current-password" onChange={(event) => setPassword(event.target.value)} />
            {!ready ? (
              <Button variant="danger" loading={busy} disabled={plan.blockers.length > 0 || !password || typedConfirmation !== expectedConfirmation} onClick={() => void approve()}>
                Approve manifest ({plan.approval_count}/{plan.required_approvals})
              </Button>
            ) : (
              <Button variant="danger" loading={busy} disabled={!password || typedConfirmation !== expectedConfirmation} onClick={() => void execute()}>
                <AlertTriangle aria-hidden="true" /> Execute permanent local removal
              </Button>
            )}
            {approval && !approval.ready_to_execute ? <Alert variant="warning">Approval recorded. A distinct platform administrator must load and approve this same manifest before execution.</Alert> : null}
          </div>
        ) : null}
        {receipt ? (
          <div className="tenant-removal-receipt">
            <Alert variant={receipt.cleanup_status === "failed" ? "danger" : "success"}>
              <strong>Durable removal receipt recorded.</strong> Outcome: {receipt.outcome}. Credential cleanup: {receipt.cleanup_status}.
            </Alert>
            <p><strong>Receipt ID:</strong> <code>{receipt.receipt_id}</code></p>
            <CountList values={receipt.removed_counts} />
            <p>No Google API requests or external revocations were performed.</p>
          </div>
        ) : null}
      </Modal>
    </section>
  );
}
