import { AlertTriangle, Trash2 } from "lucide-react";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceUserDelete,
  previewGoogleWorkspaceUserDelete,
  reauthenticateGoogleWorkspaceUserDelete,
  reconcileGoogleWorkspaceUserDelete
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Select } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceUser,
  GoogleWorkspaceUserDeletePreview,
  GoogleWorkspaceUserDeleteReason,
  GoogleWorkspaceUserDeleteReconciliationResult
} from "../../types";

interface UserDeletionProps {
  organizationId: string;
  user: GoogleWorkspaceUser;
  canMutate: boolean;
  onDeleted: (message: string) => void;
}

const REASONS = [
  { value: "", label: "Select a reason" },
  { value: "offboarding", label: "Offboarding" },
  { value: "duplicate_account", label: "Duplicate account" },
  { value: "security_incident", label: "Security incident" },
  { value: "test_account_cleanup", label: "Test account cleanup" }
] as const;

const PREPARATION_WARNINGS = [
  "Google deletes the account and its sign-in; Gmail, Calendar and other service data can be deleted with it.",
  "WGASuite does not transfer Drive files or other data. Transfer or export what you need first.",
  "Aliases and group memberships are removed; a license may be released.",
  "Only a super administrator can restore the account, and only within Google's restore window (about 20 days). A restore does not guarantee that all data or services return."
];

function deletionError(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "The protected deletion could not be completed safely.";
  }
  if (error.code === "google_user_delete_reauthentication_failed") {
    return "Your WGASuite password was not accepted. No deletion was prepared.";
  }
  if (error.code === "google_user_delete_privilege_required") {
    return "The delegated Google administrator lacks verified user-deletion privileges.";
  }
  if (
    [
      "google_user_delete_state_changed",
      "google_user_delete_confirmation_expired",
      "google_user_delete_confirmation_used",
      "google_user_delete_confirmation_invalid",
      "google_user_delete_reauthentication_required"
    ].includes(error.code ?? "")
  ) {
    return "The user, tenant connection, session or approval changed. Close this dialog and review a new deletion.";
  }
  if (
    [
      "google_user_admin_protected",
      "google_user_self_protected",
      "google_user_service_account_protected",
      "google_user_guest_protected",
      "google_user_archived",
      "google_user_deleted"
    ].includes(error.code ?? "")
  ) {
    return "This account is protected and cannot be deleted through this workflow.";
  }
  return error.message;
}

function eligibility(user: GoogleWorkspaceUser): string | null {
  if (user.is_super_admin !== false || user.is_delegated_admin !== false) {
    return "Administrator accounts are protected and cannot be deleted here.";
  }
  if (user.is_guest_user !== false) return "Guest status must be known and false.";
  if (user.archived !== false) return "Archived status must be known and false.";
  return null;
}

export function UserDeletion({ organizationId, user, canMutate, onDeleted }: UserDeletionProps) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState<GoogleWorkspaceUserDeleteReason | "">("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [localPassword, setLocalPassword] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceUserDeletePreview | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [unknown, setUnknown] = useState<GoogleWorkspaceUserDeleteReconciliationResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestGeneration = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const inFlight = useRef(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const firstField = useRef<HTMLSelectElement>(null);
  const blocked = useMemo(() => eligibility(user), [user]);

  function reset() {
    setReason("");
    setAcknowledged(false);
    setLocalPassword("");
    setPreview(null);
    setTypedConfirmation("");
    setUnknown(null);
    setError(null);
    setBusy(false);
    inFlight.current = false;
  }

  function discardPreview() {
    // A typed confirmation belongs to exactly one preview; never carry it to the next one.
    setPreview(null);
    setTypedConfirmation("");
  }

  useEffect(() => {
    requestGeneration.current += 1;
    controller.current?.abort();
    controller.current = null;
    setOpen(false);
    reset();
  }, [organizationId, user.id, user.primary_email]);

  useEffect(() => () => controller.current?.abort(), []);

  function close() {
    if (busy && preview) return;
    requestGeneration.current += 1;
    controller.current?.abort();
    controller.current = null;
    setOpen(false);
    reset();
  }

  async function prepare(event: FormEvent) {
    event.preventDefault();
    if (!reason || !acknowledged || !localPassword || busy) return;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    const nextController = new AbortController();
    controller.current?.abort();
    controller.current = nextController;
    const transientPassword = localPassword;
    setLocalPassword("");
    setBusy(true);
    setError(null);
    try {
      const reauthentication = await reauthenticateGoogleWorkspaceUserDelete(
        organizationId,
        user.id,
        transientPassword,
        nextController.signal
      );
      const result = await previewGoogleWorkspaceUserDelete(
        organizationId,
        {
          target_google_id: user.id,
          reason,
          data_impact_acknowledged: acknowledged,
          reauthentication_token: reauthentication.reauthentication_token
        },
        nextController.signal
      );
      if (requestGeneration.current === generation) {
        setTypedConfirmation("");
        setPreview(result);
      }
    } catch (requestError) {
      if (!nextController.signal.aborted && requestGeneration.current === generation) {
        setError(deletionError(requestError));
      }
    } finally {
      if (requestGeneration.current === generation) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  async function execute() {
    if (!preview || !reason || busy || inFlight.current) return;
    if (typedConfirmation !== preview.typed_confirmation) return;
    if (Date.parse(preview.expires_at) <= Date.now()) {
      discardPreview();
      setError("The protected preview expired. Close this dialog and review a new deletion.");
      return;
    }
    inFlight.current = true;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    const intent = { reason, data_impact_acknowledged: acknowledged };
    try {
      const result = await executeGoogleWorkspaceUserDelete(
        organizationId,
        { confirmation_token: preview.confirmation_token, typed_confirmation: typedConfirmation, ...intent },
        nextController.signal
      );
      if (requestGeneration.current === generation) {
        setOpen(false);
        reset();
        onDeleted(result.message);
      }
    } catch (requestError) {
      if (nextController.signal.aborted || requestGeneration.current !== generation) return;
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        try {
          const result = await reconcileGoogleWorkspaceUserDelete(
            organizationId,
            { confirmation_token: preview.confirmation_token, ...intent },
            nextController.signal
          );
          if (requestGeneration.current !== generation) return;
          if (result.status !== "observed_deleted_unattributed") {
            setUnknown(result);
          } else {
            setOpen(false);
            reset();
            onDeleted(result.message);
          }
        } catch (reconciliationError) {
          if (requestGeneration.current === generation) {
            setError(deletionError(reconciliationError));
            discardPreview();
          }
        }
      } else {
        setError(deletionError(requestError));
        discardPreview();
      }
    } finally {
      // Release the same-tick lock even after a failure so a new review can be confirmed.
      inFlight.current = false;
      if (requestGeneration.current === generation) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  if (!canMutate) return null;

  return (
    <section className="user-lifecycle-danger" aria-labelledby="user-delete-heading">
      <h5 id="user-delete-heading">Danger zone</h5>
      <p className="user-lifecycle-note">
        Deletion is separate from suspension and requires its own approval. Restoring is a separate
        workflow on the Deleted users page that requires the WGASuite platform administrator role
        and a Google super administrator.
      </p>
      <Button
        ref={trigger}
        variant="danger"
        onClick={() => { reset(); setOpen(true); }}
        disabled={blocked !== null}
      >
        <Trash2 aria-hidden="true" /> Delete user
      </Button>
      {blocked ? <p className="user-lifecycle-note">{blocked}</p> : null}

      <Modal
        open={open}
        onClose={close}
        title="Delete Google Workspace user"
        description="Deletes one account with a single no-retry Google request after a separate approval."
        initialFocusRef={firstField}
        restoreFocusRef={trigger}
        closeDisabled={busy && preview !== null}
        className="user-lifecycle-modal"
        footer={preview && !unknown ? (
          <>
            <Button variant="secondary" onClick={close} disabled={busy}>Cancel</Button>
            <Button
              variant="danger"
              onClick={() => void execute()}
              loading={busy}
              disabled={typedConfirmation !== preview.typed_confirmation}
            >
              Delete account once
            </Button>
          </>
        ) : undefined}
      >
        {!preview && !unknown ? (
          <form className="user-lifecycle-form" onSubmit={(event) => void prepare(event)}>
            <dl className="user-lifecycle-summary">
              <div><dt>Target</dt><dd>{user.primary_email}</dd></div>
              <div><dt>Status</dt><dd>{user.suspended ? "Suspended" : "Active"}</dd></div>
              <div><dt>Organizational unit</dt><dd>{user.org_unit_path ?? "Not available"}</dd></div>
            </dl>
            <Alert variant="danger" icon={<AlertTriangle aria-hidden="true" />} title="Before you delete">
              <ul className="user-lifecycle-warnings">
                {PREPARATION_WARNINGS.map((warning) => <li key={warning}>{warning}</li>)}
              </ul>
            </Alert>
            <Select
              ref={firstField}
              label="Approved reason"
              required
              value={reason}
              onChange={(event) => setReason(event.target.value as GoogleWorkspaceUserDeleteReason | "")}
              options={REASONS}
            />
            <label className="user-lifecycle-checkbox">
              <input
                type="checkbox"
                checked={acknowledged}
                onChange={(event) => setAcknowledged(event.target.checked)}
              />
              I confirm that required data was transferred or exported, or is not needed. WGASuite does not transfer data.
            </label>
            <Input
              label="Your WGASuite password"
              type="password"
              value={localPassword}
              required
              autoComplete="current-password"
              hint="Required for recent server-verified reauthentication. It is not sent to Google."
              onChange={(event) => setLocalPassword(event.target.value)}
            />
            {error ? <Alert variant="danger">{error}</Alert> : null}
            <div className="user-lifecycle-form-actions">
              <Button variant="secondary" onClick={close}>Cancel</Button>
              <Button type="submit" loading={busy} disabled={!reason || !acknowledged || !localPassword}>
                Reauthenticate and review deletion
              </Button>
            </div>
          </form>
        ) : null}

        {preview && !unknown ? (
          <div className="user-lifecycle-preview">
            <dl className="user-lifecycle-summary">
              <div><dt>Verified target</dt><dd>{preview.primary_email}</dd></div>
              <div><dt>Immutable user ID</dt><dd>{preview.target_google_id}</dd></div>
              <div><dt>Status</dt><dd>{preview.suspended ? "Suspended" : "Active"}</dd></div>
              <div><dt>Organizational unit</dt><dd>{preview.org_unit_path ?? "Not available"}</dd></div>
              <div><dt>Aliases removed</dt><dd>{preview.alias_count}</dd></div>
            </dl>
            <Alert variant="danger" icon={<AlertTriangle aria-hidden="true" />} title="One no-retry deletion">
              <p>{preview.effect}</p>
              <ul className="user-lifecycle-warnings">
                {preview.impact_warnings.map((warning) => <li key={warning}>{warning}</li>)}
              </ul>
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
        ) : null}

        {unknown ? (
          <div className="user-lifecycle-preview">
            <Alert
              variant={unknown.status === "observed_not_deleted" ? "danger" : "warning"}
              title={unknown.status === "observed_not_deleted" ? "Deletion was not applied" : "Outcome remains unknown"}
            >
              {unknown.message}
            </Alert>
            <p>
              WGASuite will not retry the deletion. Review the Deleted users page or the Admin console before any new action. Correlation ID:{" "}
              <code>{unknown.correlation_id}</code>
            </p>
            <Button variant="secondary" onClick={close}>Close without retrying</Button>
          </div>
        ) : null}
      </Modal>
    </section>
  );
}
