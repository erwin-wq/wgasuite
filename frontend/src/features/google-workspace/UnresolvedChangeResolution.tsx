import { ShieldAlert } from "lucide-react";
import { FormEvent, useEffect, useRef, useState } from "react";

import { ApiError, resolveGoogleWorkspaceUserUnresolvedChange } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input } from "../../components/ui/FormControls";
import type { GoogleWorkspaceUserUnresolvedChangeResolution } from "../../types";

const TYPED_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN";
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

interface UnresolvedChangeResolutionProps {
  organizationId: string;
  canResolve: boolean;
}

function resolutionError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The change could not be resolved. Try again.";
  if (error.code === "google_user_mutation_resolution_not_available") {
    return "No unresolved delete, restore or password change with this correlation ID exists for this organization, or it is still inside its execution lease.";
  }
  if (error.status === 403) return "Only a WGASuite platform administrator can resolve unresolved user changes.";
  return error.message;
}

/** Platform-admin escape for an unknown delete/restore/password outcome (read-only observation). */
export function UnresolvedChangeResolution({ organizationId, canResolve }: UnresolvedChangeResolutionProps) {
  const [correlationId, setCorrelationId] = useState("");
  const [acknowledgement, setAcknowledgement] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<GoogleWorkspaceUserUnresolvedChangeResolution | null>(null);
  const controller = useRef<AbortController | null>(null);
  const inFlight = useRef(false);

  useEffect(() => () => controller.current?.abort(), []);

  if (!canResolve || !organizationId) return null;

  const trimmed = correlationId.trim();
  const ready = UUID_PATTERN.test(trimmed) && acknowledgement === TYPED_ACKNOWLEDGEMENT && !busy;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!ready || inFlight.current) return;
    inFlight.current = true;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const resolved = await resolveGoogleWorkspaceUserUnresolvedChange(organizationId, trimmed, nextController.signal);
      if (nextController.signal.aborted) return;
      setResult(resolved);
      setCorrelationId("");
      setAcknowledgement("");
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
    <section className="user-lifecycle-preview" aria-labelledby="unresolved-change-heading">
      <h3 id="unresolved-change-heading">
        <ShieldAlert aria-hidden="true" /> Resolve an unresolved user change
      </h3>
      <p>
        A delete, restore or password change whose Google outcome stayed unknown keeps the account locked for new
        changes. Enter the correlation ID shown with that unknown outcome. WGASuite reads the current account state
        once, closes the change as reconciled or failed, and never repeats the original request. Password changes
        are closed as an acknowledged unknown without claiming success.
      </p>
      <form onSubmit={(event) => void submit(event)}>
        <Input
          label="Correlation ID"
          value={correlationId}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => setCorrelationId(event.target.value)}
        />
        <Input
          label={`Type “${TYPED_ACKNOWLEDGEMENT}” to confirm`}
          value={acknowledgement}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => setAcknowledgement(event.target.value)}
        />
        <Button type="submit" variant="secondary" disabled={!ready}>
          {busy ? "Observing…" : "Observe and resolve"}
        </Button>
      </form>
      {error ? <Alert variant="danger">{error}</Alert> : null}
      {result ? (
        <Alert
          variant={result.final_status === "failed" ? "warning" : "success"}
          title={result.final_status === "failed" ? "Closed as not applied" : "Closed as reconciled"}
        >
          {result.message}
        </Alert>
      ) : null}
    </section>
  );
}
