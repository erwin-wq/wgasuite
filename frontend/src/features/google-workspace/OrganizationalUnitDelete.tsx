import { AlertTriangle, CheckCircle2, CircleHelp, Loader2, ShieldAlert, Trash2, XCircle } from "lucide-react";
import { FormEvent, useEffect, useRef, useState } from "react";

import {
  ApiError,
  checkGoogleWorkspaceOrgUnitDelete,
  executeGoogleWorkspaceOrgUnitDelete,
  previewGoogleWorkspaceOrgUnitDelete,
  reauthenticateGoogleWorkspaceOrgUnitDelete,
  reconcileGoogleWorkspaceOrgUnitDelete,
  resolveGoogleWorkspaceOrgUnitDeleteUnknown
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert, Badge } from "../../components/ui/Feedback";
import { Input } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceOrgUnitDeleteCheck,
  GoogleWorkspaceOrgUnitDeleteCheckKey,
  GoogleWorkspaceOrgUnitDeletePreview,
  GoogleWorkspaceOrgUnitDeleteReconciliationResult,
  GoogleWorkspaceOrgUnitEmptinessCheck
} from "../../types";
import { CHROMEOS_DEVICE_READONLY_SCOPE } from "./scopes";

export const ORGUNIT_DELETE_RESOLVE_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN";

interface OrganizationalUnitDeleteProps {
  organizationId: string;
  unit: { id: string; name: string; path: string };
  onDeleted: (message: string) => void;
}

const CHECK_LABELS: Record<GoogleWorkspaceOrgUnitDeleteCheckKey, string> = {
  users: "Users",
  child_org_units: "Child organizational units",
  chromeos_devices: "ChromeOS devices",
  admin_role_assignments: "OU-scoped admin role assignments"
};

type CheckState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; value: GoogleWorkspaceOrgUnitDeleteCheck };

function orgUnitDeleteError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The delete could not be completed safely.";
  switch (error.code) {
    case "google_orgunit_delete_reauthentication_failed":
      return "Your WGASuite password was not accepted. No delete was prepared.";
    case "google_orgunit_delete_not_empty":
      return "The organizational unit is not empty. Nothing was deleted.";
    case "google_orgunit_delete_emptiness_unproven":
      return "WGASuite could not prove that the organizational unit is empty, so it cannot be deleted.";
    case "google_orgunit_delete_target_protected":
      return "The root organizational unit and Workspace Guests are protected and cannot be deleted.";
    case "google_orgunit_delete_privilege_required":
      return "Deleting an organizational unit requires the connector's delegated administrator to be a customer-wide super administrator.";
    case "google_orgunit_delete_rejected":
      return "Google refused the delete, for example because of dependencies WGASuite cannot see (enrolled Chrome browsers, shared drives). Nothing was retried; review the unit in the Admin console.";
    case "google_orgunit_delete_in_progress":
      return "Another change that involves this organizational unit is pending or unresolved. Finish it first.";
    case "google_orgunit_delete_unresolved":
      return "An earlier delete of this organizational unit has an unknown outcome. Resolve it before a new delete.";
    case "google_orgunit_not_found":
      return "Google no longer reports this organizational unit. Refresh the hierarchy.";
    case "google_orgunit_delete_typed_confirmation_invalid":
      return "The typed confirmation does not match. Nothing was sent to Google.";
    case "google_orgunit_delete_state_changed":
    case "google_orgunit_delete_confirmation_expired":
    case "google_orgunit_delete_confirmation_used":
    case "google_orgunit_delete_confirmation_invalid":
    case "google_orgunit_delete_reauthentication_required":
      return "The organizational unit, its evidence, the tenant connection, session or approval changed. Close this dialog and check again.";
    case "google_orgunit_delete_reconciliation_not_available":
      return "No unresolved delete with this reference exists, or its Google request may still be running. Try again later.";
    case "google_rate_limited":
      return "Google rate-limited the request. Nothing was retried; wait a moment and check again.";
    case "google_service_unavailable":
    case "google_network_error":
    case "google_timeout":
      return "Google Directory is temporarily unavailable. Try again shortly.";
    default:
      return error.message;
  }
}

function checksFromError(error: unknown): GoogleWorkspaceOrgUnitEmptinessCheck[] | null {
  if (!(error instanceof ApiError)) return null;
  const detail = error.detail;
  if (typeof detail === "object" && detail !== null && "checks" in detail) {
    const checks = (detail as { checks: unknown }).checks;
    return Array.isArray(checks) ? (checks as GoogleWorkspaceOrgUnitEmptinessCheck[]) : null;
  }
  return null;
}

function statusBadge(check: GoogleWorkspaceOrgUnitEmptinessCheck) {
  if (check.status === "empty") {
    return <Badge variant="success" icon={<CheckCircle2 aria-hidden="true" />}>Empty</Badge>;
  }
  if (check.status === "not_empty") {
    return <Badge variant="danger" icon={<XCircle aria-hidden="true" />}>Not empty</Badge>;
  }
  return <Badge variant="warning" icon={<CircleHelp aria-hidden="true" />}>Not verifiable</Badge>;
}

function countText(check: GoogleWorkspaceOrgUnitEmptinessCheck): string {
  if (check.count === null) return "not verifiable";
  return check.count_complete ? String(check.count) : `at least ${check.count}`;
}

export function EmptinessChecks({
  checks,
  labelledBy
}: {
  checks: GoogleWorkspaceOrgUnitEmptinessCheck[];
  labelledBy?: string;
}) {
  return (
    <ul className="ou-delete-checks" aria-labelledby={labelledBy}>
      {checks.map((check) => (
        <li key={check.key} className={`ou-delete-check ou-delete-check--${check.status}`}>
          <div className="ou-delete-check__heading">
            <strong>{CHECK_LABELS[check.key]}</strong>
            {statusBadge(check)}
          </div>
          <span className="ou-delete-check__count">Count: {countText(check)}</span>
          <p>
            {check.detail}
            {check.key === "chromeos_devices" && check.status === "unverifiable" ? (
              <> Required scope: <code>{CHROMEOS_DEVICE_READONLY_SCOPE}</code></>
            ) : null}
          </p>
        </li>
      ))}
    </ul>
  );
}

/** DIR-003.7 guarded delete of one Organizational Unit that WGASuite has proven empty. */
export function OrganizationalUnitDelete({ organizationId, unit, onDeleted }: OrganizationalUnitDeleteProps) {
  const [check, setCheck] = useState<CheckState>({ kind: "idle" });
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceOrgUnitDeletePreview | null>(null);
  const [blockedChecks, setBlockedChecks] = useState<GoogleWorkspaceOrgUnitEmptinessCheck[] | null>(
    null
  );
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [unknown, setUnknown] = useState<{
    correlationId: string;
    result: GoogleWorkspaceOrgUnitDeleteReconciliationResult | null;
  } | null>(null);
  const [resolveAcknowledgement, setResolveAcknowledgement] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const inFlight = useRef(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const passwordField = useRef<HTMLInputElement>(null);
  const safeId = unit.id.replace(/[^A-Za-z0-9_-]/g, "-");
  const headingId = `ou-delete-heading-${safeId}`;
  const checksHeadingId = `ou-delete-checks-heading-${safeId}`;

  function resetDialog() {
    setPassword("");
    setPreview(null);
    setBlockedChecks(null);
    setTypedConfirmation("");
    setUnknown(null);
    setResolveAcknowledgement("");
    setError(null);
    setBusy(false);
    inFlight.current = false;
  }

  useEffect(() => {
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    setCheck({ kind: "idle" });
    setOpen(false);
    resetDialog();
  }, [organizationId, unit.id]);

  useEffect(() => () => controller.current?.abort(), []);

  async function runCheck() {
    const current = ++generation.current;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    setCheck({ kind: "loading" });
    try {
      const value = await checkGoogleWorkspaceOrgUnitDelete(
        organizationId,
        unit.id,
        nextController.signal
      );
      if (generation.current === current) setCheck({ kind: "loaded", value });
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setCheck({ kind: "error", message: orgUnitDeleteError(requestError) });
      }
    } finally {
      if (generation.current === current) controller.current = null;
    }
  }

  function openDialog() {
    resetDialog();
    setOpen(true);
  }

  function close() {
    if (busy && preview) return;
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    setOpen(false);
    resetDialog();
  }

  function finish(message: string) {
    setOpen(false);
    resetDialog();
    setCheck({ kind: "idle" });
    onDeleted(message);
  }

  async function prepare(event: FormEvent) {
    event.preventDefault();
    if (!password || busy) return;
    const current = ++generation.current;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    const transientPassword = password;
    setPassword("");
    setBusy(true);
    setError(null);
    setBlockedChecks(null);
    try {
      const grant = await reauthenticateGoogleWorkspaceOrgUnitDelete(
        organizationId,
        { org_unit_id: unit.id, password: transientPassword },
        nextController.signal
      );
      const result = await previewGoogleWorkspaceOrgUnitDelete(
        organizationId,
        { org_unit_id: unit.id, reauthentication_token: grant.reauthentication_token },
        nextController.signal
      );
      if (generation.current === current) {
        setTypedConfirmation("");
        setPreview(result);
      }
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setError(orgUnitDeleteError(requestError));
        setBlockedChecks(checksFromError(requestError));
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
      setError("The preview expired. Check again.");
      return;
    }
    inFlight.current = true;
    const current = ++generation.current;
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    try {
      const result = await executeGoogleWorkspaceOrgUnitDelete(
        organizationId,
        { confirmation_token: preview.confirmation_token, typed_confirmation: typedConfirmation },
        nextController.signal
      );
      if (generation.current === current) finish(result.message);
    } catch (requestError) {
      if (nextController.signal.aborted || generation.current !== current) return;
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        const correlationId = requestError.correlationId ?? "";
        try {
          const result = await reconcileGoogleWorkspaceOrgUnitDelete(
            organizationId,
            preview.confirmation_token,
            nextController.signal
          );
          if (generation.current !== current) return;
          if (result.status === "observed_deleted_unattributed") {
            finish(result.message);
          } else {
            setUnknown({ correlationId: result.correlation_id || correlationId, result });
          }
        } catch {
          if (generation.current === current) setUnknown({ correlationId, result: null });
        }
      } else {
        setError(orgUnitDeleteError(requestError));
        setBlockedChecks(checksFromError(requestError));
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
    if (!unknown || resolveAcknowledgement !== ORGUNIT_DELETE_RESOLVE_ACKNOWLEDGEMENT || busy) return;
    const current = ++generation.current;
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    try {
      const result = await resolveGoogleWorkspaceOrgUnitDeleteUnknown(
        organizationId,
        unknown.correlationId,
        resolveAcknowledgement,
        nextController.signal
      );
      if (generation.current !== current) return;
      if (result.status === "observed_deleted_unattributed") {
        finish(result.message);
      } else {
        setUnknown({ correlationId: unknown.correlationId, result });
      }
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setError(orgUnitDeleteError(requestError));
      }
    } finally {
      if (generation.current === current) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  const loaded = check.kind === "loaded" ? check.value : null;
  const deletable = loaded?.deletable === true;

  return (
    <section className="ou-delete" aria-labelledby={headingId} aria-busy={check.kind === "loading"}>
      <div className="ou-delete-heading">
        <h4 id={headingId}>
          <Trash2 aria-hidden="true" /> Delete organizational unit
        </h4>
        <Button
          variant="secondary"
          disabled={check.kind === "loading"}
          onClick={() => void runCheck()}
        >
          {check.kind === "loading" ? <Loader2 className="spin" aria-hidden="true" /> : null}
          {loaded ? "Check again" : "Check if empty"}
        </Button>
      </div>
      <p className="ou-delete-hint">
        {unit.path} can only be deleted when WGASuite proves it holds no users, child organizational
        units, ChromeOS devices or OU-scoped admin role assignments. A check that cannot run blocks
        the delete.
      </p>
      {check.kind === "error" ? <Alert variant="danger">{check.message}</Alert> : null}
      {loaded ? (
        <>
          <h5 id={checksHeadingId} className="sr-only">Emptiness checks for {loaded.path}</h5>
          <EmptinessChecks checks={loaded.checks} labelledBy={checksHeadingId} />
          {!deletable ? (
            <Alert variant="warning" title="Delete unavailable">
              {loaded.blocking_code === "google_orgunit_delete_not_empty"
                ? "This organizational unit is not empty. Move its contents first, then check again."
                : "Emptiness could not be proven for every check. Resolve the checks marked “Not verifiable”, then check again."}
            </Alert>
          ) : null}
          <details className="ou-delete-limitations">
            <summary>Known limitations</summary>
            <ul>
              {loaded.known_limitations.map((item) => <li key={item}>{item}</li>)}
            </ul>
          </details>
        </>
      ) : null}
      <Button
        ref={trigger}
        variant="danger"
        disabled={!deletable}
        onClick={openDialog}
        aria-describedby={headingId}
      >
        <Trash2 aria-hidden="true" /> Delete organizational unit…
      </Button>

      <Modal
        open={open}
        onClose={close}
        title={`Delete ${unit.path}`}
        description="One no-retry orgunits.delete request after a separate, expiring approval. Emptiness is checked again immediately before the request."
        initialFocusRef={passwordField}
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
              Delete organizational unit once
            </Button>
          </>
        ) : undefined}
      >
        {!preview && !unknown ? (
          <form className="user-lifecycle-form" onSubmit={(event) => void prepare(event)}>
            <Alert variant="danger" icon={<AlertTriangle aria-hidden="true" />} title="Irreversible">
              Deleting an organizational unit cannot be undone. Re-creating it produces a new ID;
              settings applied directly to it are lost.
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
            {blockedChecks ? <EmptinessChecks checks={blockedChecks} /> : null}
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
              <div><dt>Organizational unit</dt><dd>{preview.path}</dd></div>
              <div><dt>Immutable ID</dt><dd><code>{preview.org_unit_id}</code></dd></div>
              <div><dt>Parent</dt><dd>{preview.parent_path}</dd></div>
            </dl>
            <EmptinessChecks checks={preview.checks} />
            <Alert variant="danger" icon={<AlertTriangle aria-hidden="true" />} title="One no-retry delete request">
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
                  ? "Organizational unit was not deleted"
                  : "Outcome remains unknown"
              }
            >
              {unknown.result?.message ??
                "Google did not confirm the outcome. WGASuite will not retry the delete."}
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
                  WGASuite reads the organizational unit once and records the delete as applied
                  (unit absent) or not applied (unit present). It never resubmits the request.
                </p>
                <Input
                  label={`Type “${ORGUNIT_DELETE_RESOLVE_ACKNOWLEDGEMENT}” to confirm`}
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
                    disabled={resolveAcknowledgement !== ORGUNIT_DELETE_RESOLVE_ACKNOWLEDGEMENT}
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
    </section>
  );
}
