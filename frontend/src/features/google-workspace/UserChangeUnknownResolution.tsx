import { ShieldAlert } from "lucide-react";
import { FormEvent, useEffect, useId, useRef, useState } from "react";

import { ApiError, resolveUnknownGoogleWorkspaceUserChange } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input } from "../../components/ui/FormControls";
import type { GoogleWorkspaceUserChangeResolutionResult } from "../../types";

export const USER_CHANGE_RESOLVE_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN";
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export type UserChangeResolvedHandler = (
  result: GoogleWorkspaceUserChangeResolutionResult
) => Promise<void> | void;

export interface UnresolvedUserChange {
  correlationId: string;
  /** What was requested, for example "suspension". */
  label: string;
  targetEmail: string;
}

interface UserChangeUnknownResolutionProps {
  organizationId: string;
  /** The in-session unknown change; without it the administrator enters the correlation ID. */
  change?: UnresolvedUserChange | null;
  onResolved: UserChangeResolvedHandler;
  onDismiss: () => void;
  /** WGASuite no longer accepts the reference, so nothing can be resolved with it any more. */
  onReferenceClosed?: () => void;
  /** For a form that was opened again with a button. */
  autoFocus?: boolean;
}

/** Refusals that stay: the change is already closed, or it belongs to a connection that was replaced. */
const REFERENCE_CLOSED_CODES = new Set([
  "user_change_resolution_not_available",
  "user_change_resolution_connection_changed"
]);

function resolutionError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The unknown outcome could not be resolved. Try again.";
  if (error.code === "missing_scope_or_permission") {
    return "Google denied the read. Verify the Directory user scope and the delegated administrator's Users privilege.";
  }
  // Without a code the refusal is WGASuite's own role check; coded refusals name their cause.
  if (error.status === 403 && !error.code) {
    return "Only customer administrators can resolve user changes.";
  }
  return error.message;
}

/** Customer-admin escape for a user change whose Google outcome stayed unknown. */
export function UserChangeUnknownResolution({
  organizationId,
  change,
  onResolved,
  onDismiss,
  onReferenceClosed,
  autoFocus = false
}: UserChangeUnknownResolutionProps) {
  const [acknowledgement, setAcknowledgement] = useState("");
  const [enteredCorrelationId, setEnteredCorrelationId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const inFlight = useRef(false);
  const headingId = useId();

  useEffect(() => () => controller.current?.abort(), []);

  const correlationId = change ? change.correlationId : enteredCorrelationId.trim();
  const ready =
    (change ? true : UUID_PATTERN.test(correlationId)) &&
    acknowledgement === USER_CHANGE_RESOLVE_ACKNOWLEDGEMENT &&
    !busy;
  const Heading = change ? "h4" : "h3";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!ready || inFlight.current) return;
    inFlight.current = true;
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    try {
      const result = await resolveUnknownGoogleWorkspaceUserChange(
        organizationId,
        correlationId,
        nextController.signal
      );
      if (nextController.signal.aborted) return;
      setEnteredCorrelationId("");
      setAcknowledgement("");
      await onResolved(result);
    } catch (requestError) {
      if (nextController.signal.aborted) return;
      setError(resolutionError(requestError));
      if (requestError instanceof ApiError && REFERENCE_CLOSED_CODES.has(requestError.code ?? "")) {
        onReferenceClosed?.();
      }
    } finally {
      inFlight.current = false;
      if (controller.current === nextController) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  return (
    <section className="group-alias-unknown" aria-labelledby={headingId}>
      <Heading id={headingId}>
        <ShieldAlert aria-hidden="true" />{" "}
        {change ? `Resolve the unknown ${change.label}` : "Resolve an earlier unknown user change"}
      </Heading>
      {change ? <p>
        The {change.label} of <strong>{change.targetEmail}</strong> keeps other changes to this user locked until it
        is resolved. WGASuite reads the user once, records what Google shows, and never resubmits the original
        request. Reference: <code>{change.correlationId}</code>
      </p> : <p>
        A suspension, reactivation, Organizational Unit move, profile, rename or alias change whose Google outcome
        stayed unknown keeps other changes to that user locked. Enter the correlation ID (reference) from that
        outcome or from the audit log. WGASuite reads the user once, records what Google shows, and never resubmits
        the original request.
      </p>}
      <p>A change that Google does not show can be closed ten minutes after it was submitted.</p>
      <form onSubmit={(event) => void submit(event)}>
        {change ? null : <Input
          label="Correlation ID"
          value={enteredCorrelationId}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => setEnteredCorrelationId(event.target.value)}
        />}
        <Input
          label={`Type “${USER_CHANGE_RESOLVE_ACKNOWLEDGEMENT}” to confirm`}
          value={acknowledgement}
          autoFocus={autoFocus}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => setAcknowledgement(event.target.value)}
        />
        <div className="user-profile-form-actions">
          <Button variant="secondary" onClick={onDismiss} disabled={busy}>{change ? "Leave unresolved" : "Cancel"}</Button>
          <Button type="submit" variant="secondary" loading={busy} disabled={!ready}>
            Check Google and resolve
          </Button>
        </div>
      </form>
      {error ? <Alert variant="danger">{error}</Alert> : null}
    </section>
  );
}
