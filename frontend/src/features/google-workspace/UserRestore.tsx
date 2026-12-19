import { AlertTriangle, ArchiveRestore } from "lucide-react";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceUserUndelete,
  listGoogleWorkspaceOrganizationalUnits,
  previewGoogleWorkspaceUserUndelete,
  reauthenticateGoogleWorkspaceUserUndelete,
  reconcileGoogleWorkspaceUserUndelete
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Select } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceDeletedUser,
  GoogleWorkspaceOrganizationalUnitTreeNode,
  GoogleWorkspaceUserUndeletePreview,
  GoogleWorkspaceUserUndeleteReason,
  GoogleWorkspaceUserUndeleteReconciliationResult
} from "../../types";
import { formatDeletedUserTimestamp } from "./deletedUserPresentation";

interface UserRestoreProps {
  organizationId: string;
  user: GoogleWorkspaceDeletedUser;
  canMutate: boolean;
  onRestored: (message: string) => void;
}

interface UnitOption {
  id: string;
  path: string;
}

const REASONS = [
  { value: "", label: "Select a reason" },
  { value: "deleted_in_error", label: "Deleted in error" },
  { value: "offboarding_reversed", label: "Offboarding reversed" },
  { value: "security_review_cleared", label: "Security review cleared" },
  { value: "business_request", label: "Approved business request" }
] as const;

const FORMER_ADMIN_LABELS = {
  super_admin: "Super administrator",
  delegated_admin: "Delegated administrator",
  unknown: "Unknown — treat as administrator"
} as const;

const PREPARATION_WARNINGS = [
  "Only a Google super administrator can restore a user, and only a WGASuite platform administrator can start it. WGASuite verifies both.",
  "Google restores the account into the organizational unit you choose. This does not mean that mail, Drive files, licenses, aliases or group memberships are fully restored.",
  "Data that was transferred, exported and removed, or already purged by Google is not returned.",
  "Restore is only offered within the estimated 20-day restore window; Google decides whether the restore is still possible."
];

function flattenUnits(roots: GoogleWorkspaceOrganizationalUnitTreeNode[]): UnitOption[] {
  return roots.flatMap((unit) => [
    ...(unit.user_move_protected || unit.path.startsWith("/Workspace Guests/")
      ? []
      : [{ id: unit.id, path: unit.path }]),
    ...flattenUnits(unit.children)
  ]);
}

function restoreError(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "The protected restore could not be completed safely.";
  }
  if (error.code === "google_user_undelete_reauthentication_failed") {
    return "Your WGASuite password was not accepted. No restore was prepared.";
  }
  if (error.code === "google_user_undelete_super_admin_required") {
    return "Only a Google super administrator can restore users. The delegated administrator of this connection is not verified as one.";
  }
  if (error.code === "google_user_undelete_window_expired") {
    return "This account is outside the estimated restore window, or its deletion time is unknown.";
  }
  if (error.code === "google_user_undelete_address_conflict") {
    return "The account's last address is in use or claimed by another pending change.";
  }
  if (error.code === "google_user_undelete_target_protected") {
    return "This deleted account is protected and cannot be restored through WGASuite.";
  }
  if (error.code === "google_user_undelete_not_deleted") {
    return "Google no longer lists this account as deleted. Refresh the inventory.";
  }
  if (error.code === "google_orgunit_guest_protected") {
    return "Users cannot be restored into the Workspace Guests organizational unit.";
  }
  if (
    [
      "google_user_undelete_state_changed",
      "google_user_undelete_confirmation_expired",
      "google_user_undelete_confirmation_used",
      "google_user_undelete_confirmation_invalid",
      "google_user_undelete_reauthentication_required"
    ].includes(error.code ?? "")
  ) {
    return "The deleted user, organizational unit, tenant connection, session or approval changed. Close this dialog and review a new restore.";
  }
  return error.message;
}

function eligibility(user: GoogleWorkspaceDeletedUser): string | null {
  if (user.within_estimated_restore_window !== true) return "Outside restore window";
  return null;
}

function formerAdministratorWarning(user: GoogleWorkspaceDeletedUser): string | null {
  if (user.was_super_admin === true) {
    return "This account was a super administrator. Its super-administrator privileges can return with the account.";
  }
  if (user.was_delegated_admin === true) {
    return "This account was a delegated administrator. Its administrator role assignments can return with the account.";
  }
  if (user.was_super_admin !== false || user.was_delegated_admin !== false) {
    return "Google did not report whether this account was an administrator. Treat it as a possible administrator.";
  }
  return null;
}

export function UserRestore({ organizationId, user, canMutate, onRestored }: UserRestoreProps) {
  const [open, setOpen] = useState(false);
  const [units, setUnits] = useState<UnitOption[] | null>(null);
  const [orgUnitId, setOrgUnitId] = useState("");
  const [reason, setReason] = useState<GoogleWorkspaceUserUndeleteReason | "">("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [localPassword, setLocalPassword] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceUserUndeletePreview | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [unknown, setUnknown] = useState<GoogleWorkspaceUserUndeleteReconciliationResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestGeneration = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const inFlight = useRef(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const firstField = useRef<HTMLSelectElement>(null);
  const blocked = useMemo(() => eligibility(user), [user]);
  const adminWarning = useMemo(() => formerAdministratorWarning(user), [user]);
  const unitOptions = useMemo(
    () => [
      { value: "", label: units === null ? "Loading organizational units…" : "Select an organizational unit" },
      ...(units ?? []).map((unit) => ({ value: unit.id, label: unit.path }))
    ],
    [units]
  );

  function reset() {
    setUnits(null);
    setOrgUnitId("");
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

  async function openDialog() {
    reset();
    setOpen(true);
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    const nextController = new AbortController();
    controller.current?.abort();
    controller.current = nextController;
    try {
      const hierarchy = await listGoogleWorkspaceOrganizationalUnits(organizationId, nextController.signal);
      if (requestGeneration.current === generation) setUnits(flattenUnits(hierarchy.roots));
    } catch (requestError) {
      if (!nextController.signal.aborted && requestGeneration.current === generation) {
        setUnits([]);
        setError(
          requestError instanceof ApiError
            ? `Organizational units could not be loaded: ${requestError.message}`
            : "Organizational units could not be loaded."
        );
      }
    } finally {
      if (requestGeneration.current === generation) controller.current = null;
    }
  }

  async function prepare(event: FormEvent) {
    event.preventDefault();
    if (!reason || !orgUnitId || !acknowledged || !localPassword || busy) return;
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
      const reauthentication = await reauthenticateGoogleWorkspaceUserUndelete(
        organizationId,
        { target_google_id: user.id, primary_email: user.primary_email },
        transientPassword,
        nextController.signal
      );
      const result = await previewGoogleWorkspaceUserUndelete(
        organizationId,
        {
          target_google_id: user.id,
          primary_email: user.primary_email,
          org_unit_id: orgUnitId,
          reason,
          restore_limits_acknowledged: acknowledged,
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
        setError(restoreError(requestError));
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
      setError("The protected preview expired. Close this dialog and review a new restore.");
      return;
    }
    inFlight.current = true;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    const intent = {
      reason,
      org_unit_id: preview.org_unit_id,
      restore_limits_acknowledged: acknowledged
    };
    try {
      const result = await executeGoogleWorkspaceUserUndelete(
        organizationId,
        { confirmation_token: preview.confirmation_token, typed_confirmation: typedConfirmation, ...intent },
        nextController.signal
      );
      if (requestGeneration.current === generation) {
        setOpen(false);
        reset();
        onRestored(result.message);
      }
    } catch (requestError) {
      if (nextController.signal.aborted || requestGeneration.current !== generation) return;
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        try {
          const result = await reconcileGoogleWorkspaceUserUndelete(
            organizationId,
            { confirmation_token: preview.confirmation_token, ...intent },
            nextController.signal
          );
          if (requestGeneration.current !== generation) return;
          if (result.status !== "observed_active_unattributed") {
            setUnknown(result);
          } else {
            setOpen(false);
            reset();
            onRestored(result.message);
          }
        } catch (reconciliationError) {
          if (requestGeneration.current === generation) {
            setError(restoreError(reconciliationError));
            discardPreview();
          }
        }
      } else {
        setError(restoreError(requestError));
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
    <>
      <Button
        ref={trigger}
        variant="secondary"
        size="sm"
        onClick={() => void openDialog()}
        disabled={blocked !== null}
        aria-label={`Restore ${user.primary_email}`}
        title={blocked ?? undefined}
      >
        <ArchiveRestore aria-hidden="true" /> Restore
      </Button>

      <Modal
        open={open}
        onClose={close}
        title="Restore deleted Google Workspace user"
        description="Asks Google to restore one deleted account with a single no-retry request after a separate approval."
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
              Restore account once
            </Button>
          </>
        ) : undefined}
      >
        {!preview && !unknown ? (
          <form className="user-lifecycle-form" onSubmit={(event) => void prepare(event)}>
            <dl className="user-lifecycle-summary">
              <div><dt>Deleted account</dt><dd>{user.primary_email}</dd></div>
              <div><dt>Immutable user ID</dt><dd>{user.id}</dd></div>
              <div><dt>Deleted</dt><dd>{formatDeletedUserTimestamp(user.deletion_time)}</dd></div>
              <div><dt>Estimated window ends</dt><dd>{formatDeletedUserTimestamp(user.restore_window_ends_at)}</dd></div>
            </dl>
            {adminWarning ? (
              <Alert variant="danger" icon={<AlertTriangle aria-hidden="true" />} title="Former administrator">
                {adminWarning} Review its admin roles immediately after the restore.
              </Alert>
            ) : null}
            <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />} title="What a restore does and does not do">
              <ul className="user-lifecycle-warnings">
                {PREPARATION_WARNINGS.map((warning) => <li key={warning}>{warning}</li>)}
              </ul>
            </Alert>
            <Select
              ref={firstField}
              label="Restore into organizational unit"
              required
              value={orgUnitId}
              disabled={units === null}
              hint={user.org_unit_path ? `Last reported unit: ${user.org_unit_path}` : undefined}
              onChange={(event) => setOrgUnitId(event.target.value)}
              options={unitOptions}
            />
            <Select
              label="Approved reason"
              required
              value={reason}
              onChange={(event) => setReason(event.target.value as GoogleWorkspaceUserUndeleteReason | "")}
              options={REASONS}
            />
            <label className="user-lifecycle-checkbox">
              <input
                type="checkbox"
                checked={acknowledged}
                onChange={(event) => setAcknowledged(event.target.checked)}
              />
              I understand that a restore returns the account, not necessarily all of its data, licenses or memberships, and that I must verify them afterwards.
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
              <Button
                type="submit"
                loading={busy}
                disabled={!reason || !orgUnitId || !acknowledged || !localPassword}
              >
                Reauthenticate and review restore
              </Button>
            </div>
          </form>
        ) : null}

        {preview && !unknown ? (
          <div className="user-lifecycle-preview">
            <dl className="user-lifecycle-summary">
              <div><dt>Verified deleted account</dt><dd>{preview.primary_email}</dd></div>
              <div><dt>Immutable user ID</dt><dd>{preview.target_google_id}</dd></div>
              <div><dt>Restore into</dt><dd>{preview.org_unit_path}</dd></div>
              {preview.former_administrator !== "none" ? (
                <div><dt>Former administrator</dt><dd>{FORMER_ADMIN_LABELS[preview.former_administrator]}</dd></div>
              ) : null}
              <div><dt>Estimated window ends</dt><dd>{formatDeletedUserTimestamp(preview.restore_window_ends_at)}</dd></div>
            </dl>
            <Alert variant="danger" icon={<AlertTriangle aria-hidden="true" />} title="One no-retry restore request">
              <p>{preview.effect}</p>
              <ul className="user-lifecycle-warnings">
                {preview.restore_warnings.map((warning) => <li key={warning}>{warning}</li>)}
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
              variant={unknown.status === "observed_not_restored" ? "danger" : "warning"}
              title={unknown.status === "observed_not_restored" ? "Restore was not applied" : "Outcome remains unknown"}
            >
              {unknown.message}
            </Alert>
            <p>
              WGASuite will not retry the restore. Check the Admin console or look the user up before any new action. Correlation ID:{" "}
              <code>{unknown.correlation_id}</code>
            </p>
            <Button variant="secondary" onClick={close}>Close without retrying</Button>
          </div>
        ) : null}
      </Modal>
    </>
  );
}
