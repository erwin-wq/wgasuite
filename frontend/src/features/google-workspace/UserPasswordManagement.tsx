import {
  AlertTriangle,
  Check,
  Copy,
  Eye,
  EyeOff,
  KeyRound,
  RefreshCw,
  ShieldAlert
} from "lucide-react";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";

import {
  acknowledgeUnknownGoogleWorkspaceUserPasswordReset,
  ApiError,
  executeGoogleWorkspaceUserPasswordReset,
  executeGoogleWorkspaceUserPasswordSetting,
  previewGoogleWorkspaceUserPassword,
  reauthenticateGoogleWorkspaceUserPassword,
  reconcileGoogleWorkspaceUserPassword
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Select } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceUser,
  GoogleWorkspaceUserPasswordOperation,
  GoogleWorkspaceUserPasswordPreview,
  GoogleWorkspaceUserPasswordReason,
  GoogleWorkspaceUserPasswordReconciliationResult
} from "../../types";
import { generateWorkspacePassword } from "./passwordGenerator";

interface UserPasswordManagementProps {
  organizationId: string;
  user: GoogleWorkspaceUser;
  canMutate: boolean;
  onRefreshById: (userId: string) => Promise<void>;
}

const REASONS = [
  { value: "", label: "Select a reason" },
  { value: "user_requested", label: "User requested" },
  { value: "suspected_compromise", label: "Suspected compromise" },
  { value: "account_recovery", label: "Account recovery" },
  { value: "security_policy", label: "Security policy" }
] as const;

function passwordError(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "The protected password operation could not be completed safely.";
  }
  if (error.code === "google_user_password_reauthentication_failed") {
    return "Your WGASuite password was not accepted. No Google operation was prepared.";
  }
  if (error.code === "google_user_password_privilege_required") {
    return "The delegated Google administrator lacks the required password-management privileges.";
  }
  if (error.code === "google_user_password_policy_rejected") {
    return "Google rejected the submitted password under the tenant's password policy. The value was not retained.";
  }
  if (
    [
      "google_user_password_state_changed",
      "google_user_password_confirmation_expired",
      "google_user_password_confirmation_used",
      "google_user_password_reauthentication_required"
    ].includes(error.code ?? "")
  ) {
    return "The user, session, or protected approval changed. Close this dialog and review a new operation.";
  }
  if (
    [
      "google_user_admin_protected",
      "google_user_self_protected",
      "google_user_service_account_protected",
      "google_user_guest_protected"
    ].includes(error.code ?? "")
  ) {
    return "This account is protected and cannot be changed through this workflow.";
  }
  return error.message;
}

function eligibility(user: GoogleWorkspaceUser): { allowed: boolean; reason: string | null } {
  if (user.suspended) return { allowed: false, reason: "Suspended accounts are not eligible." };
  if (user.archived !== false) return { allowed: false, reason: "Archived status must be known and false." };
  if (user.is_guest_user !== false) return { allowed: false, reason: "Guest status must be known and false." };
  if (user.is_super_admin !== false || user.is_delegated_admin !== false) {
    return { allowed: false, reason: "Administrator accounts are protected." };
  }
  if (
    !user.profile ||
    user.profile.password_change_required.status !== "available" ||
    typeof user.profile.password_change_required.value !== "boolean"
  ) {
    return { allowed: false, reason: "The current next-login setting is unavailable." };
  }
  return { allowed: true, reason: null };
}

function isPrintableAscii(value: string): boolean {
  return [...value].every((character) => {
    const code = character.charCodeAt(0);
    return code >= 32 && code <= 126;
  });
}

export function UserPasswordManagement({
  organizationId,
  user,
  canMutate,
  onRefreshById
}: UserPasswordManagementProps) {
  const [operation, setOperation] = useState<GoogleWorkspaceUserPasswordOperation | null>(null);
  const [reason, setReason] = useState<GoogleWorkspaceUserPasswordReason | "">("");
  const [changeRequired, setChangeRequired] = useState(true);
  const [localPassword, setLocalPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [revealed, setRevealed] = useState(false);
  const [copied, setCopied] = useState(false);
  const [preview, setPreview] = useState<GoogleWorkspaceUserPasswordPreview | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [unknown, setUnknown] = useState<GoogleWorkspaceUserPasswordReconciliationResult | null>(null);
  const [unknownAcknowledgement, setUnknownAcknowledgement] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const requestGeneration = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const resetTrigger = useRef<HTMLButtonElement>(null);
  const settingTrigger = useRef<HTMLButtonElement>(null);
  const firstField = useRef<HTMLSelectElement>(null);
  const eligibilityResult = useMemo(() => eligibility(user), [user]);
  const currentChangeRequired =
    user.profile?.password_change_required.status === "available" &&
    typeof user.profile.password_change_required.value === "boolean"
      ? user.profile.password_change_required.value
      : null;

  useEffect(() => {
    requestGeneration.current += 1;
    controller.current?.abort();
    controller.current = null;
    setOperation(null);
    setReason("");
    setChangeRequired(true);
    setLocalPassword("");
    setNewPassword("");
    setRevealed(false);
    setCopied(false);
    setPreview(null);
    setTypedConfirmation("");
    setUnknown(null);
    setUnknownAcknowledgement("");
    setError(null);
    setBusy(false);
  }, [organizationId, user.id, user.primary_email]);

  useEffect(() => () => controller.current?.abort(), []);

  function clearSecrets() {
    setLocalPassword("");
    setNewPassword("");
    setRevealed(false);
    setCopied(false);
  }

  // Typed confirmation is bound to one preview; never carry it into a replacement preview.
  function discardPreview() {
    setPreview(null);
    setTypedConfirmation("");
  }

  function clearAll() {
    setOperation(null);
    setReason("");
    setChangeRequired(true);
    clearSecrets();
    setPreview(null);
    setTypedConfirmation("");
    setUnknown(null);
    setUnknownAcknowledgement("");
    setError(null);
    setBusy(false);
  }

  function close() {
    if (busy && preview) return;
    requestGeneration.current += 1;
    controller.current?.abort();
    controller.current = null;
    clearAll();
  }

  function open(nextOperation: GoogleWorkspaceUserPasswordOperation) {
    setSuccess(null);
    setError(null);
    setReason("");
    setPreview(null);
    setTypedConfirmation("");
    setUnknown(null);
    setUnknownAcknowledgement("");
    setLocalPassword("");
    setRevealed(false);
    setCopied(false);
    setOperation(nextOperation);
    if (nextOperation === "password_reset") {
      setNewPassword(generateWorkspacePassword());
      setChangeRequired(true);
    } else {
      setNewPassword("");
      setChangeRequired(!(currentChangeRequired ?? false));
    }
  }

  async function prepare(event: FormEvent) {
    event.preventDefault();
    if (!operation || !reason || !localPassword || busy) return;
    if (
      operation === "password_reset" &&
      (newPassword.length < 8 || newPassword.length > 100 || !isPrintableAscii(newPassword))
    ) {
      setError("Enter an ASCII password between 8 and 100 characters.");
      return;
    }
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    const nextController = new AbortController();
    controller.current?.abort();
    controller.current = nextController;
    const transientLocalPassword = localPassword;
    setLocalPassword("");
    setBusy(true);
    setError(null);
    try {
      const reauthentication = await reauthenticateGoogleWorkspaceUserPassword(
        organizationId,
        user.id,
        operation,
        transientLocalPassword,
        nextController.signal
      );
      const result = await previewGoogleWorkspaceUserPassword(
        organizationId,
        {
          target_google_id: user.id,
          operation,
          reason,
          change_password_at_next_login: changeRequired,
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
        setError(passwordError(requestError));
      }
    } finally {
      if (requestGeneration.current === generation) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  async function execute() {
    if (!preview || !reason || busy || typedConfirmation !== preview.typed_confirmation) return;
    if (Date.parse(preview.expires_at) <= Date.now()) {
      clearSecrets();
      discardPreview();
      setError("The protected preview expired. Close this dialog and review a new operation.");
      return;
    }
    if (preview.operation === "password_reset" && !newPassword) return;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    const nextController = new AbortController();
    controller.current?.abort();
    controller.current = nextController;
    const transientPassword = newPassword;
    clearSecrets();
    setBusy(true);
    setError(null);
    try {
      const result = preview.operation === "password_reset"
        ? await executeGoogleWorkspaceUserPasswordReset(
            organizationId,
            {
              confirmation_token: preview.confirmation_token,
              typed_confirmation: typedConfirmation,
              reason,
              change_password_at_next_login: changeRequired,
              new_password: transientPassword
            },
            nextController.signal
          )
        : await executeGoogleWorkspaceUserPasswordSetting(
            organizationId,
            {
              confirmation_token: preview.confirmation_token,
              typed_confirmation: typedConfirmation,
              reason,
              change_password_at_next_login: changeRequired
            },
            nextController.signal
          );
      if (requestGeneration.current === generation) {
        setSuccess(result.message);
        clearAll();
        await onRefreshById(user.id);
      }
    } catch (requestError) {
      if (nextController.signal.aborted || requestGeneration.current !== generation) return;
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        try {
          const result = await reconcileGoogleWorkspaceUserPassword(
            organizationId,
            preview.confirmation_token,
            reason,
            changeRequired,
            nextController.signal
          );
          if (requestGeneration.current !== generation) return;
          if (result.status === "unknown") {
            setUnknown(result);
            setError(null);
          } else {
            setSuccess(result.message);
            clearAll();
            await onRefreshById(user.id);
          }
        } catch (reconciliationError) {
          if (requestGeneration.current === generation) {
            setError(passwordError(reconciliationError));
            discardPreview();
          }
        }
      } else {
        setError(passwordError(requestError));
        discardPreview();
      }
    } finally {
      if (requestGeneration.current === generation) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  async function acknowledgeUnknown() {
    if (
      !preview ||
      unknown?.operation !== "password_reset" ||
      unknownAcknowledgement !== "ACKNOWLEDGE UNKNOWN" ||
      busy
    ) return;
    const generation = requestGeneration.current + 1;
    requestGeneration.current = generation;
    setBusy(true);
    setError(null);
    try {
      const result = await acknowledgeUnknownGoogleWorkspaceUserPasswordReset(
        organizationId,
        preview.confirmation_token
      );
      if (requestGeneration.current === generation) {
        setSuccess(result.message);
        clearAll();
      }
    } catch (requestError) {
      if (requestGeneration.current === generation) setError(passwordError(requestError));
    } finally {
      if (requestGeneration.current === generation) setBusy(false);
    }
  }

  async function copyPassword() {
    if (!newPassword) return;
    await navigator.clipboard.writeText(newPassword);
    setCopied(true);
  }

  if (!canMutate) return null;

  return (
    <section className="user-password-management" aria-labelledby="user-password-actions-heading">
      <h5 id="user-password-actions-heading">Password &amp; sign-in</h5>
      <div className="user-password-action-buttons">
        <Button
          ref={resetTrigger}
          variant="secondary"
          onClick={() => open("password_reset")}
          disabled={!eligibilityResult.allowed}
        >
          <KeyRound aria-hidden="true" /> Reset password
        </Button>
        <Button
          ref={settingTrigger}
          variant="secondary"
          onClick={() => open("password_change_required")}
          disabled={!eligibilityResult.allowed}
        >
          <ShieldAlert aria-hidden="true" /> Change next-login setting
        </Button>
      </div>
      {eligibilityResult.reason ? <p className="user-password-eligibility">{eligibilityResult.reason}</p> : null}
      {success ? <Alert variant="success">{success}</Alert> : null}

      <Modal
        open={operation !== null}
        onClose={close}
        title={operation === "password_reset" ? "Reset Google password" : "Change next-login requirement"}
        description={operation === "password_reset"
          ? "The new password is submitted once at execution and is never stored by WGASuite."
          : "This separate workflow changes only Google's next-login password-change flag."}
        initialFocusRef={firstField}
        restoreFocusRef={operation === "password_reset" ? resetTrigger : settingTrigger}
        closeDisabled={busy && preview !== null}
        className="user-password-modal"
        footer={preview && !unknown ? (
          <>
            <Button variant="secondary" onClick={close} disabled={busy}>Cancel</Button>
            <Button
              onClick={() => void execute()}
              loading={busy}
              disabled={typedConfirmation !== preview.typed_confirmation || (preview.operation === "password_reset" && !newPassword)}
            >
              Confirm and submit once
            </Button>
          </>
        ) : undefined}
      >
        {!preview && !unknown ? (
          <form className="user-password-form" onSubmit={(event) => void prepare(event)}>
            <dl className="user-password-summary">
              <div><dt>Target</dt><dd>{user.primary_email}</dd></div>
              <div><dt>Current requirement</dt><dd>{currentChangeRequired ? "Required" : "Not required"}</dd></div>
            </dl>
            <Select
              ref={firstField}
              label="Approved reason"
              required
              value={reason}
              onChange={(event) => setReason(event.target.value as GoogleWorkspaceUserPasswordReason | "")}
              options={REASONS}
            />
            {operation === "password_reset" ? (
              <div className="user-password-secret">
                <Input
                  label="New temporary Google password"
                  type={revealed ? "text" : "password"}
                  value={newPassword}
                  minLength={8}
                  maxLength={100}
                  required
                  autoComplete="new-password"
                  spellCheck={false}
                  hint="8–100 printable ASCII characters. Google tenant policy remains authoritative."
                  onChange={(event) => { setNewPassword(event.target.value); setCopied(false); }}
                />
                <Button variant="secondary" onClick={() => setRevealed((value) => !value)}>
                  {revealed ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
                  {revealed ? "Hide" : "Reveal"}
                </Button>
                <Button variant="secondary" onClick={() => void copyPassword()} disabled={!newPassword}>
                  {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
                  {copied ? "Copied" : "Copy"}
                </Button>
                <Button variant="ghost" onClick={() => { setNewPassword(generateWorkspacePassword()); setCopied(false); }}>
                  <RefreshCw aria-hidden="true" /> Generate
                </Button>
              </div>
            ) : null}
            <label className="user-password-checkbox">
              <input
                type="checkbox"
                checked={changeRequired}
                onChange={(event) => setChangeRequired(event.target.checked)}
              />
              Require a password change at next Google sign-in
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
            <Alert variant="warning" title="External identity providers">
              This setting does not necessarily affect users who sign in through an external identity provider. No sessions are revoked.
            </Alert>
            {error ? <Alert variant="danger">{error}</Alert> : null}
            <div className="user-password-form-actions">
              <Button variant="secondary" onClick={close}>Cancel</Button>
              <Button
                type="submit"
                loading={busy}
                disabled={!reason || !localPassword || (operation === "password_reset" && !newPassword)}
              >
                Reauthenticate and review
              </Button>
            </div>
          </form>
        ) : null}

        {preview && !unknown ? (
          <div className="user-password-preview">
            <dl className="user-password-summary">
              <div><dt>Verified target</dt><dd>{preview.primary_email}</dd></div>
              <div><dt>Operation</dt><dd>{preview.operation === "password_reset" ? "Password reset" : "Next-login setting only"}</dd></div>
              <div><dt>Current requirement</dt><dd>{preview.current_change_password_at_next_login ? "Required" : "Not required"}</dd></div>
              <div><dt>Proposed requirement</dt><dd>{preview.proposed_change_password_at_next_login ? "Required" : "Not required"}</dd></div>
            </dl>
            <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />} title="One no-retry submission">
              {preview.effect} {preview.external_sso_limitation}
            </Alert>
            {preview.operation === "password_reset" && !newPassword ? (
              <Alert variant="danger">The password is no longer available. Close and review a new operation.</Alert>
            ) : null}
            <Input
              label={`Type “${preview.typed_confirmation}” to confirm`}
              value={typedConfirmation}
              autoComplete="off"
              onChange={(event) => setTypedConfirmation(event.target.value)}
            />
            {error ? <Alert variant="danger">{error}</Alert> : null}
          </div>
        ) : null}

        {unknown ? (
          <div className="user-password-unknown">
            <Alert variant="warning" title="Outcome remains unknown">{unknown.message}</Alert>
            {unknown.operation === "password_reset" ? (
              <>
                <p>WGASuite cannot verify a password value through Directory reads and will not retry or authenticate as the user.</p>
                <Input
                  label="Type “ACKNOWLEDGE UNKNOWN” to record this disposition"
                  value={unknownAcknowledgement}
                  autoComplete="off"
                  onChange={(event) => setUnknownAcknowledgement(event.target.value)}
                />
                <div className="user-password-form-actions">
                  <Button variant="secondary" onClick={close}>Leave unresolved</Button>
                  <Button
                    onClick={() => void acknowledgeUnknown()}
                    loading={busy}
                    disabled={unknownAcknowledgement !== "ACKNOWLEDGE UNKNOWN"}
                  >
                    Acknowledge without claiming success
                  </Button>
                </div>
              </>
            ) : <Button variant="secondary" onClick={close}>Close without retrying</Button>}
            {error ? <Alert variant="danger">{error}</Alert> : null}
          </div>
        ) : null}
      </Modal>
    </section>
  );
}
