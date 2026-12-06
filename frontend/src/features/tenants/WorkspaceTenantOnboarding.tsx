import {
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  Clipboard,
  ExternalLink,
  KeyRound,
  Loader2,
  Save,
  ShieldCheck,
  Upload
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import {
  activateWorkspaceOnboardingDraft,
  cancelWorkspaceOnboardingDraft,
  createWorkspaceOnboardingDraft,
  getWorkspaceOnboardingManifest,
  importWorkspaceOnboardingCredential,
  listWorkspaceOnboardingDrafts,
  selectWorkspaceOnboardingExternalCredential,
  updateWorkspaceOnboardingDraft,
  verifyWorkspaceOnboardingDraft
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert, Badge } from "../../components/ui/Feedback";
import type {
  Customer,
  Organization,
  User,
  WorkspaceOnboardingDraft,
  WorkspaceOnboardingManifest
} from "../../types";

const steps = ["Workspace", "Credentials", "Permissions", "Verify", "Activate"];

interface Props {
  currentUser: User;
  customers: Customer[];
  organizations: Organization[];
  onComplete: (organizationId: string) => void;
  onExit: () => void;
}

export function WorkspaceTenantOnboarding({
  currentUser,
  customers,
  organizations,
  onComplete,
  onExit
}: Props) {
  const [manifest, setManifest] = useState<WorkspaceOnboardingManifest | null>(null);
  const [drafts, setDrafts] = useState<WorkspaceOnboardingDraft[]>([]);
  const [draft, setDraft] = useState<WorkspaceOnboardingDraft | null>(null);
  const [step, setStep] = useState(1);
  const [setupPath, setSetupPath] = useState<"quick" | "guided">("quick");
  const [customerId, setCustomerId] = useState("");
  const [organizationId, setOrganizationId] = useState("");
  const [customerName, setCustomerName] = useState("");
  const [customerSlug, setCustomerSlug] = useState("");
  const [organizationName, setOrganizationName] = useState("");
  const [displayName, setDisplayName] = useState("Google Workspace");
  const [primaryDomain, setPrimaryDomain] = useState("");
  const [adminEmail, setAdminEmail] = useState("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [credentialMode, setCredentialMode] = useState<"managed" | "external">("managed");
  const [credentialFile, setCredentialFile] = useState<File | null>(null);
  const [externalReference, setExternalReference] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const [reregistrationConfirmation, setReregistrationConfirmation] = useState("");

  useEffect(() => {
    let active = true;
    Promise.all([getWorkspaceOnboardingManifest(), listWorkspaceOnboardingDrafts()])
      .then(([nextManifest, nextDrafts]) => {
        if (!active) return;
        setManifest(nextManifest);
        setDrafts(nextDrafts.filter((item) => item.status === "draft"));
      })
      .catch((loadError) => active && setError((loadError as Error).message));
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!draft) return;
    setSetupPath(draft.setup_path);
    setDisplayName(draft.display_name);
    setPrimaryDomain(draft.primary_domain ?? "");
    setAdminEmail(draft.admin_subject_email ?? "");
    setAcknowledged(draft.dwd_acknowledged);
    setCustomerId(draft.customer_id ?? "");
    setOrganizationId(draft.organization_id ?? "");
  }, [draft]);

  const visibleOrganizations = useMemo(
    () => organizations.filter((item) => item.customer_id === customerId),
    [customerId, organizations]
  );
  const canCreateCustomer = currentUser.role === "platform_admin";

  function selectDraft(next: WorkspaceOnboardingDraft) {
    setDraft(next);
    setStep(next.credentials_configured ? (next.dwd_acknowledged ? 4 : 3) : 2);
    setError(null);
  }

  async function createDraft() {
    setBusy(true);
    setError(null);
    try {
      const payload = customerId
        ? {
            setup_path: setupPath,
            customer_id: customerId,
            ...(organizationId
              ? { organization_id: organizationId }
              : { organization_name: organizationName.trim() })
          }
        : {
            setup_path: setupPath,
            customer_name: customerName.trim(),
            customer_slug: customerSlug.trim(),
            organization_name: organizationName.trim()
          };
      const next = await createWorkspaceOnboardingDraft(payload);
      setDraft(next);
      setStep(2);
    } catch (createError) {
      setError((createError as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function configureCredential() {
    if (!draft) return;
    setBusy(true);
    setError(null);
    try {
      const next =
        credentialMode === "managed"
          ? credentialFile
            ? await importWorkspaceOnboardingCredential(draft, credentialFile)
            : null
          : await selectWorkspaceOnboardingExternalCredential(draft, externalReference.trim());
      if (!next) throw new Error("Select a JSON service-account key file.");
      setDraft(next);
      setNotice("Credential candidate validated and isolated from active tenants.");
      setStep(3);
    } catch (credentialError) {
      setError((credentialError as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function savePermissions() {
    if (!draft) return;
    setBusy(true);
    setError(null);
    try {
      const next = await updateWorkspaceOnboardingDraft(draft.id, {
        revision: draft.revision,
        display_name: displayName.trim(),
        primary_domain: primaryDomain.trim(),
        admin_subject_email: adminEmail.trim(),
        dwd_acknowledged: acknowledged,
        optional_scope_ids: []
      });
      setDraft(next);
      setNotice("Draft saved. Acknowledgment is recorded but access is not yet verified.");
      setStep(4);
    } catch (saveError) {
      setError((saveError as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function verify() {
    if (!draft) return;
    setBusy(true);
    setError(null);
    try {
      const result = await verifyWorkspaceOnboardingDraft(draft);
      setDraft(result.draft);
      setNotice(result.message);
      setStep(5);
    } catch (verifyError) {
      setError((verifyError as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function activate() {
    if (!draft) return;
    setBusy(true);
    setError(null);
    try {
      const result = await activateWorkspaceOnboardingDraft(
        draft,
        reregistrationConfirmation.trim()
      );
      setNotice("Workspace tenant activated with its verified immutable identity.");
      onComplete(result.organization_id);
    } catch (activationError) {
      setError((activationError as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function cancel() {
    if (!draft || !window.confirm("Cancel this onboarding draft and remove its managed credential candidate?")) return;
    setBusy(true);
    try {
      await cancelWorkspaceOnboardingDraft(draft);
      setDraft(null);
      setStep(1);
      setNotice("Onboarding draft cancelled.");
      setDrafts((current) => current.filter((item) => item.id !== draft.id));
    } catch (cancelError) {
      setError((cancelError as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function copy(value: string, key: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(key);
      window.setTimeout(() => setCopied(null), 1400);
    } catch {
      setError("Clipboard access is unavailable. Select and copy the value manually.");
    }
  }

  return (
    <section className="tenant-onboarding" aria-label="Connect a Workspace tenant">
      {error ? <Alert variant="danger">{error}</Alert> : null}
      {notice ? <Alert variant="success">{notice}</Alert> : null}

      <nav className="onboarding-progress" aria-label="Onboarding progress">
        {steps.map((label, index) => {
          const number = index + 1;
          return (
            <button key={label} type="button" disabled={!draft || number > step} onClick={() => setStep(number)} aria-current={number === step ? "step" : undefined} className={number === step ? "active" : number < step ? "complete" : ""}>
              <span>{number < step ? <Check aria-hidden="true" /> : number}</span>{label}
            </button>
          );
        })}
      </nav>

      {step === 1 ? (
        <div className="onboarding-step">
          <header><h2>Workspace information</h2><p>Choose the shortest setup path and an authorized local customer context.</p></header>
          {drafts.length ? <div className="onboarding-resume"><strong>Resume an unfinished setup</strong>{drafts.map((item) => <button type="button" key={item.id} onClick={() => selectDraft(item)}><span>{item.organization_name ?? item.customer_name}</span><small>Saved {new Date(item.updated_at).toLocaleString()}</small><ArrowRight aria-hidden="true" /></button>)}</div> : null}
          <fieldset className="setup-paths"><legend>Setup path</legend><label><input type="radio" checked={setupPath === "quick"} onChange={() => setSetupPath("quick")} /><strong>Quick setup</strong><span>I already have a Google Cloud project and service account.</span></label><label><input type="radio" checked={setupPath === "guided"} onChange={() => setSetupPath("guided")} /><strong>Guided setup</strong><span>Show Google Cloud, API, key, and DWD instructions.</span></label></fieldset>
          <div className="onboarding-form-grid">
            <label>Customer<select value={customerId} onChange={(event) => { setCustomerId(event.target.value); setOrganizationId(""); }}><option value="">{canCreateCustomer ? "Create a new customer" : "Select a customer"}</option>{customers.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label>
            {customerId ? <label>Organization<select value={organizationId} onChange={(event) => setOrganizationId(event.target.value)}><option value="">Create a new organization</option>{visibleOrganizations.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}</select></label> : null}
            {!customerId && canCreateCustomer ? <><label>Customer name<input value={customerName} onChange={(event) => setCustomerName(event.target.value)} /></label><label>Customer slug<input value={customerSlug} onChange={(event) => setCustomerSlug(event.target.value)} /></label></> : null}
            {!organizationId ? <label>Organization name<input value={organizationName} onChange={(event) => setOrganizationName(event.target.value)} /></label> : null}
          </div>
        </div>
      ) : null}

      {step === 2 && draft ? (
        <div className="onboarding-step">
          <header><h2>Google Cloud and credentials</h2><p>Candidate credentials remain isolated until verified activation.</p></header>
          {setupPath === "guided" ? <div className="guided-instructions"><ol><li>Create or select a Google Cloud project.</li><li>Enable the Admin SDK API. Enable Gmail API only if Gmail delegation is required.</li><li>Create a service account and enable Domain-Wide Delegation.</li><li>Use a JSON key only when organization policy permits long-lived keys.</li></ol><a href={manifest?.google_cloud_console_url} target="_blank" rel="noreferrer">Open Google Cloud service accounts <ExternalLink aria-hidden="true" /></a></div> : null}
          <fieldset className="credential-modes"><legend>Credential provider</legend><label><input type="radio" checked={credentialMode === "managed"} onChange={() => setCredentialMode("managed")} />Secure managed JSON import</label><label><input type="radio" checked={credentialMode === "external"} onChange={() => setCredentialMode("external")} />Existing administrator-provisioned file</label></fieldset>
          {credentialMode === "managed" ? <label className="credential-upload"><Upload aria-hidden="true" /><strong>Service-account JSON</strong><span>The private key is validated server-side and never returned.</span><input type="file" accept="application/json,.json" onChange={(event) => setCredentialFile(event.target.files?.[0] ?? null)} /></label> : <label>External credential reference<input value={externalReference} onChange={(event) => setExternalReference(event.target.value)} placeholder="Administrator-provisioned reference" /><small>Available only for an existing organization. WGASuite never deletes external files.</small></label>}
        </div>
      ) : null}

      {step === 3 && draft ? (
        <div className="onboarding-step permissions-step">
          <header><h2>Authorize Domain-Wide Delegation</h2><p>Google Cloud and Workspace administrators complete different responsibilities.</p></header>
          <div className="responsibility-columns"><div><strong>Google Cloud administrator</strong><span>Enables APIs, creates the service account, and supplies its numeric OAuth client ID.</span></div><div><strong>Workspace Super Admin</strong><span>Authorizes that client ID and the exact scopes in Google Admin Console.</span></div></div>
          <div className="onboarding-form-grid"><label>Connection name<input value={displayName} onChange={(event) => setDisplayName(event.target.value)} /></label><label>Primary domain<input value={primaryDomain} onChange={(event) => setPrimaryDomain(event.target.value)} placeholder="example.com" /></label><label>Delegated administrator<input value={adminEmail} onChange={(event) => setAdminEmail(event.target.value)} type="email" placeholder="admin@example.com" /></label></div>
          <div className="copy-field"><span><small>Numeric OAuth client ID</small><strong>{draft.service_account_client_id ?? "Not available"}</strong></span><Button variant="secondary" size="sm" onClick={() => void copy(draft.service_account_client_id ?? "", "client")} disabled={!draft.service_account_client_id}><Clipboard aria-hidden="true" />{copied === "client" ? "Copied" : "Copy"}</Button></div>
          <section className="scope-list"><div><h3>Required read access</h3><Button variant="ghost" size="sm" onClick={() => void copy(manifest?.required_read_scopes.join(",") ?? "", "read")}><Clipboard aria-hidden="true" />{copied === "read" ? "Copied" : "Copy all"}</Button></div>{manifest?.required_read_scopes.map((scope) => <code key={scope}>{scope}</code>)}</section>
          <section className="scope-list optional"><div><h3>Optional write access</h3></div><p>Not requested by default. Grant later only for modules you intentionally use.</p>{manifest?.optional_write_scopes.map((scope) => <code key={scope}>{scope}</code>)}</section>
          <Alert variant="info"><strong>Acknowledgment does not prove access.</strong> The next step performs only the required read-only Directory verification.</Alert>
          <label className="acknowledgment"><input type="checkbox" checked={acknowledged} onChange={(event) => setAcknowledged(event.target.checked)} />I confirm that the numeric client ID and required read scope were entered in Google Workspace Domain-Wide Delegation.</label>
          <a href={manifest?.domain_wide_delegation_url} target="_blank" rel="noreferrer">Open Domain-Wide Delegation <ExternalLink aria-hidden="true" /></a>
        </div>
      ) : null}

      {step === 4 && draft ? <div className="onboarding-step verification-step"><header><h2>Verify connection and tenant identity</h2><p>WGASuite will make one bounded, read-only Directory users.get request with automatic retries disabled.</p></header><dl className="onboarding-review"><div><dt>Customer</dt><dd>{draft.customer_name}</dd></div><div><dt>Organization</dt><dd>{draft.organization_name}</dd></div><div><dt>Credential candidate</dt><dd>{draft.credentials_configured ? "Configured" : "Missing"}</dd></div><div><dt>Delegated administrator</dt><dd>{draft.admin_subject_email}</dd></div><div><dt>Verification</dt><dd><Badge variant={draft.verification_status === "verified" ? "success" : "warning"}>{draft.verification_status}</Badge></dd></div></dl><Alert variant="info">This probe proves only the required Directory user read for this administrator. Other modules and all write permissions remain untested.</Alert></div> : null}

      {step === 5 && draft ? <div className="onboarding-step activation-step"><CheckCircle2 aria-hidden="true" /><header><h2>Review and activate</h2><p>The credential candidate and immutable Google customer identity are verified for the current draft revision.</p></header><dl className="onboarding-review"><div><dt>Workspace</dt><dd>{draft.display_name}</dd></div><div><dt>Domain</dt><dd>{draft.primary_domain}</dd></div><div><dt>Identity evidence</dt><dd>Verified by Google Directory</dd></div><div><dt>Activation effect</dt><dd>Create or bind the local connector and promote only this credential candidate.</dd></div></dl>{draft.reregistration_required ? <Alert variant="warning"><strong>Reserved tenant identity.</strong> This activation re-registers a previously removed connector without restoring old credentials or operational state. Type <code>REREGISTER {draft.verified_google_customer_id}</code> to authorize the current reservation revision.<label>Re-registration confirmation<input value={reregistrationConfirmation} onChange={(event) => setReregistrationConfirmation(event.target.value)} autoComplete="off" /></label></Alert> : null}<Alert variant="warning">Activation changes local WGASuite state only. It does not modify Google Workspace, IAM, or Domain-Wide Delegation.</Alert></div> : null}

      <footer className="onboarding-actions">
        <Button variant="ghost" onClick={() => void cancel()} disabled={!draft || busy}>Cancel setup</Button>
        <div><Button variant="secondary" onClick={() => step > 1 ? setStep(step - 1) : onExit()} disabled={busy}><ArrowLeft aria-hidden="true" />Back</Button>{draft ? <Button variant="secondary" onClick={onExit} disabled={busy}><Save aria-hidden="true" />Save and exit</Button> : null}{step === 1 ? <Button onClick={() => void createDraft()} loading={busy} disabled={busy}>Continue <ArrowRight aria-hidden="true" /></Button> : step === 2 ? <Button onClick={() => void configureCredential()} loading={busy} disabled={busy || (credentialMode === "managed" ? !credentialFile : !externalReference.trim())}><KeyRound aria-hidden="true" />Validate credential</Button> : step === 3 ? <Button onClick={() => void savePermissions()} loading={busy} disabled={busy || !acknowledged || !primaryDomain.trim() || !adminEmail.trim()}>Continue to verification <ArrowRight aria-hidden="true" /></Button> : step === 4 ? <Button onClick={() => void verify()} loading={busy} disabled={busy || !draft?.credentials_configured}><ShieldCheck aria-hidden="true" />Verify read-only access</Button> : <Button onClick={() => void activate()} loading={busy} disabled={busy || draft?.verification_status !== "verified" || (draft.reregistration_required && reregistrationConfirmation.trim() !== `REREGISTER ${draft.verified_google_customer_id}`)}>Activate tenant <Check aria-hidden="true" /></Button>}</div>
      </footer>
      {busy ? <span className="sr-only" aria-live="polite"><Loader2 />Working</span> : null}
    </section>
  );
}
