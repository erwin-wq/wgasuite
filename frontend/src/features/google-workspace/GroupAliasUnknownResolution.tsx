import { ShieldAlert } from "lucide-react";
import { FormEvent, useEffect, useRef, useState } from "react";

import { ApiError, resolveUnknownGoogleWorkspaceGroupAlias } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input } from "../../components/ui/FormControls";
import type {
  GoogleWorkspaceGroupAliasOperation,
  GoogleWorkspaceGroupAliasReconciliationResult
} from "../../types";

export const GROUP_ALIAS_RESOLVE_ACKNOWLEDGEMENT = "RESOLVE UNKNOWN";
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export interface UnresolvedGroupAliasChange {
  correlationId: string;
  alias: string;
  operation: GoogleWorkspaceGroupAliasOperation;
}

interface GroupAliasUnknownResolutionProps {
  organizationId: string;
  /** The in-session unknown change; without it the administrator enters the correlation ID. */
  change?: UnresolvedGroupAliasChange | null;
  onResolved: (result: GoogleWorkspaceGroupAliasReconciliationResult) => Promise<void> | void;
  onDismiss: () => void;
}

function resolutionError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The unknown outcome could not be resolved. Try again.";
  if (error.code === "google_group_alias_reconciliation_not_available") {
    return "No unresolved group alias change with this reference exists for this organization, or its Google write may still be running. Refresh the aliases and try again later.";
  }
  if (error.code === "missing_scope_or_permission") {
    return "Authorize the Directory group scope and verify the delegated administrator's Groups privilege.";
  }
  if (error.status === 403) return "Only customer administrators can resolve group alias changes.";
  return error.message;
}

/** Customer-admin escape for a group alias add/remove whose Google outcome stayed unknown. */
export function GroupAliasUnknownResolution({
  organizationId,
  change,
  onResolved,
  onDismiss
}: GroupAliasUnknownResolutionProps) {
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
    acknowledgement === GROUP_ALIAS_RESOLVE_ACKNOWLEDGEMENT &&
    !busy;
  const verb = change?.operation === "group_alias_add" ? "add" : "remove";
  const headingId = change ? "group-alias-unknown-heading" : "group-alias-earlier-unknown-heading";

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
      const result = await resolveUnknownGoogleWorkspaceGroupAlias(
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
        {change ? `Resolve the unknown group alias ${verb}` : "Resolve an earlier unknown alias change"}
      </h4>
      {change ? <p>
        The {verb} of <strong>{change.alias}</strong> keeps alias changes for this group locked until it is resolved.
        WGASuite reads the group&apos;s current aliases once, records the change as applied or not applied from what
        Google shows, and never resubmits the original request.
      </p> : <p>
        A group alias add or remove whose Google outcome stayed unknown keeps alias changes for that group locked.
        Enter the correlation ID (reference) shown with that unknown outcome. WGASuite reads the group&apos;s current
        aliases once, records the change as applied or not applied, and never resubmits the original request.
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
          label={`Type “${GROUP_ALIAS_RESOLVE_ACKNOWLEDGEMENT}” to confirm`}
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
