import { ShieldAlert } from "lucide-react";
import { FormEvent, useEffect, useRef, useState } from "react";

import { ApiError, resolveUnknownGoogleWorkspaceGroupChange } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input } from "../../components/ui/FormControls";
import type {
  GoogleWorkspaceGroupChangeOperation,
  GoogleWorkspaceGroupChangeReconciliationResult
} from "../../types";

export const GROUP_CHANGE_RESOLVE_ACKNOWLEDGEMENT = "RESOLVE UNKNOWN";
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export interface UnresolvedGroupChange {
  correlationId: string;
  operation: GoogleWorkspaceGroupChangeOperation;
  /** The group address (creation) or group name/address (update) shown to the administrator. */
  target: string;
}

interface GroupChangeUnknownResolutionProps {
  organizationId: string;
  /** The in-session unknown change; without it the administrator enters the correlation ID. */
  change?: UnresolvedGroupChange | null;
  idPrefix?: string;
  onResolved: (result: GoogleWorkspaceGroupChangeReconciliationResult) => Promise<void> | void;
  onDismiss: () => void;
}

function resolutionError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The unknown outcome could not be resolved. Try again.";
  if (error.code === "group_change_reconciliation_not_available") {
    return "No unresolved group change with this reference exists for this organization, or its Google write may still be running. Try again later.";
  }
  if (error.code === "missing_scope_or_permission") {
    return "Authorize the Directory group scope and verify the delegated administrator's Groups privilege.";
  }
  if (error.status === 403) return "Only customer administrators can resolve group changes.";
  return error.message;
}

/** Customer-admin escape for a group creation, update or deletion whose Google outcome stayed unknown. */
export function GroupChangeUnknownResolution({
  organizationId,
  change,
  idPrefix = "group-change",
  onResolved,
  onDismiss
}: GroupChangeUnknownResolutionProps) {
  const [acknowledgement, setAcknowledgement] = useState("");
  const [enteredCorrelationId, setEnteredCorrelationId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const inFlight = useRef(false);

  useEffect(() => () => controller.current?.abort(), []);

  const correlationId = change ? change.correlationId : enteredCorrelationId.trim();
  const ready =
    (change ? true : UUID_PATTERN.test(correlationId)) &&
    acknowledgement === GROUP_CHANGE_RESOLVE_ACKNOWLEDGEMENT &&
    !busy;
  const verb =
    change?.operation === "group_create"
      ? "creation"
      : change?.operation === "group_delete"
        ? "deletion"
        : "update";
  const headingId = `${idPrefix}-${change ? "unknown" : "earlier-unknown"}-heading`;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!ready || inFlight.current) return;
    inFlight.current = true;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    try {
      const result = await resolveUnknownGoogleWorkspaceGroupChange(
        organizationId,
        correlationId,
        nextController.signal
      );
      if (nextController.signal.aborted) return;
      setEnteredCorrelationId("");
      setAcknowledgement("");
      await onResolved(result);
    } catch (requestError) {
      if (!nextController.signal.aborted) setError(resolutionError(requestError));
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
      <h4 id={headingId}>
        <ShieldAlert aria-hidden="true" />{" "}
        {change ? `Resolve the unknown group ${verb}` : "Resolve an earlier unknown group change"}
      </h4>
      {change ? <p>
        The {verb} of <strong>{change.target}</strong> stays locked until it is resolved. WGASuite reads the group
        once, records the change as applied, not applied or conflicting from what Google shows, and never resubmits
        the original request.
        {change.operation === "group_delete"
          ? " Google can keep showing a just-deleted group for a few minutes, so a group that is still visible can only be recorded as not deleted 10 minutes after the request."
          : null}
      </p> : <p>
        A group creation, update or deletion whose Google outcome stayed unknown keeps that address or group locked. Enter the
        correlation ID (reference) shown with that unknown outcome. WGASuite reads the group once and never resubmits
        the original request.
      </p>}
      <form onSubmit={(event) => void submit(event)}>
        {change ? null : <Input
          label="Correlation ID"
          value={enteredCorrelationId}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => setEnteredCorrelationId(event.target.value)}
        />}
        <Input
          label={`Type “${GROUP_CHANGE_RESOLVE_ACKNOWLEDGEMENT}” to confirm`}
          value={acknowledgement}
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
