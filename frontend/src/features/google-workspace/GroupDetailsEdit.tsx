import { AlertTriangle, Pencil } from "lucide-react";
import { FormEvent, useEffect, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceGroupUpdate,
  previewGoogleWorkspaceGroupUpdate,
  reconcileGoogleWorkspaceGroupChange
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Card } from "../../components/ui/Card";
import { Alert } from "../../components/ui/Feedback";
import { Input, Textarea } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceGroup,
  GoogleWorkspaceGroupChangeReconciliationResult,
  GoogleWorkspaceGroupUpdatePreview
} from "../../types";
import { GroupChangeUnknownResolution, type UnresolvedGroupChange } from "./GroupChangeUnknownResolution";
import { groupChangeError, GROUP_DESCRIPTION_MAX_LENGTH, GROUP_NAME_MAX_LENGTH } from "./groupChangeErrors";

interface GroupDetailsEditProps {
  organizationId: string;
  group: GoogleWorkspaceGroup;
  canMutate: boolean;
  onUpdated: () => Promise<void> | void;
}

/** Guarded name/description update of one group: edit → preview diff → confirm → result. */
export function GroupDetailsEdit({ organizationId, group, canMutate, onUpdated }: GroupDetailsEditProps) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(group.name);
  const [description, setDescription] = useState(group.description ?? "");
  const [acknowledged, setAcknowledged] = useState(false);
  const [preview, setPreview] = useState<GoogleWorkspaceGroupUpdatePreview | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ variant: "warning" | "info"; message: string } | null>(null);
  const [unresolved, setUnresolved] = useState<UnresolvedGroupChange | null>(null);
  const inFlight = useRef(false);
  const generation = useRef(0);
  const trigger = useRef<HTMLButtonElement>(null);
  const nameField = useRef<HTMLInputElement>(null);

  useEffect(() => {
    generation.current += 1;
    setOpen(false);
    setPreview(null);
    setSuccess(null);
    setNotice(null);
    setUnresolved(null);
  }, [organizationId, group.id]);

  const trimmedName = name.trim();
  const trimmedDescription = description.trim();
  const nameChanged = trimmedName !== group.name;
  const descriptionChanged = trimmedDescription !== (group.description ?? "");
  const descriptionCleared = descriptionChanged && trimmedDescription === "";
  const formReady =
    (nameChanged || descriptionChanged) &&
    !descriptionCleared &&
    trimmedName.length > 0 &&
    trimmedName.length <= GROUP_NAME_MAX_LENGTH &&
    trimmedDescription.length <= GROUP_DESCRIPTION_MAX_LENGTH &&
    acknowledged;

  function requestValues() {
    return {
      group_google_id: group.id,
      name: nameChanged ? trimmedName : null,
      description: descriptionChanged ? trimmedDescription : null,
      impact_acknowledged: true
    };
  }

  function openDialog() {
    if (!canMutate) return;
    generation.current += 1;
    setName(group.name);
    setDescription(group.description ?? "");
    setAcknowledged(false);
    setPreview(null);
    setError(null);
    setOpen(true);
  }

  function closeDialog() {
    if (busy) return;
    generation.current += 1;
    setOpen(false);
    setPreview(null);
    setError(null);
  }

  async function requestPreview(event: FormEvent) {
    event.preventDefault();
    if (!formReady || busy || inFlight.current) return;
    inFlight.current = true;
    const current = generation.current + 1;
    generation.current = current;
    setBusy(true);
    setError(null);
    try {
      const result = await previewGoogleWorkspaceGroupUpdate(organizationId, requestValues());
      if (generation.current === current) setPreview(result);
    } catch (requestError) {
      if (generation.current === current) setError(groupChangeError(requestError));
    } finally {
      inFlight.current = false;
      if (generation.current === current) setBusy(false);
    }
  }

  async function confirmUpdate() {
    if (!preview || busy || inFlight.current) return;
    inFlight.current = true;
    const current = generation.current + 1;
    generation.current = current;
    const approved = preview;
    const values = requestValues();
    setBusy(true);
    setError(null);
    setNotice(null);
    setUnresolved(null);
    try {
      const result = await executeGoogleWorkspaceGroupUpdate(organizationId, {
        ...values,
        confirmation_token: approved.confirmation_token
      });
      if (generation.current !== current) return;
      setSuccess(result.message);
      setOpen(false);
      setPreview(null);
      setBusy(false);
      await onUpdated();
    } catch (requestError) {
      if (generation.current !== current) return;
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        setPreview(null);
        let outcome: { variant: "warning" | "info"; message: string };
        let stillUnknown: UnresolvedGroupChange | null = null;
        try {
          const result = await reconcileGoogleWorkspaceGroupChange(organizationId, approved.confirmation_token);
          outcome = {
            variant: result.status === "observed_not_applied" ? "info" : "warning",
            message: `${result.message} Reference: ${result.correlation_id}.`
          };
          if (result.status === "unknown") {
            stillUnknown = { correlationId: result.correlation_id, operation: "group_update", target: approved.primary_email };
          }
        } catch (reconciliationError) {
          outcome = {
            variant: "warning",
            message: `The outcome remains unknown and was not resubmitted. ${groupChangeError(reconciliationError)}`
          };
          if (requestError.correlationId) {
            stillUnknown = { correlationId: requestError.correlationId, operation: "group_update", target: approved.primary_email };
          }
        }
        if (generation.current !== current) return;
        setOpen(false);
        setSuccess(null);
        setNotice(outcome);
        setUnresolved(stillUnknown);
        setBusy(false);
        await onUpdated();
      } else {
        setError(groupChangeError(requestError));
      }
    } finally {
      inFlight.current = false;
      if (generation.current === current) setBusy(false);
    }
  }

  async function handleResolved(result: GoogleWorkspaceGroupChangeReconciliationResult) {
    setUnresolved(null);
    setSuccess(null);
    setNotice({
      variant: result.status === "observed_not_applied" ? "info" : "warning",
      message: `${result.message} Reference: ${result.correlation_id}.`
    });
    await onUpdated();
  }

  return (
    <Card as="section" className="group-details-edit" padding="md" aria-labelledby="group-details-edit-heading">
      <div className="group-add-heading">
        <h3 id="group-details-edit-heading">Edit details</h3>
        <p>Change the group&apos;s display name or description. The address, aliases, members and settings stay unchanged.</p>
      </div>
      {canMutate ? (
        <Button ref={trigger} size="sm" variant="secondary" onClick={openDialog} disabled={busy || unresolved !== null}>
          <Pencil aria-hidden="true" /> Edit details
        </Button>
      ) : <p className="group-safety-note">Only customer administrators can change group details.</p>}
      {success ? <Alert variant="success">{success}</Alert> : null}
      {notice ? <Alert variant={notice.variant}>{notice.message}</Alert> : null}
      {canMutate && unresolved ? (
        <GroupChangeUnknownResolution
          key={unresolved.correlationId}
          idPrefix="group-update"
          organizationId={organizationId}
          change={unresolved}
          onResolved={handleResolved}
          onDismiss={() => setUnresolved(null)}
        />
      ) : null}

      <Modal
        open={open}
        onClose={closeDialog}
        title="Edit group details"
        description={`Change the name or description of ${group.primary_email}.`}
        initialFocusRef={nameField}
        restoreFocusRef={trigger}
        closeDisabled={busy}
        className="group-change-modal"
        footer={preview ? <>
          <Button variant="secondary" onClick={() => setPreview(null)} disabled={busy}>Back</Button>
          <Button loading={busy} loadingLabel="Saving details" onClick={() => void confirmUpdate()}>Confirm update</Button>
        </> : undefined}
      >
        {!preview ? (
          <form className="user-alias-form" onSubmit={(event) => void requestPreview(event)}>
            <Input
              ref={nameField}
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
              value={description}
              maxLength={GROUP_DESCRIPTION_MAX_LENGTH}
              rows={3}
              error={descriptionCleared ? "Clearing the description is not supported here. Enter a new description or change it in Google Admin." : undefined}
              onChange={(event) => setDescription(event.target.value)}
            />
            <label className="user-lifecycle-checkbox">
              <input type="checkbox" checked={acknowledged} onChange={(event) => setAcknowledged(event.target.checked)} />
              I understand that members and external systems will see the new name and description.
            </label>
            {error ? <Alert variant="danger">{error}</Alert> : null}
            <div className="user-profile-form-actions">
              <Button variant="secondary" onClick={closeDialog} disabled={busy}>Cancel</Button>
              <Button type="submit" loading={busy} loadingLabel="Reviewing changes" disabled={!formReady}>Review changes</Button>
            </div>
          </form>
        ) : (
          <div className="user-profile-preview">
            <table className="group-change-diff">
              <caption className="sr-only">Changes to {preview.primary_email}</caption>
              <thead>
                <tr><th scope="col">Field</th><th scope="col">Before</th><th scope="col">After</th></tr>
              </thead>
              <tbody>
                <tr>
                  <th scope="row">Name{preview.changed_fields.includes("name") ? " (changed)" : ""}</th>
                  <td>{preview.before_name}</td>
                  <td>{preview.after_name}</td>
                </tr>
                <tr>
                  <th scope="row">Description{preview.changed_fields.includes("description") ? " (changed)" : ""}</th>
                  <td>{preview.before_description ?? "None"}</td>
                  <td>{preview.after_description ?? "None"}</td>
                </tr>
              </tbody>
            </table>
            <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />}>
              {preview.effect} Exactly one Google write is submitted without automatic retries. This approval expires at {new Date(preview.expires_at).toLocaleTimeString()}.
            </Alert>
            {error ? <Alert variant="danger">{error}</Alert> : null}
          </div>
        )}
      </Modal>
    </Card>
  );
}
