import { CheckCircle2, KeyRound, RefreshCw, ShieldCheck, Upload, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import {
  cancelWorkspaceConnectionCandidate,
  createWorkspaceConnectionCandidate,
  importWorkspaceConnectionCandidateCredential,
  listWorkspaceConnectionCandidates,
  promoteWorkspaceConnectionCandidate,
  retryWorkspaceConnectionCandidateCleanup,
  selectWorkspaceConnectionCandidateExternalCredential,
  updateWorkspaceConnectionCandidate,
  verifyWorkspaceConnectionCandidateCapability,
  verifyWorkspaceConnectionCandidateIdentity
} from "../../api/client";
import { Button, IconButton } from "../../components/ui/Button";
import { Alert, Badge } from "../../components/ui/Feedback";
import type {
  WorkspaceConnectionCandidate,
  WorkspaceOnboardingManifest,
  WorkspaceTenant
} from "../../types";

interface WorkspaceConnectionReplacementProps {
  tenant: WorkspaceTenant;
  manifest: WorkspaceOnboardingManifest;
  onClose: () => void;
  onChanged: () => Promise<void>;
}

const workflowLabels: Record<WorkspaceConnectionCandidate["workflow"], string> = {
  credential_rotation: "Rotate credentials",
  administrator_change: "Change delegated administrator",
  connection_repair: "Repair connection",
  reconnect: "Reconnect tenant"
};

export function WorkspaceConnectionReplacement({
  tenant,
  manifest,
  onClose,
  onChanged
}: WorkspaceConnectionReplacementProps) {
  const [candidate, setCandidate] = useState<WorkspaceConnectionCandidate | null>(null);
  const [adminEmail, setAdminEmail] = useState("");
  const [credentialMode, setCredentialMode] = useState<"managed" | "external">("managed");
  const [credentialFile, setCredentialFile] = useState<File | null>(null);
  const [externalReference, setExternalReference] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setCandidate(null);
    setAdminEmail("");
    setError(null);
    setNotice(null);
    void listWorkspaceConnectionCandidates(tenant.id, controller.signal)
      .then((items) => {
        const open = items.find((item) => item.status === "draft" || item.status === "verified");
        if (open) {
          setCandidate(open);
          setAdminEmail(open.admin_subject_email);
        }
      })
      .catch((loadError) => {
        if ((loadError as Error).name !== "AbortError") setError((loadError as Error).message);
      });
    return () => controller.abort();
  }, [tenant.id]);

  const evidence = useMemo(
    () => new Map(candidate?.evidence.map((item) => [item.capability_key, item]) ?? []),
    [candidate]
  );
  const selectedCapabilities = manifest.capabilities.filter((item) =>
    candidate?.selected_capability_ids.includes(item.id)
  );
  const promotionReady = Boolean(
    candidate?.identity_verification_status === "verified" &&
      selectedCapabilities.every((item) => evidence.get(item.id)?.status === "verified")
  );

  async function run(label: string, operation: () => Promise<WorkspaceConnectionCandidate>) {
    setBusy(label);
    setError(null);
    setNotice(null);
    try {
      const next = await operation();
      setCandidate(next);
      setAdminEmail(next.admin_subject_email);
      return next;
    } catch (operationError) {
      setError((operationError as Error).message || "The replacement action failed.");
      return null;
    } finally {
      setBusy(null);
    }
  }

  async function create(workflow: WorkspaceConnectionCandidate["workflow"]) {
    const next = await run("create", () => createWorkspaceConnectionCandidate(tenant, workflow));
    if (next) setNotice("Candidate created. The active connection remains unchanged.");
  }

  async function saveConfiguration() {
    if (!candidate) return;
    const next = await run("save", () =>
      updateWorkspaceConnectionCandidate(candidate, { admin_subject_email: adminEmail })
    );
    if (next) setNotice("Candidate configuration saved; prior candidate evidence was invalidated.");
  }

  async function configureCredential() {
    if (!candidate) return;
    const operation =
      credentialMode === "managed"
        ? () => importWorkspaceConnectionCandidateCredential(candidate, credentialFile as File)
        : () =>
            selectWorkspaceConnectionCandidateExternalCredential(candidate, externalReference);
    const next = await run("credential", operation);
    if (next) {
      setCredentialFile(null);
      setNotice("Candidate credential validated in isolation. The active binding is unchanged.");
    }
  }

  async function promote() {
    if (!candidate) return;
    if (
      !window.confirm(
        "Promote this verified replacement? The active revision will change atomically."
      )
    )
      return;
    const next = await run("promote", () => promoteWorkspaceConnectionCandidate(candidate));
    if (next) {
      setNotice(
        next.cleanup_status === "failed"
          ? "Replacement promoted, but old managed credential cleanup needs attention."
          : "Replacement promoted successfully."
      );
      await onChanged();
    }
  }

  async function cancel() {
    if (!candidate || !window.confirm("Cancel this candidate and remove only its owned material?"))
      return;
    const next = await run("cancel", () => cancelWorkspaceConnectionCandidate(candidate));
    if (next) {
      setCandidate(null);
      setNotice("Candidate cancelled. The active connection was not changed.");
    }
  }

  return (
    <section className="replacement-workflow" aria-labelledby="replacement-title">
      <header className="replacement-heading">
        <div>
          <span>Secure connection management</span>
          <h3 id="replacement-title">{tenant.lifecycle_state === "disconnected" ? "Reconnect this tenant" : "Replace or repair the active connection"}</h3>
          <p>Prepare and verify an isolated candidate for revision {tenant.connection_config_revision}.</p>
        </div>
        <IconButton label="Close replacement workflow" icon={<X aria-hidden="true" />} onClick={onClose} />
      </header>
      {notice ? <Alert variant="success">{notice}</Alert> : null}
      {error ? <Alert variant="danger">{error}</Alert> : null}

      {!candidate ? (
        <div className="replacement-options">
          {(tenant.lifecycle_state === "disconnected"
            ? (["reconnect"] as WorkspaceConnectionCandidate["workflow"][])
            : (Object.keys(workflowLabels).filter((item) => item !== "reconnect") as WorkspaceConnectionCandidate["workflow"][])).map(
            (workflow) => (
              <button
                type="button"
                key={workflow}
                disabled={busy !== null || (workflow === "connection_repair" && tenant.connection_health === "healthy")}
                onClick={() => void create(workflow)}
              >
                <KeyRound aria-hidden="true" />
                <strong>{workflowLabels[workflow]}</strong>
                <span>
                  {workflow === "credential_rotation"
                    ? "Stage a managed upload or external reference."
                    : workflow === "administrator_change"
                      ? "Verify a new delegated subject with the existing credential."
                      : workflow === "connection_repair"
                        ? "Repair a degraded, failed, or stale active connection."
                        : "Verify a new binding against the retained immutable Google customer identity."}
                </span>
              </button>
            )
          )}
        </div>
      ) : (
        <div className="replacement-steps">
          <div className="replacement-status">
            <Badge variant={candidate.status === "promoted" ? "success" : "info"}>{candidate.status}</Badge>
            <span>{workflowLabels[candidate.workflow]}</span>
            <span>Candidate revision {candidate.revision}</span>
          </div>

          <section>
            <h4>1. Candidate configuration</h4>
            <Alert variant="info">{candidate.workflow === "reconnect" ? "The disconnected tenant remains unavailable until verified promotion commits." : "Ordinary Workspace operations continue to use the active configuration until promotion commits."}</Alert>
            <label>
              Delegated administrator
              <input type="email" value={adminEmail} disabled={candidate.status === "promoted"} onChange={(event) => setAdminEmail(event.target.value)} />
            </label>
            <Button variant="secondary" disabled={busy !== null || candidate.status === "promoted" || adminEmail === candidate.admin_subject_email} onClick={() => void saveConfiguration()}>
              Save administrator
            </Button>
            <fieldset disabled={busy !== null || candidate.status === "promoted"}>
              <legend>Replacement credential</legend>
              <label><input type="radio" checked={credentialMode === "managed"} onChange={() => setCredentialMode("managed")} />Managed JSON candidate</label>
              <label><input type="radio" checked={credentialMode === "external"} onChange={() => setCredentialMode("external")} />External provisioned reference</label>
            </fieldset>
            {credentialMode === "managed" ? (
              <label className="credential-upload"><Upload aria-hidden="true" /><strong>Service-account JSON</strong><span>Stored in isolated candidate storage and never returned.</span><input type="file" accept="application/json,.json" onChange={(event) => setCredentialFile(event.target.files?.[0] ?? null)} /></label>
            ) : (
              <label>External credential reference<input value={externalReference} onChange={(event) => setExternalReference(event.target.value)} /><small>WGASuite validates but never deletes externally managed files.</small></label>
            )}
            <Button variant="secondary" disabled={busy !== null || candidate.status === "promoted" || (credentialMode === "managed" ? !credentialFile : !externalReference.trim())} onClick={() => void configureCredential()}>
              Validate candidate credential
            </Button>
          </section>

          <section>
            <h4>2. Identity verification</h4>
            <p>One no-retry users.get must return the exact delegated administrator and existing immutable customer ID.</p>
            <Button loading={busy === "identity"} disabled={busy !== null || candidate.status === "promoted"} onClick={() => void run("identity", () => verifyWorkspaceConnectionCandidateIdentity(candidate))}>
              <ShieldCheck aria-hidden="true" /> Verify tenant identity
            </Button>
          </section>

          <section>
            <h4>3. Capability comparison</h4>
            <p>Every capability previously verified on the active revision must pass for this exact candidate revision.</p>
            <ul className="replacement-capabilities">
              {selectedCapabilities.map((capability) => {
                const result = evidence.get(capability.id);
                return <li key={capability.id}><span>{result?.status === "verified" ? <CheckCircle2 aria-hidden="true" /> : <RefreshCw aria-hidden="true" />}<strong>{capability.module_name}</strong><small>{result?.status ?? "Not tested"}</small></span><Button variant="secondary" size="sm" disabled={busy !== null || candidate.identity_verification_status !== "verified" || candidate.status === "promoted"} onClick={() => void run(capability.id, () => verifyWorkspaceConnectionCandidateCapability(candidate, capability.id))}>Run check</Button></li>;
              })}
            </ul>
          </section>

          <section>
            <h4>4. Review and promotion</h4>
            <dl className="onboarding-review">
              <div><dt>Active revision</dt><dd>{candidate.expected_active_revision}</dd></div>
              <div><dt>Candidate provider</dt><dd>{candidate.credential_ownership}</dd></div>
              <div><dt>Candidate OAuth client</dt><dd>{candidate.service_account_client_id}</dd></div>
              <div><dt>Identity evidence</dt><dd>{candidate.identity_verification_status}</dd></div>
              <div><dt>Cleanup</dt><dd>{candidate.cleanup_status ?? "After promotion"}</dd></div>
            </dl>
            <Alert variant="warning">Local replacement does not revoke a Google key, remove DWD authorization, or change administrator roles. Complete those steps manually only after verified promotion.</Alert>
            <div className="replacement-actions">
              {candidate.cleanup_status === "failed" ? (
                <Button
                  variant="secondary"
                  disabled={busy !== null}
                  onClick={() =>
                    void run("cleanup", () => retryWorkspaceConnectionCandidateCleanup(candidate))
                  }
                >
                  Retry safe local cleanup
                </Button>
              ) : null}
              <Button variant="secondary" disabled={busy !== null || candidate.status === "promoted"} onClick={() => void cancel()}>Cancel candidate</Button>
              <Button loading={busy === "promote"} disabled={busy !== null || !promotionReady || candidate.status === "promoted"} onClick={() => void promote()}>Promote verified candidate</Button>
            </div>
          </section>
        </div>
      )}
    </section>
  );
}
