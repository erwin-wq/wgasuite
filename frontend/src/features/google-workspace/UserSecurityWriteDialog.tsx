import { AlertTriangle, ShieldAlert } from "lucide-react";
import { FormEvent, type RefObject, useEffect, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceUserSecurityWrite,
  previewGoogleWorkspaceUserSecurityWrite,
  reauthenticateGoogleWorkspaceUserSecurityWrite,
  reconcileGoogleWorkspaceUserSecurityWrite,
  resolveGoogleWorkspaceUserSecurityWriteUnknown
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceUserSecurityOperation,
  GoogleWorkspaceUserSecurityWritePreview,
  GoogleWorkspaceUserSecurityWriteReconciliationResult
} from "../../types";
import { UnresolvedChangeNotice } from "./UnresolvedChangeNotice";
import { userSecurityWriteError } from "./userSecurityPresentation";
import { isUnansweredChange, useUnresolvedReport } from "./useUnresolvedReport";

export const USER_SECURITY_RESOLVE_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN";

export interface UserSecurityWriteTarget {
  operation: GoogleWorkspaceUserSecurityOperation;
  itemKey: string;
  label: string;
}

interface UserSecurityWriteDialogProps {
  organizationId: string;
  userId: string;
  primaryEmail: string;
  target: UserSecurityWriteTarget | null;
  restoreFocusRef?: RefObject<HTMLElement | null>;
  /** Not called while an outcome is unknown: the dialog then turns into a notice and keeps it. */
  onClose: () => void;
  onCompleted: (message: string) => void;
  onUnresolvedChange?: (unresolved: boolean) => void;
  /** The submitted change got no usable answer; the dialog does not remember that after closing. */
  onUnanswered?: () => void;
}

const COPY: Record<
  GoogleWorkspaceUserSecurityOperation,
  { title: string; action: string; noun: string; intro: string }
> = {
  oauth_app_revoke: {
    title: "Revoke connected app",
    action: "Revoke access once",
    noun: "connected app",
    intro:
      "Revoking removes the OAuth grant this app holds for this user. It does not block the app: the user can authorize it again, and apps that use domain-wide delegation or a domain-wide install do not depend on this grant. Blocking an app is an app access control setting in the Google Admin console."
  },
  app_password_delete: {
    title: "Delete app password",
    action: "Delete app password once",
    noun: "app password",
    intro:
      "Deleting an app password cannot be undone. The app or device that uses it can no longer sign in with it."
  }
};

/** DIR-001.5: reauthenticate → preview → typed confirmation → one no-retry delete. */
export function UserSecurityWriteDialog({
  organizationId,
  userId,
  primaryEmail,
  target,
  restoreFocusRef,
  onClose,
  onCompleted,
  onUnresolvedChange,
  onUnanswered
}: UserSecurityWriteDialogProps) {
  const [password, setPassword] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceUserSecurityWritePreview | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [unknown, setUnknown] = useState<{
    correlationId: string;
    result: GoogleWorkspaceUserSecurityWriteReconciliationResult | null;
  } | null>(null);
  const [resolveAcknowledgement, setResolveAcknowledgement] = useState("");
  /** The dialog was closed while its outcome is unknown; everything in it is kept. */
  const [parked, setParked] = useState(false);
  const [referenceClosed, setReferenceClosed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const inFlight = useRef(false);
  const passwordField = useRef<HTMLInputElement>(null);

  useUnresolvedReport(
    target !== null &&
      (unknown ? unknown.result?.status !== "observed_present" : busy && preview !== null),
    onUnresolvedChange
  );

  useEffect(() => {
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    setPassword("");
    setPreview(null);
    setTypedConfirmation("");
    setUnknown(null);
    setResolveAcknowledgement("");
    setParked(false);
    setReferenceClosed(false);
    setError(null);
    setBusy(false);
    inFlight.current = false;
  }, [organizationId, userId, target?.operation, target?.itemKey]);

  useEffect(() => () => controller.current?.abort(), []);

  if (!target) return null;
  const copy = COPY[target.operation];

  function close() {
    if (busy && preview) return;
    if (unknown && unknown.result?.status !== "observed_present") {
      setParked(true);
      return;
    }
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    onClose();
  }

  async function prepare(event: FormEvent) {
    event.preventDefault();
    if (!target || !password || busy) return;
    const current = ++generation.current;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    const transientPassword = password;
    setPassword("");
    setBusy(true);
    setError(null);
    try {
      const grant = await reauthenticateGoogleWorkspaceUserSecurityWrite(
        organizationId,
        { user_id: userId, operation: target.operation, password: transientPassword },
        nextController.signal
      );
      const result = await previewGoogleWorkspaceUserSecurityWrite(
        organizationId,
        {
          user_id: userId,
          operation: target.operation,
          item_key: target.itemKey,
          reauthentication_token: grant.reauthentication_token
        },
        nextController.signal
      );
      if (generation.current === current) {
        setTypedConfirmation("");
        setPreview(result);
      }
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setError(userSecurityWriteError(requestError));
      }
    } finally {
      if (generation.current === current) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  async function execute() {
    if (!preview || busy || inFlight.current) return;
    if (typedConfirmation !== preview.typed_confirmation) return;
    if (Date.parse(preview.expires_at) <= Date.now()) {
      setPreview(null);
      setTypedConfirmation("");
      setError("The preview expired. Review the change again.");
      return;
    }
    inFlight.current = true;
    const current = ++generation.current;
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    try {
      const result = await executeGoogleWorkspaceUserSecurityWrite(
        organizationId,
        { confirmation_token: preview.confirmation_token, typed_confirmation: typedConfirmation },
        nextController.signal
      );
      if (generation.current === current) onCompleted(result.message);
    } catch (requestError) {
      if (nextController.signal.aborted || generation.current !== current) return;
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        const correlationId = requestError.correlationId ?? "";
        try {
          const result = await reconcileGoogleWorkspaceUserSecurityWrite(
            organizationId,
            preview.confirmation_token,
            nextController.signal
          );
          if (generation.current !== current) return;
          if (result.status === "observed_absent_unattributed") {
            onCompleted(result.message);
          } else {
            setUnknown({ correlationId: result.correlation_id || correlationId, result });
          }
        } catch {
          if (generation.current === current) setUnknown({ correlationId, result: null });
        }
      } else {
        if (isUnansweredChange(requestError)) onUnanswered?.();
        setError(userSecurityWriteError(requestError));
        setPreview(null);
        setTypedConfirmation("");
      }
    } finally {
      inFlight.current = false;
      if (generation.current === current) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  async function resolve(event: FormEvent) {
    event.preventDefault();
    if (!unknown || resolveAcknowledgement !== USER_SECURITY_RESOLVE_ACKNOWLEDGEMENT || busy) return;
    const current = ++generation.current;
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    try {
      const result = await resolveGoogleWorkspaceUserSecurityWriteUnknown(
        organizationId,
        unknown.correlationId,
        resolveAcknowledgement,
        nextController.signal
      );
      if (generation.current !== current) return;
      if (result.status === "observed_absent_unattributed") {
        onCompleted(result.message);
      } else {
        setUnknown({ correlationId: unknown.correlationId, result });
      }
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setError(userSecurityWriteError(requestError));
        setReferenceClosed(
          requestError instanceof ApiError && requestError.code === "user_security_write_reconciliation_not_available"
        );
      }
    } finally {
      if (generation.current === current) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  if (parked && unknown) {
    return (
      <UnresolvedChangeNotice
        title={`${copy.title}: ${target.label}`}
        correlationId={unknown.correlationId}
        onReopen={() => setParked(false)}
        onDismiss={referenceClosed ? onClose : undefined}
      />
    );
  }

  return (
    <Modal
      open
      onClose={close}
      title={`${copy.title}: ${target.label}`}
      description={`One no-retry request for ${primaryEmail} after a separate, expiring approval. The ${copy.noun} is read again immediately before the request.`}
      initialFocusRef={passwordField}
      restoreFocusRef={restoreFocusRef}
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
            {copy.action}
          </Button>
        </>
      ) : undefined}
    >
      {!preview && !unknown ? (
        <form className="user-lifecycle-form" onSubmit={(event) => void prepare(event)}>
          <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />} title={copy.title}>
            {copy.intro}
          </Alert>
          <Input
            ref={passwordField}
            label="Your WGASuite password"
            type="password"
            value={password}
            required
            autoComplete="current-password"
            hint="Required for recent server-verified reauthentication. It is not sent to Google."
            onChange={(event) => setPassword(event.target.value)}
          />
          {error ? <Alert variant="danger">{error}</Alert> : null}
          <div className="user-lifecycle-form-actions">
            <Button variant="secondary" onClick={close}>Cancel</Button>
            <Button type="submit" loading={busy} disabled={!password || busy}>
              Reauthenticate and review
            </Button>
          </div>
        </form>
      ) : null}

      {preview && !unknown ? (
        <div className="user-lifecycle-preview">
          <dl className="user-lifecycle-summary">
            <div><dt>User</dt><dd>{preview.primary_email}</dd></div>
            <div>
              <dt>{preview.operation === "oauth_app_revoke" ? "App" : "App password"}</dt>
              <dd>{preview.item_label ?? "Unnamed"}</dd>
            </div>
            <div>
              <dt>{preview.operation === "oauth_app_revoke" ? "Client ID" : "Code ID"}</dt>
              <dd><code>{preview.item_key}</code></dd>
            </div>
            {preview.operation === "oauth_app_revoke" ? (
              <div><dt>Scopes</dt><dd>{preview.scopes.length}</dd></div>
            ) : null}
          </dl>
          <Alert variant="danger" icon={<AlertTriangle aria-hidden="true" />} title="One no-retry request">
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
            variant={unknown.result?.status === "observed_present" ? "danger" : "warning"}
            title={
              unknown.result?.status === "observed_present"
                ? `The ${copy.noun} is still present`
                : "Outcome remains unknown"
            }
          >
            {unknown.result?.message ??
              "Google did not confirm the outcome. WGASuite will not retry the request."}
          </Alert>
          <p>
            WGASuite will not retry. Correlation ID: <code>{unknown.correlationId}</code>
          </p>
          {unknown.result?.status !== "observed_present" ? (
            <form className="user-lifecycle-form" onSubmit={(event) => void resolve(event)}>
              <h5>
                <ShieldAlert aria-hidden="true" /> Resolve the unknown outcome
              </h5>
              <p>
                WGASuite reads the user's {copy.noun}s once and records the change as applied
                (item absent) or not applied (item present). It never resubmits the request.
              </p>
              <Input
                label={`Type “${USER_SECURITY_RESOLVE_ACKNOWLEDGEMENT}” to confirm`}
                value={resolveAcknowledgement}
                autoComplete="off"
                spellCheck={false}
                onChange={(event) => setResolveAcknowledgement(event.target.value)}
              />
              {error ? <Alert variant="danger">{error}</Alert> : null}
              <div className="user-lifecycle-form-actions">
                <Button variant="secondary" onClick={close} disabled={busy}>Leave unresolved</Button>
                <Button
                  type="submit"
                  variant="secondary"
                  loading={busy}
                  disabled={resolveAcknowledgement !== USER_SECURITY_RESOLVE_ACKNOWLEDGEMENT}
                >
                  Check Google and resolve
                </Button>
              </div>
            </form>
          ) : (
            <Button variant="secondary" onClick={close}>Close without retrying</Button>
          )}
        </div>
      ) : null}
    </Modal>
  );
}
