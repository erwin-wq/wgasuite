import { AlertTriangle, Check, Copy, Plus, RefreshCw, UserPlus } from "lucide-react";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceUserCreation,
  listGoogleWorkspaceDomains,
  listGoogleWorkspaceOrganizationalUnits,
  previewGoogleWorkspaceUserCreation,
  reconcileGoogleWorkspaceUserCreation
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Select } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  ConnectorConfig,
  GoogleWorkspaceDomain,
  GoogleWorkspaceOrganizationalUnitTreeNode,
  GoogleWorkspaceUserCreationPreview
} from "../../types";
import { DIRECTORY_USER_WRITE_SCOPE } from "./scopes";

const PASSWORD_ALPHABET =
  "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%&*+-=?";
const PROTECTED_GUESTS_PATH = "/Workspace Guests";

interface UserCreationProps {
  organizationId: string;
  connectorConfig: ConnectorConfig | null;
  canCreate: boolean;
  onCreated: (primaryEmail: string) => void;
}

interface OrganizationalUnitOption {
  id: string;
  path: string;
}

function flattenOrganizationalUnits(
  roots: GoogleWorkspaceOrganizationalUnitTreeNode[]
): OrganizationalUnitOption[] {
  const result: OrganizationalUnitOption[] = [];
  const visit = (unit: GoogleWorkspaceOrganizationalUnitTreeNode) => {
    if (
      unit.path !== PROTECTED_GUESTS_PATH &&
      !unit.path.startsWith(`${PROTECTED_GUESTS_PATH}/`)
    ) {
      result.push({ id: unit.id, path: unit.path });
    }
    unit.children.forEach(visit);
  };
  roots.forEach(visit);
  return result.sort((left, right) => left.path.localeCompare(right.path));
}

function generateInitialPassword(length = 24): string {
  const values = new Uint32Array(length);
  crypto.getRandomValues(values);
  return Array.from(values, (value) => PASSWORD_ALPHABET[value % PASSWORD_ALPHABET.length]).join("");
}

function creationError(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "The account could not be created safely. Refresh the tenant data and review a new preview.";
  }
  if (["missing_scope_or_permission", "delegation_rejected", "google_forbidden"].includes(error.code ?? "")) {
    return `Google denied user creation. Verify ${DIRECTORY_USER_WRITE_SCOPE} is authorized and that the configured delegated subject is a super administrator.`;
  }
  if (error.code === "google_user_create_address_conflict") {
    return "That address is already used by a Google Workspace user or alias.";
  }
  if (error.code === "google_user_create_deleted_conflict") {
    return "A recently deleted Google account still claims that address. Resolve it in Google Admin before creating a user.";
  }
  if (["google_user_create_confirmation_expired", "google_user_create_confirmation_used", "google_user_create_state_changed"].includes(error.code ?? "")) {
    return "The protected preview expired, was already used, or no longer matches tenant state. Close and review a new operation.";
  }
  return error.message;
}

export function UserCreation({
  organizationId,
  connectorConfig,
  canCreate,
  onCreated
}: UserCreationProps) {
  const [open, setOpen] = useState(false);
  const [loadingInventory, setLoadingInventory] = useState(false);
  const [busy, setBusy] = useState(false);
  const [domains, setDomains] = useState<GoogleWorkspaceDomain[]>([]);
  const [orgUnits, setOrgUnits] = useState<OrganizationalUnitOption[]>([]);
  const [givenName, setGivenName] = useState("");
  const [familyName, setFamilyName] = useState("");
  const [localPart, setLocalPart] = useState("");
  const [domainName, setDomainName] = useState("");
  const [orgUnitId, setOrgUnitId] = useState("");
  const [password, setPassword] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceUserCreationPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const firstInput = useRef<HTMLInputElement>(null);

  const primaryEmail = useMemo(
    () => `${localPart.trim().toLowerCase()}@${domainName}`,
    [domainName, localPart]
  );
  const connected = connectorConfig?.status === "connected";
  const formComplete = Boolean(
    givenName.trim() &&
      familyName.trim() &&
      localPart.trim() &&
      domainName &&
      orgUnitId &&
      password.length >= 8
  );

  useEffect(() => {
    return () => controller.current?.abort();
  }, []);

  useEffect(() => {
    controller.current?.abort();
    setOpen(false);
    clearSensitiveState();
    setSuccess(null);
  }, [organizationId]);

  function clearSensitiveState() {
    setPassword("");
    setPreview(null);
    setCopied(false);
  }

  function reset() {
    clearSensitiveState();
    setGivenName("");
    setFamilyName("");
    setLocalPart("");
    setDomainName("");
    setOrgUnitId("");
    setDomains([]);
    setOrgUnits([]);
    setError(null);
  }

  function close() {
    if (busy) return;
    controller.current?.abort();
    controller.current = null;
    setOpen(false);
    reset();
  }

  async function openDialog() {
    setSuccess(null);
    setOpen(true);
    setLoadingInventory(true);
    setError(null);
    setPassword(generateInitialPassword());
    const nextController = new AbortController();
    controller.current?.abort();
    controller.current = nextController;
    try {
      const [domainInventory, hierarchy] = await Promise.all([
        listGoogleWorkspaceDomains(organizationId, nextController.signal),
        listGoogleWorkspaceOrganizationalUnits(organizationId, nextController.signal)
      ]);
      const eligibleDomains = domainInventory.domains.filter(
        (domain) => domain.verified === true && ["primary", "secondary"].includes(domain.kind)
      );
      const eligibleOrgUnits = flattenOrganizationalUnits(hierarchy.roots);
      setDomains(eligibleDomains);
      setOrgUnits(eligibleOrgUnits);
      setDomainName(eligibleDomains[0]?.name ?? "");
      setOrgUnitId(eligibleOrgUnits.find((unit) => unit.path === "/")?.id ?? eligibleOrgUnits[0]?.id ?? "");
      if (eligibleDomains.length === 0 || eligibleOrgUnits.length === 0) {
        setError("No verified domain or eligible Organizational Unit is available for creation.");
      }
    } catch (loadError) {
      if (!nextController.signal.aborted) setError(creationError(loadError));
    } finally {
      if (controller.current === nextController) {
        controller.current = null;
        setLoadingInventory(false);
      }
    }
  }

  async function requestPreview(event: FormEvent) {
    event.preventDefault();
    if (!formComplete || busy) return;
    setBusy(true);
    setError(null);
    try {
      const result = await previewGoogleWorkspaceUserCreation(organizationId, {
        given_name: givenName.trim(),
        family_name: familyName.trim(),
        primary_email: primaryEmail,
        domain_name: domainName,
        org_unit_id: orgUnitId,
        change_password_at_next_login: true
      });
      setPreview(result);
    } catch (requestError) {
      setError(creationError(requestError));
    } finally {
      setBusy(false);
    }
  }

  async function confirmCreation() {
    if (!preview || !password || busy) return;
    if (Date.parse(preview.expires_at) <= Date.now()) {
      clearSensitiveState();
      setError("The protected preview expired. Close this dialog and review a new operation.");
      return;
    }
    const transientPassword = password;
    setPassword("");
    setCopied(false);
    setBusy(true);
    setError(null);
    try {
      const result = await executeGoogleWorkspaceUserCreation(
        organizationId,
        preview.confirmation_token,
        transientPassword
      );
      setSuccess(result.message);
      setOpen(false);
      reset();
      onCreated(result.primary_email);
    } catch (requestError) {
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        try {
          const result = await reconcileGoogleWorkspaceUserCreation(
            organizationId,
            preview.confirmation_token
          );
          setError(result.message);
        } catch (reconciliationError) {
          setError(creationError(reconciliationError));
        }
      } else {
        setError(creationError(requestError));
      }
    } finally {
      setBusy(false);
    }
  }

  async function copyPassword() {
    if (!password) return;
    await navigator.clipboard.writeText(password);
    setCopied(true);
  }

  return (
    <>
      {canCreate ? (
        <Button
          ref={trigger}
          onClick={() => void openDialog()}
          disabled={!connected}
          title={!connected ? "Connect Google Workspace before creating a user" : undefined}
        >
          <UserPlus aria-hidden="true" /> Create user
        </Button>
      ) : null}
      {success ? <Alert variant="success" title="User created">{success}</Alert> : null}
      <Modal
        open={open}
        onClose={close}
        title="Create Google Workspace user"
        description="Review one standard account creation. WGASuite never stores the initial password."
        initialFocusRef={firstInput}
        restoreFocusRef={trigger}
        closeDisabled={busy}
        className="user-create-modal"
        footer={preview ? (
          <>
            <Button variant="secondary" onClick={() => { setPreview(null); setError(null); }} disabled={busy}>Back</Button>
            <Button onClick={() => void confirmCreation()} loading={busy} disabled={!password}>Confirm and create once</Button>
          </>
        ) : undefined}
      >
        {loadingInventory ? <p role="status">Loading verified domains and Organizational Units…</p> : null}
        {!loadingInventory && !preview ? (
          <form className="user-create-form" onSubmit={(event) => void requestPreview(event)}>
            <div className="user-create-name-grid">
              <Input ref={firstInput} label="Given name" value={givenName} maxLength={60} required onChange={(event) => setGivenName(event.target.value)} />
              <Input label="Family name" value={familyName} maxLength={60} required onChange={(event) => setFamilyName(event.target.value)} />
            </div>
            <div className="user-create-email-grid">
              <Input label="Username" value={localPart} maxLength={64} required autoCapitalize="none" onChange={(event) => setLocalPart(event.target.value.replace(/@.*/, ""))} />
              <Select label="Verified domain" value={domainName} required onChange={(event) => setDomainName(event.target.value)} options={domains.map((domain) => ({ value: domain.name, label: domain.name }))} />
            </div>
            <Select label="Organizational Unit" value={orgUnitId} required onChange={(event) => setOrgUnitId(event.target.value)} options={orgUnits.map((unit) => ({ value: unit.id, label: unit.path }))} />
            <div className="user-create-password">
              <Input label="One-time initial password" value={password} readOnly autoComplete="new-password" hint="Shown only in this dialog. Save it securely before confirming; it cannot be recovered from WGASuite." />
              <Button variant="secondary" onClick={() => void copyPassword()} disabled={!password}>{copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}{copied ? "Copied" : "Copy"}</Button>
              <Button variant="ghost" onClick={() => { setPassword(generateInitialPassword()); setCopied(false); }}><RefreshCw aria-hidden="true" /> Regenerate</Button>
            </div>
            <Alert variant="warning" title="External effects">
              Google tenant policy may automatically assign licenses, services, or billing. The account must change this password at first sign-in.
            </Alert>
            {error ? <Alert variant="danger">{error}</Alert> : null}
            <div className="user-create-form-actions">
              <Button variant="secondary" onClick={close}>Cancel</Button>
              <Button type="submit" loading={busy} disabled={!formComplete}><Plus aria-hidden="true" /> Review creation</Button>
            </div>
          </form>
        ) : null}
        {preview ? (
          <div className="user-create-preview">
            <dl>
              <div><dt>Account</dt><dd>{preview.primary_email}</dd></div>
              <div><dt>Name</dt><dd>{preview.given_name} {preview.family_name}</dd></div>
              <div><dt>Organizational Unit</dt><dd>{preview.org_unit_path}</dd></div>
              <div><dt>First sign-in</dt><dd>Password change required</dd></div>
            </dl>
            <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />} title="One irreversible submission">
              {preview.effect} If the result is uncertain, WGASuite reconciles with read-only requests and never retries the write automatically.
            </Alert>
            {!password ? <Alert variant="danger">The initial password is no longer available. Close and review a new operation.</Alert> : null}
            {error ? <Alert variant="danger">{error}</Alert> : null}
          </div>
        ) : null}
      </Modal>
    </>
  );
}
