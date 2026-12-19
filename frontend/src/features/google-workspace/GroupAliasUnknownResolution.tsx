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

export interface UnresolvedGroupAliasChange {
  correlationId: string;
  alias: string;
  operation: GoogleWorkspaceGroupAliasOperation;
}

interface GroupAliasUnknownResolutionProps {
  organizationId: string;
  change: UnresolvedGroupAliasChange;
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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const inFlight = useRef(false);

  useEffect(() => () => controller.current?.abort(), []);

  const ready = acknowledgement === GROUP_ALIAS_RESOLVE_ACKNOWLEDGEMENT && !busy;
  const verb = change.operation === "group_alias_add" ? "add" : "remove";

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
        change.correlationId,
        nextController.signal
      );
      if (nextController.signal.aborted) return;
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
    <section className="group-alias-unknown" aria-labelledby="group-alias-unknown-heading">
      <h4 id="group-alias-unknown-heading">
        <ShieldAlert aria-hidden="true" /> Resolve the unknown group alias {verb}
      </h4>
      <p>
        The {verb} of <strong>{change.alias}</strong> keeps alias changes for this group locked until it is resolved.
        WGASuite reads the group&apos;s current aliases once, records the change as applied or not applied from what
        Google shows, and never resubmits the original request.
      </p>
      <form onSubmit={(event) => void submit(event)}>
        <Input
          label={`Type “${GROUP_ALIAS_RESOLVE_ACKNOWLEDGEMENT}” to confirm`}
          value={acknowledgement}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => setAcknowledgement(event.target.value)}
        />
        <div className="user-profile-form-actions">
          <Button variant="secondary" onClick={onDismiss} disabled={busy}>Leave unresolved</Button>
          <Button type="submit" variant="secondary" loading={busy} disabled={!ready}>
            Check Google and resolve
          </Button>
        </div>
      </form>
      {error ? <Alert variant="danger">{error}</Alert> : null}
    </section>
  );
}
