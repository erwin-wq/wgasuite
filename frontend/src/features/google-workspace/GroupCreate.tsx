import { AlertTriangle, AtSign, ChevronDown, ChevronRight, Plus } from "lucide-react";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceGroupCreate,
  getGoogleWorkspaceGroupChangeDomains,
  previewGoogleWorkspaceGroupCreate,
  reauthenticateGoogleWorkspaceGroupCreate,
  reconcileGoogleWorkspaceGroupChange
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Select, Textarea } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceGroupChangeReconciliationResult,
  GoogleWorkspaceGroupCreatePreview
} from "../../types";
import { GroupChangeUnknownResolution, type UnresolvedGroupChange } from "./GroupChangeUnknownResolution";
import { groupChangeError, GROUP_NAME_MAX_LENGTH, GROUP_DESCRIPTION_MAX_LENGTH } from "./groupChangeErrors";

interface GroupCreateProps {
  organizationId: string;
  canMutate: boolean;
  onOpenGroup: (email: string) => void;
}

const LOCAL_PART_PATTERN = /^[a-z0-9_'-]+(?:\.[a-z0-9_'-]+)*$/;

/** Guarded creation of one Google group: form → reauthentication → preview → typed confirmation. */
export function GroupCreate({ organizationId, canMutate, onOpenGroup }: GroupCreateProps) {
  const [open, setOpen] = useState(false);
  const [domains, setDomains] = useState<string[]>([]);
  const [domainsLoading, setDomainsLoading] = useState(false);
  const [localPart, setLocalPart] = useState("");
  const [domain, setDomain] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [password, setPassword] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceGroupCreatePreview | null>(null);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [created, setCreated] = useState<{ email: string; message: string } | null>(null);
  const [notice, setNotice] = useState<{ variant: "warning" | "info"; message: string } | null>(null);
  const [unresolved, setUnresolved] = useState<UnresolvedGroupChange | null>(null);
  const [earlierOpen, setEarlierOpen] = useState(false);
  const inFlight = useRef(false);
  const generation = useRef(0);
  const trigger = useRef<HTMLButtonElement>(null);
  const firstField = useRef<HTMLInputElement>(null);

  useEffect(() => {
    generation.current += 1;
    setOpen(false);
    setPreview(null);
    setCreated(null);
    setNotice(null);
    setUnresolved(null);
  }, [organizationId]);

  const normalizedLocal = localPart.trim().toLowerCase();
  const email = normalizedLocal && domain ? `${normalizedLocal}@${domain}` : "";
  const localValid = normalizedLocal.length <= 64 && LOCAL_PART_PATTERN.test(normalizedLocal);
  const formReady =
    Boolean(email) &&
    localValid &&
    name.trim().length > 0 &&
    name.trim().length <= GROUP_NAME_MAX_LENGTH &&
    description.length <= GROUP_DESCRIPTION_MAX_LENGTH &&
    password.length > 0;
  const values = useMemo(
    () => ({ email, name: name.trim(), description: description.trim() || null }),
    [description, email, name]
  );

  async function openDialog() {
    if (!canMutate) return;
    const current = generation.current + 1;
    generation.current = current;
    setOpen(true);
    setPreview(null);
    setTyped("");
    setError(null);
    setDomainsLoading(true);
    try {
      const result = await getGoogleWorkspaceGroupChangeDomains(organizationId);
      if (generation.current !== current) return;
      setDomains(result.eligible_domains);
      setDomain((value) => (value && result.eligible_domains.includes(value) ? value : result.eligible_domains[0] ?? ""));
    } catch (requestError) {
      if (generation.current === current) setError(groupChangeError(requestError));
    } finally {
      if (generation.current === current) setDomainsLoading(false);
    }
  }

  function closeDialog() {
    if (busy) return;
    generation.current += 1;
    setOpen(false);
    setPreview(null);
    setTyped("");
    setPassword("");
    setError(null);
  }

  function resetForm() {
    setLocalPart("");
    setName("");
    setDescription("");
    setPassword("");
    setTyped("");
    setPreview(null);
  }

  async function requestPreview(event: FormEvent) {
    event.preventDefault();
    if (!formReady || busy || inFlight.current) return;
    inFlight.current = true;
    const current = generation.current + 1;
    generation.current = current;
    const transientPassword = password;
    setPassword("");
    setBusy(true);
    setError(null);
    try {
      const grant = await reauthenticateGoogleWorkspaceGroupCreate(organizationId, {
        ...values,
        password: transientPassword
      });
      if (generation.current !== current) return;
      const result = await previewGoogleWorkspaceGroupCreate(organizationId, {
        ...values,
        reauthentication_token: grant.reauthentication_token
      });
      if (generation.current === current) setPreview(result);
    } catch (requestError) {
      if (generation.current === current) setError(groupChangeError(requestError));
    } finally {
      inFlight.current = false;
      if (generation.current === current) setBusy(false);
    }
  }

  async function confirmCreate() {
    if (!preview || typed.trim() !== preview.typed_confirmation || busy || inFlight.current) return;
    inFlight.current = true;
    const current = generation.current + 1;
    generation.current = current;
    const approved = preview;
    setBusy(true);
    setError(null);
    setNotice(null);
    setUnresolved(null);
    try {
      const result = await executeGoogleWorkspaceGroupCreate(organizationId, {
        email: approved.email,
        name: approved.name,
        description: approved.description,
        confirmation_token: approved.confirmation_token,
        typed_confirmation: typed.trim()
      });
      if (generation.current !== current) return;
      setCreated({ email: result.primary_email, message: result.message });
      resetForm();
      setOpen(false);
    } catch (requestError) {
      if (generation.current !== current) return;
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        // The approval was consumed: never offer it (or its typed confirmation) again.
        setPreview(null);
        setTyped("");
        let outcome: { variant: "warning" | "info"; message: string };
        let stillUnknown: UnresolvedGroupChange | null = null;
        try {
          const result = await reconcileGoogleWorkspaceGroupChange(organizationId, approved.confirmation_token);
          outcome = {
            variant: result.status === "observed_not_applied" ? "info" : "warning",
            message: `${result.message} Reference: ${result.correlation_id}.`
          };
          if (result.status === "unknown") {
            stillUnknown = { correlationId: result.correlation_id, operation: "group_create", target: approved.email };
          }
        } catch (reconciliationError) {
          outcome = {
            variant: "warning",
            message: `The outcome remains unknown and was not resubmitted. ${groupChangeError(reconciliationError)}`
          };
          if (requestError.correlationId) {
            stillUnknown = { correlationId: requestError.correlationId, operation: "group_create", target: approved.email };
          }
        }
        if (generation.current !== current) return;
        resetForm();
        setOpen(false);
        setNotice(outcome);
        setUnresolved(stillUnknown);
      } else {
        setError(groupChangeError(requestError));
      }
    } finally {
      inFlight.current = false;
      if (generation.current === current) setBusy(false);
    }
  }

  function handleResolved(result: GoogleWorkspaceGroupChangeReconciliationResult) {
    setUnresolved(null);
    setEarlierOpen(false);
    setNotice({
      variant: result.status === "observed_not_applied" ? "info" : "warning",
      message: `${result.message} Reference: ${result.correlation_id}.`
    });
  }

  if (!canMutate) return null;

  return (
    <div className="group-create">
      <Button ref={trigger} variant="secondary" onClick={() => void openDialog()}>
        <Plus aria-hidden="true" /> Create group
      </Button>
      {created ? (
        <Alert variant="success" title="Group created">
          {created.message}{" "}
          <Button
            className="group-create-open"
            size="sm"
            variant="ghost"
            onClick={() => { onOpenGroup(created.email); setCreated(null); }}
          >
            Open {created.email}
          </Button>
        </Alert>
      ) : null}
      {notice ? <Alert variant={notice.variant}>{notice.message}</Alert> : null}
      {unresolved ? (
        <GroupChangeUnknownResolution
          key={unresolved.correlationId}
          organizationId={organizationId}
          change={unresolved}
          onResolved={handleResolved}
          onDismiss={() => setUnresolved(null)}
        />
      ) : null}
      {!unresolved ? (
        <div className="group-alias-earlier-unknown">
          <Button
            size="sm"
            variant="ghost"
            aria-expanded={earlierOpen}
            aria-controls={earlierOpen ? "group-change-earlier-unknown-panel" : undefined}
            onClick={() => setEarlierOpen((value) => !value)}
          >
            {earlierOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
            Resolve an earlier unknown group change
          </Button>
          {earlierOpen ? (
            <div id="group-change-earlier-unknown-panel">
              <GroupChangeUnknownResolution
                organizationId={organizationId}
                onResolved={handleResolved}
                onDismiss={() => setEarlierOpen(false)}
              />
            </div>
          ) : null}
        </div>
      ) : null}

      <Modal
        open={open}
        onClose={closeDialog}
        title="Create group"
        description="Create one new, empty Google group on a verified domain of this tenant."
        initialFocusRef={firstField}
        restoreFocusRef={trigger}
        closeDisabled={busy}
        className="group-change-modal"
        footer={preview ? <>
          <Button variant="secondary" onClick={() => { setPreview(null); setTyped(""); }} disabled={busy}>Back</Button>
          <Button loading={busy} loadingLabel="Creating group" disabled={typed.trim() !== preview.typed_confirmation} onClick={() => void confirmCreate()}>
            Create one group
          </Button>
        </> : undefined}
      >
        {!preview ? (
          <form className="user-alias-form" onSubmit={(event) => void requestPreview(event)}>
            <div className="user-alias-address-fields">
              <Input
                ref={firstField}
                label="Group address (local part)"
                required
                autoComplete="off"
                spellCheck={false}
                value={localPart}
                maxLength={64}
                onChange={(event) => setLocalPart(event.target.value)}
                leadingIcon={<AtSign />}
                error={localPart.trim() && !localValid ? "Use letters, digits, dashes, underscores, apostrophes and single periods." : undefined}
              />
              <Select
                label="Verified domain or domain alias"
                required
                value={domain}
                disabled={domainsLoading}
                onChange={(event) => setDomain(event.target.value)}
                options={domains.map((value) => ({ value, label: `@${value}` }))}
              />
            </div>
            <Input
              label="Group name"
              required
              autoComplete="off"
              value={name}
              maxLength={GROUP_NAME_MAX_LENGTH}
              hint={`At most ${GROUP_NAME_MAX_LENGTH} characters.`}
              onChange={(event) => setName(event.target.value)}
            />
            <Textarea
              label="Description"
              optional
              value={description}
              maxLength={GROUP_DESCRIPTION_MAX_LENGTH}
              rows={3}
              onChange={(event) => setDescription(event.target.value)}
            />
            <Input
              label="Your WGASuite password"
              type="password"
              required
              autoComplete="current-password"
              value={password}
              hint="Creating a group requires recent reauthentication bound to this exact group."
              onChange={(event) => setPassword(event.target.value)}
            />
            {!domainsLoading && domains.length === 0 && !error ? (
              <Alert variant="info">No verified domain is available for new groups in this tenant.</Alert>
            ) : null}
            {error ? <Alert variant="danger">{error}</Alert> : null}
            <div className="user-profile-form-actions">
              <Button variant="secondary" onClick={closeDialog} disabled={busy}>Cancel</Button>
              <Button type="submit" loading={busy} loadingLabel="Checking address" disabled={!formReady}>Review creation</Button>
            </div>
          </form>
        ) : (
          <div className="user-profile-preview">
            <dl className="user-alias-preview">
              <div><dt>Address</dt><dd>{preview.email}</dd></div>
              <div><dt>Name</dt><dd>{preview.name}</dd></div>
              <div><dt>Description</dt><dd>{preview.description ?? "None"}</dd></div>
            </dl>
            <ul className="group-change-checks" aria-label="Checks passed">
              {preview.checks.map((check) => <li key={check}>{check}</li>)}
            </ul>
            <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />}>
              {preview.effect} Exactly one Google write is submitted without automatic retries. This approval expires at {new Date(preview.expires_at).toLocaleTimeString()}.
            </Alert>
            <Input
              label={`Type ${preview.typed_confirmation} to confirm`}
              autoComplete="off"
              spellCheck={false}
              value={typed}
              onChange={(event) => setTyped(event.target.value)}
            />
            {error ? <Alert variant="danger">{error}</Alert> : null}
          </div>
        )}
      </Modal>
    </div>
  );
}
