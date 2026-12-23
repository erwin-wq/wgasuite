import { AlertTriangle, AtSign, Pencil } from "lucide-react";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceUserProfileUpdate,
  executeGoogleWorkspaceUserRename,
  previewGoogleWorkspaceUserProfileUpdate,
  previewGoogleWorkspaceUserRename,
  reconcileGoogleWorkspaceUserUpdate
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Textarea } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceUser,
  GoogleWorkspaceUserProfileChanges,
  GoogleWorkspaceUserProfileUpdatePreview,
  GoogleWorkspaceUserRenamePreview
} from "../../types";
import {
  EARLIER_UNKNOWN_USER_CHANGE_HINT,
  unknownUserChangeReference
} from "./googleWorkspaceUserPresentation";

interface UserProfileManagementProps {
  organizationId: string;
  user: GoogleWorkspaceUser;
  canMutate: boolean;
  onRefreshById: (userId: string) => Promise<void>;
}

type ProfileForm = {
  given_name: string;
  family_name: string;
  job_title: string;
  department: string;
  organization_name: string;
  work_location: string;
  manager_email: string;
  work_phones: string;
  work_emails: string;
};

const FIELD_LABELS: Record<string, string> = {
  given_name: "Given name",
  family_name: "Family name",
  job_title: "Job title",
  department: "Department",
  organization_name: "Organization",
  work_location: "Work location",
  manager_email: "Manager",
  work_phones: "Work telephone numbers",
  work_emails: "Additional work emails"
};

function value(user: GoogleWorkspaceUser, field: keyof ProfileForm): string {
  const profile = user.profile;
  if (!profile) return "";
  const mapping = {
    given_name: profile.first_name,
    family_name: profile.last_name,
    job_title: profile.job_title,
    department: profile.department,
    organization_name: profile.organization_name,
    work_location: profile.organization_location,
    manager_email: profile.manager
  };
  if (field === "work_phones") {
    return profile.work_phones.items.map((item) => item.value).join("\n");
  }
  if (field === "work_emails") {
    return profile.work_emails.items.map((item) => item.value).join("\n");
  }
  const item = mapping[field];
  return item.status === "available" && typeof item.value === "string" ? item.value : "";
}

function initialProfile(user: GoogleWorkspaceUser): ProfileForm {
  return {
    given_name: value(user, "given_name"),
    family_name: value(user, "family_name"),
    job_title: value(user, "job_title"),
    department: value(user, "department"),
    organization_name: value(user, "organization_name"),
    work_location: value(user, "work_location"),
    manager_email: value(user, "manager_email"),
    work_phones: value(user, "work_phones"),
    work_emails: value(user, "work_emails")
  };
}

function lines(input: string): string[] {
  return input.split("\n").map((item) => item.trim()).filter(Boolean);
}

function updateError(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "The protected user update could not be completed safely.";
  }
  if (error.code === "google_user_admin_protected") {
    return "This account has administrator evidence and is protected from this workflow.";
  }
  if (error.code === "google_user_update_ambiguous_profile") {
    return "Google returned multiple profile records without a safe unique selection. No change was made.";
  }
  if (error.code === "google_user_update_confirmation_used") {
    return `The protected preview is no longer available. Refresh and review a new operation. ${EARLIER_UNKNOWN_USER_CHANGE_HINT}`;
  }
  if (
    [
      "google_user_update_state_changed",
      "google_user_update_confirmation_expired"
    ].includes(error.code ?? "")
  ) {
    return "The user or protected preview changed. Refresh and review a new operation.";
  }
  return error.message;
}

function display(valueToDisplay: string | string[] | null): string {
  if (Array.isArray(valueToDisplay)) return valueToDisplay.join(", ") || "None";
  return valueToDisplay || "Not configured";
}

export function UserProfileManagement({
  organizationId,
  user,
  canMutate,
  onRefreshById
}: UserProfileManagementProps) {
  const [profileOpen, setProfileOpen] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const [form, setForm] = useState<ProfileForm>(() => initialProfile(user));
  const [profilePreview, setProfilePreview] = useState<GoogleWorkspaceUserProfileUpdatePreview | null>(null);
  const [renamePreview, setRenamePreview] = useState<GoogleWorkspaceUserRenamePreview | null>(null);
  const [newEmail, setNewEmail] = useState("");
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const profileTrigger = useRef<HTMLButtonElement>(null);
  const renameTrigger = useRef<HTMLButtonElement>(null);
  const firstProfileField = useRef<HTMLInputElement>(null);
  const renameField = useRef<HTMLInputElement>(null);
  const requestGeneration = useRef(0);

  const changes = useMemo<GoogleWorkspaceUserProfileChanges>(() => {
    const original = initialProfile(user);
    const result: GoogleWorkspaceUserProfileChanges = {};
    (Object.keys(form) as (keyof ProfileForm)[]).forEach((field) => {
      if (form[field] === original[field]) return;
      if (field === "work_phones" || field === "work_emails") {
        result[field] = lines(form[field]);
      } else if (field === "given_name" || field === "family_name") {
        result[field] = form[field].trim();
      } else {
        result[field] = form[field].trim() || null;
      }
    });
    return result;
  }, [form, user]);

  useEffect(() => {
    requestGeneration.current += 1;
    setProfileOpen(false);
    setRenameOpen(false);
    setForm(initialProfile(user));
    setProfilePreview(null);
    setRenamePreview(null);
    setNewEmail("");
    setTypedConfirmation("");
    setError(null);
  }, [organizationId, user]);

  function resetDialogs() {
    setProfileOpen(false);
    setRenameOpen(false);
    setProfilePreview(null);
    setRenamePreview(null);
    setTypedConfirmation("");
    setError(null);
  }

  function closeAll() {
    if (busy) return;
    requestGeneration.current += 1;
    resetDialogs();
  }

  async function requestProfilePreview(event: FormEvent) {
    event.preventDefault();
    if (busy || Object.keys(changes).length === 0) return;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    setBusy(true);
    setError(null);
    try {
      const result = await previewGoogleWorkspaceUserProfileUpdate(
        organizationId,
        user.id,
        changes
      );
      if (requestGeneration.current === generation) setProfilePreview(result);
    } catch (requestError) {
      if (requestGeneration.current === generation) setError(updateError(requestError));
    } finally {
      if (requestGeneration.current === generation) setBusy(false);
    }
  }

  async function confirmProfile() {
    if (!profilePreview || busy) return;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    setBusy(true);
    setError(null);
    try {
      const result = await executeGoogleWorkspaceUserProfileUpdate(
        organizationId,
        profilePreview.confirmation_token,
        changes
      );
      if (requestGeneration.current === generation) {
        setSuccess(result.message);
        resetDialogs();
        setBusy(false);
        await onRefreshById(user.id);
      }
    } catch (requestError) {
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        try {
          const result = await reconcileGoogleWorkspaceUserUpdate(
            organizationId,
            profilePreview.confirmation_token,
            { changes }
          );
          if (requestGeneration.current === generation) {
            setError(result.message + (
              result.status === "unknown" ? unknownUserChangeReference(requestError.correlationId) : ""
            ));
          }
        } catch (reconciliationError) {
          if (requestGeneration.current === generation) {
            setError(updateError(reconciliationError) + unknownUserChangeReference(requestError.correlationId));
          }
        }
      } else {
        if (requestGeneration.current === generation) setError(updateError(requestError));
      }
    } finally {
      if (requestGeneration.current === generation) setBusy(false);
    }
  }

  async function requestRenamePreview(event: FormEvent) {
    event.preventDefault();
    if (!newEmail.trim() || busy) return;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    setBusy(true);
    setError(null);
    try {
      const result = await previewGoogleWorkspaceUserRename(
        organizationId,
        user.id,
        newEmail
      );
      if (requestGeneration.current === generation) setRenamePreview(result);
    } catch (requestError) {
      if (requestGeneration.current === generation) setError(updateError(requestError));
    } finally {
      if (requestGeneration.current === generation) setBusy(false);
    }
  }

  async function confirmRename() {
    if (!renamePreview || typedConfirmation !== renamePreview.typed_confirmation || busy) return;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    setBusy(true);
    setError(null);
    try {
      const result = await executeGoogleWorkspaceUserRename(
        organizationId,
        renamePreview.confirmation_token,
        renamePreview.new_primary_email,
        typedConfirmation
      );
      if (requestGeneration.current === generation) {
        setSuccess(result.message);
        resetDialogs();
        setBusy(false);
        await onRefreshById(user.id);
      }
    } catch (requestError) {
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        try {
          const result = await reconcileGoogleWorkspaceUserUpdate(
            organizationId,
            renamePreview.confirmation_token,
            { new_primary_email: renamePreview.new_primary_email }
          );
          if (requestGeneration.current === generation) {
            setError(result.message + (
              result.status === "unknown" ? unknownUserChangeReference(requestError.correlationId) : ""
            ));
          }
        } catch (reconciliationError) {
          if (requestGeneration.current === generation) {
            setError(updateError(reconciliationError) + unknownUserChangeReference(requestError.correlationId));
          }
        }
      } else {
        if (requestGeneration.current === generation) setError(updateError(requestError));
      }
    } finally {
      if (requestGeneration.current === generation) setBusy(false);
    }
  }

  if (!canMutate) return null;

  return (
    <section className="user-profile-management" aria-labelledby="user-profile-actions-heading">
      <h5 id="user-profile-actions-heading">Identity &amp; profile</h5>
      <div className="user-profile-action-buttons">
        <Button ref={profileTrigger} variant="secondary" onClick={() => { setProfileOpen(true); setError(null); }}>
          <Pencil aria-hidden="true" /> Edit profile
        </Button>
        <Button ref={renameTrigger} variant="secondary" onClick={() => { setRenameOpen(true); setError(null); }}>
          <AtSign aria-hidden="true" /> Change primary email
        </Button>
      </div>
      {success ? <Alert variant="success">{success}</Alert> : null}

      <Modal
        open={profileOpen}
        onClose={closeAll}
        title="Edit work profile"
        description="Only allowlisted work fields are editable. Empty optional fields are explicit clearing requests."
        initialFocusRef={firstProfileField}
        restoreFocusRef={profileTrigger}
        closeDisabled={busy}
        className="user-profile-modal"
        footer={profilePreview ? <>
          <Button variant="secondary" onClick={() => setProfilePreview(null)} disabled={busy}>Back</Button>
          <Button onClick={() => void confirmProfile()} loading={busy}>Confirm one update</Button>
        </> : undefined}
      >
        {!profilePreview ? <form className="user-profile-form" onSubmit={(event) => void requestProfilePreview(event)}>
          <div className="user-profile-form-grid">
            <Input ref={firstProfileField} label="Given name" required value={form.given_name} onChange={(event) => setForm((current) => ({ ...current, given_name: event.target.value }))} />
            <Input label="Family name" required value={form.family_name} onChange={(event) => setForm((current) => ({ ...current, family_name: event.target.value }))} />
            <Input label="Job title" value={form.job_title} onChange={(event) => setForm((current) => ({ ...current, job_title: event.target.value }))} />
            <Input label="Department" value={form.department} onChange={(event) => setForm((current) => ({ ...current, department: event.target.value }))} />
            <Input label="Organization" value={form.organization_name} onChange={(event) => setForm((current) => ({ ...current, organization_name: event.target.value }))} />
            <Input label="Work location" value={form.work_location} onChange={(event) => setForm((current) => ({ ...current, work_location: event.target.value }))} />
            <Input label="Manager email" type="email" value={form.manager_email} onChange={(event) => setForm((current) => ({ ...current, manager_email: event.target.value }))} hint="The manager must resolve to a user in this tenant." />
          </div>
          <Textarea label="Work telephone numbers" rows={3} value={form.work_phones} onChange={(event) => setForm((current) => ({ ...current, work_phones: event.target.value }))} hint="One work number per line. Personal numbers remain hidden and preserved." />
          <Textarea label="Additional work emails" rows={3} value={form.work_emails} onChange={(event) => setForm((current) => ({ ...current, work_emails: event.target.value }))} hint="One non-primary work address per line. Personal and primary entries remain preserved." />
          {error ? <Alert variant="danger">{error}</Alert> : null}
          <div className="user-profile-form-actions">
            <Button variant="secondary" onClick={closeAll}>Cancel</Button>
            <Button type="submit" loading={busy} disabled={Object.keys(changes).length === 0}>Review changes</Button>
          </div>
        </form> : <div className="user-profile-preview">
          <dl>{profilePreview.changes.map((change) => <div key={change.field}>
            <dt>{FIELD_LABELS[change.field] ?? change.field}</dt>
            <dd><span>{display(change.current)}</span><strong aria-hidden="true">→</strong><span>{display(change.proposed)}</span>{change.clearing ? <em>Clear</em> : null}</dd>
          </div>)}</dl>
          <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />}>{profilePreview.effect} One write is submitted without automatic retries.</Alert>
          {error ? <Alert variant="danger">{error}</Alert> : null}
        </div>}
      </Modal>

      <Modal
        open={renameOpen}
        onClose={closeAll}
        title="Change primary email"
        description="This changes the user's sign-in address but not their immutable Google identity."
        initialFocusRef={renameField}
        restoreFocusRef={renameTrigger}
        closeDisabled={busy}
        className="user-profile-modal"
        footer={renamePreview ? <>
          <Button variant="secondary" onClick={() => { setRenamePreview(null); setTypedConfirmation(""); }} disabled={busy}>Back</Button>
          <Button onClick={() => void confirmRename()} loading={busy} disabled={typedConfirmation !== renamePreview.typed_confirmation}>Confirm one rename</Button>
        </> : undefined}
      >
        {!renamePreview ? <form className="user-profile-form" onSubmit={(event) => void requestRenamePreview(event)}>
          <Input ref={renameField} label="New primary email" type="email" required value={newEmail} onChange={(event) => setNewEmail(event.target.value)} />
          <Alert variant="warning" title="Sign-in and integration impact">Google normally retains the old address as an alias. Propagation can take time, and external SSO, HR or ITSM integrations may require attention.</Alert>
          {error ? <Alert variant="danger">{error}</Alert> : null}
          <div className="user-profile-form-actions">
            <Button variant="secondary" onClick={closeAll}>Cancel</Button>
            <Button type="submit" loading={busy} disabled={!newEmail.trim()}>Review rename</Button>
          </div>
        </form> : <div className="user-profile-preview">
          <dl>
            <div><dt>Current primary email</dt><dd>{renamePreview.current_primary_email}</dd></div>
            <div><dt>New primary email</dt><dd>{renamePreview.new_primary_email}</dd></div>
            <div><dt>Immutable user ID</dt><dd>{renamePreview.target_google_id}</dd></div>
          </dl>
          <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />}>{renamePreview.effect}</Alert>
          <Input label={`Type ${renamePreview.typed_confirmation} to confirm`} autoComplete="off" value={typedConfirmation} onChange={(event) => setTypedConfirmation(event.target.value.trim().toLowerCase())} />
          {error ? <Alert variant="danger">{error}</Alert> : null}
        </div>}
      </Modal>
    </section>
  );
}
