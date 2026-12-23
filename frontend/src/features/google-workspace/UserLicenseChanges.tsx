import { AlertTriangle, KeyRound, ShieldAlert } from "lucide-react";
import { FormEvent, useEffect, useId, useMemo, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceLicenseChange,
  getGoogleWorkspaceLicenseChangeCatalogue,
  previewGoogleWorkspaceLicenseChange,
  reauthenticateGoogleWorkspaceLicenseChange,
  reconcileGoogleWorkspaceLicenseChange,
  resolveGoogleWorkspaceLicenseChangeUnknown
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Select } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceLicenseChangeIntent,
  GoogleWorkspaceLicenseChangeOperation,
  GoogleWorkspaceLicenseChangePreview,
  GoogleWorkspaceLicenseChangeReconciliationResult,
  GoogleWorkspaceLicenseWritableProduct,
  GoogleWorkspaceUser,
  GoogleWorkspaceUserLicenseAssignment
} from "../../types";
import { LICENSING_SCOPE_MESSAGE } from "./licensingPresentation";
import type { OffboardingPanelProps } from "./offboarding/offboardingContract";
import { UnconfirmedChangeNotice } from "./UnconfirmedChangeNotice";
import { UnresolvedChangeNotice } from "./UnresolvedChangeNotice";
import { isUnansweredChange, useUnresolvedReport } from "./useUnresolvedReport";

export const LICENSE_RESOLVE_ACKNOWLEDGEMENT = "ACKNOWLEDGE UNKNOWN";

interface UserLicenseChangesProps extends Omit<OffboardingPanelProps, "onChanged"> {
  organizationId: string;
  user: GoogleWorkspaceUser;
  /** `null` while the licenses are not loaded; an unresolved change stays visible then. */
  assignments: GoogleWorkspaceUserLicenseAssignment[] | null;
  canMutate: boolean;
  /** Called once per confirmed change, never for one that turned out not to be applied. */
  onChanged: (message: string) => void;
}

interface Selection {
  operation: GoogleWorkspaceLicenseChangeOperation;
  /** The held assignment for change/remove. */
  assignment: GoogleWorkspaceUserLicenseAssignment | null;
}

const TITLES: Record<GoogleWorkspaceLicenseChangeOperation, string> = {
  license_assign: "Assign a license",
  license_reassign: "Change license",
  license_remove: "Remove license"
};
const EXECUTE_LABELS: Record<GoogleWorkspaceLicenseChangeOperation, string> = {
  license_assign: "Assign license once",
  license_reassign: "Change license once",
  license_remove: "Remove license once"
};

function licenseChangeError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The license change could not be completed safely.";
  switch (error.code) {
    case "license_change_reauthentication_failed":
      return "Your WGASuite password was not accepted. No license change was prepared.";
    case "licensing_scope_not_granted":
      return LICENSING_SCOPE_MESSAGE.replace(
        "WGASuite only reads licenses with this scope.",
        "License changes use the same scope and require a delegated administrator with license-management privileges."
      );
    case "licensing_api_not_enabled":
      return "The Enterprise License Manager API is not enabled in the service account's Google Cloud project.";
    case "license_seats_unavailable":
      return "Google reported that no license of this SKU is available. Buy or free a license in the Admin console (Billing), then review the assignment again.";
    case "license_already_assigned":
      return "The user already holds a license for this product. Refresh the licenses and use Change instead.";
    case "license_assignment_not_found":
      return "The user no longer holds the selected license. Refresh the licenses.";
    case "license_product_not_available":
      return "This product is not available to the tenant, or the delegated administrator cannot manage it.";
    case "license_change_rejected":
      return "Google rejected the license change. Nothing was retried; review the subscription and the user's licenses.";
    case "license_target_protected":
      return "Administrator accounts are protected from license removal or change in WGASuite.";
    case "license_sku_not_writable":
      return "This SKU is not reviewed for license changes in WGASuite.";
    case "license_state_incomplete":
      return "The user's current licenses could not be read completely. Nothing was changed; try again.";
    case "license_change_unresolved":
      return "An earlier license change for this user has an unknown outcome. Resolve it before starting a new change.";
    case "google_forbidden":
      return "Google denied the license change. Verify that the delegated administrator can manage licenses.";
    case "google_rate_limited":
      return "Google rate-limited the request. Nothing was retried; wait a moment and review again.";
    case "license_change_state_changed":
    case "license_change_confirmation_expired":
    case "license_change_confirmation_used":
    case "license_change_confirmation_invalid":
    case "license_change_reauthentication_required":
      return "The user, licenses, tenant connection, session or approval changed. Close this dialog and review the change again.";
    case "license_change_typed_confirmation_invalid":
      return "The typed confirmation does not match. Nothing was sent to Google.";
    case "license_change_reconciliation_not_available":
      return "No unresolved license change with this reference exists for this organization, or its Google write may still be running. Try again later.";
    case "google_user_admin_protected":
    case "google_user_self_protected":
    case "google_user_service_account_protected":
    case "google_user_guest_protected":
    case "google_user_archived":
    case "google_user_deleted":
      return "This account is protected and its licenses cannot be changed through this workflow.";
    default:
      return error.message;
  }
}

function writable(
  catalogue: GoogleWorkspaceLicenseWritableProduct[] | null,
  assignment: GoogleWorkspaceUserLicenseAssignment
): GoogleWorkspaceLicenseWritableProduct | null {
  const product = catalogue?.find((item) => item.product_id === assignment.product_id) ?? null;
  return product && product.skus.some((sku) => sku.sku_id === assignment.sku_id) ? product : null;
}

const NO_ASSIGNMENTS: GoogleWorkspaceUserLicenseAssignment[] = [];

/** Guarded assign / change / remove for one verified user (LIC-001.2). */
export function UserLicenseChanges({
  organizationId,
  user,
  assignments: loadedAssignments,
  canMutate,
  onChanged,
  onUnresolvedChange,
  removeOnly = false
}: UserLicenseChangesProps) {
  const loaded = loadedAssignments !== null;
  const assignments = loadedAssignments ?? NO_ASSIGNMENTS;
  const [catalogue, setCatalogue] = useState<GoogleWorkspaceLicenseWritableProduct[] | null>(null);
  const [catalogueError, setCatalogueError] = useState<string | null>(null);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [productId, setProductId] = useState("");
  const [skuId, setSkuId] = useState("");
  const [acknowledged, setAcknowledged] = useState(false);
  const [localPassword, setLocalPassword] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceLicenseChangePreview | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [unknown, setUnknown] = useState<{
    correlationId: string;
    result: GoogleWorkspaceLicenseChangeReconciliationResult | null;
  } | null>(null);
  const [resolveAcknowledgement, setResolveAcknowledgement] = useState("");
  /** The dialog was closed while its outcome is unknown; everything in it is kept. */
  const [parked, setParked] = useState(false);
  const [referenceClosed, setReferenceClosed] = useState(false);
  /** A submitted change got no usable answer and cannot be reconciled. */
  const [unanswered, setUnanswered] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const inFlight = useRef(false);
  const reasonId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const firstField = useRef<HTMLSelectElement>(null);

  const adminProtected = user.is_super_admin !== false || user.is_delegated_admin !== false;
  const heldProducts = useMemo(
    () => new Set(assignments.map((assignment) => assignment.product_id)),
    [assignments]
  );
  const assignableProducts = useMemo(
    () => (catalogue ?? []).filter((product) => !heldProducts.has(product.product_id)),
    [catalogue, heldProducts]
  );

  const unresolved = unknown !== null && unknown.result?.status !== "observed_not_applied";
  const isExecuting = busy && preview !== null && unknown === null;
  useUnresolvedReport(unresolved || isExecuting || unanswered, onUnresolvedChange);
  const locked = unresolved || (unanswered && onUnresolvedChange !== undefined);

  function reset() {
    setProductId("");
    setSkuId("");
    setAcknowledged(false);
    setLocalPassword("");
    setPreview(null);
    setTypedConfirmation("");
    setUnknown(null);
    setResolveAcknowledgement("");
    setParked(false);
    setReferenceClosed(false);
    setError(null);
    setBusy(false);
    inFlight.current = false;
  }

  useEffect(() => {
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    setSelection(null);
    setUnanswered(false);
    reset();
  }, [organizationId, user.id]);

  useEffect(() => {
    if (!canMutate || !loaded) return;
    const nextController = new AbortController();
    setCatalogueError(null);
    getGoogleWorkspaceLicenseChangeCatalogue(organizationId, nextController.signal)
      .then((result) => {
        if (!nextController.signal.aborted) setCatalogue(result.products);
      })
      .catch((caught: unknown) => {
        if (!nextController.signal.aborted) setCatalogueError(licenseChangeError(caught));
      });
    return () => nextController.abort();
  }, [organizationId, canMutate, loaded]);

  useEffect(() => () => controller.current?.abort(), []);

  if (!canMutate) return null;

  function open(operation: GoogleWorkspaceLicenseChangeOperation, assignment: GoogleWorkspaceUserLicenseAssignment | null) {
    reset();
    if (assignment) setProductId(assignment.product_id);
    setSelection({ operation, assignment });
  }

  function discard() {
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    setSelection(null);
    reset();
  }

  function close() {
    if (busy && preview) return;
    if (unresolved) setParked(true);
    else discard();
  }

  function intent(): GoogleWorkspaceLicenseChangeIntent | null {
    if (!selection) return null;
    if (selection.operation === "license_assign") {
      return productId && skuId
        ? { operation: "license_assign", product_id: productId, sku_id: skuId, new_sku_id: null }
        : null;
    }
    if (!selection.assignment) return null;
    if (selection.operation === "license_remove") {
      return {
        operation: "license_remove",
        product_id: selection.assignment.product_id,
        sku_id: selection.assignment.sku_id,
        new_sku_id: null
      };
    }
    return skuId
      ? {
          operation: "license_reassign",
          product_id: selection.assignment.product_id,
          sku_id: selection.assignment.sku_id,
          new_sku_id: skuId
        }
      : null;
  }

  const currentIntent = intent();
  const needsReauthentication = selection !== null && selection.operation !== "license_assign";
  const formReady =
    currentIntent !== null && acknowledged && (!needsReauthentication || localPassword.length > 0) && !busy;

  async function prepare(event: FormEvent) {
    event.preventDefault();
    const values = intent();
    if (!values || !formReady) return;
    const current = ++generation.current;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    const transientPassword = localPassword;
    setLocalPassword("");
    setBusy(true);
    setError(null);
    try {
      let reauthenticationToken: string | null = null;
      if (values.operation !== "license_assign") {
        const grant = await reauthenticateGoogleWorkspaceLicenseChange(
          organizationId,
          { ...values, target_google_id: user.id, password: transientPassword },
          nextController.signal
        );
        reauthenticationToken = grant.reauthentication_token;
      }
      const result = await previewGoogleWorkspaceLicenseChange(
        organizationId,
        {
          ...values,
          target_google_id: user.id,
          impact_acknowledged: acknowledged,
          reauthentication_token: reauthenticationToken
        },
        nextController.signal
      );
      if (generation.current === current) {
        setTypedConfirmation("");
        setPreview(result);
      }
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setError(licenseChangeError(requestError));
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
    if (preview.typed_confirmation && typedConfirmation !== preview.typed_confirmation) return;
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
    const values: GoogleWorkspaceLicenseChangeIntent = {
      operation: preview.operation,
      product_id: preview.product_id,
      sku_id: preview.sku_id,
      new_sku_id: preview.new_sku_id
    };
    try {
      const result = await executeGoogleWorkspaceLicenseChange(
        organizationId,
        {
          ...values,
          confirmation_token: preview.confirmation_token,
          typed_confirmation: preview.typed_confirmation ? typedConfirmation : null,
          impact_acknowledged: true
        },
        nextController.signal
      );
      if (generation.current === current) {
        setSelection(null);
        reset();
        onChanged(result.message);
      }
    } catch (requestError) {
      if (nextController.signal.aborted || generation.current !== current) return;
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        const correlationId = requestError.correlationId ?? "";
        try {
          const result = await reconcileGoogleWorkspaceLicenseChange(
            organizationId,
            preview.confirmation_token,
            nextController.signal
          );
          if (generation.current !== current) return;
          if (result.status === "observed_applied_unattributed") {
            setSelection(null);
            reset();
            onChanged(result.message);
          } else {
            setUnknown({ correlationId: result.correlation_id || correlationId, result });
          }
        } catch {
          if (generation.current === current) setUnknown({ correlationId, result: null });
        }
      } else {
        if (isUnansweredChange(requestError)) setUnanswered(true);
        setError(licenseChangeError(requestError));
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
    if (!unknown || resolveAcknowledgement !== LICENSE_RESOLVE_ACKNOWLEDGEMENT || busy) return;
    const current = ++generation.current;
    const nextController = new AbortController();
    controller.current = nextController;
    setBusy(true);
    setError(null);
    try {
      const result = await resolveGoogleWorkspaceLicenseChangeUnknown(
        organizationId,
        unknown.correlationId,
        resolveAcknowledgement,
        nextController.signal
      );
      if (generation.current !== current) return;
      if (result.status === "observed_applied_unattributed") {
        setSelection(null);
        reset();
        onChanged(result.message);
      } else {
        setUnknown({ correlationId: unknown.correlationId, result });
      }
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setError(licenseChangeError(requestError));
        setReferenceClosed(
          requestError instanceof ApiError && requestError.code === "license_change_reconciliation_not_available"
        );
      }
    } finally {
      if (generation.current === current) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  const selectedProduct =
    selection?.operation === "license_assign"
      ? assignableProducts.find((product) => product.product_id === productId) ?? null
      : selection?.assignment
        ? writable(catalogue, selection.assignment)
        : null;
  const skuOptions = (selectedProduct?.skus ?? [])
    .filter((sku) => sku.sku_id !== selection?.assignment?.sku_id)
    .map((sku) => ({ value: sku.sku_id, label: `${sku.sku_name} (${sku.sku_id})` }));

  return (
    <>
      {parked && unknown && selection ? (
        <UnresolvedChangeNotice
          title={`${TITLES[selection.operation]}: outcome unknown`}
          correlationId={unknown.correlationId}
          onReopen={() => setParked(false)}
          onDismiss={referenceClosed ? discard : undefined}
        />
      ) : null}
      {unanswered && onUnresolvedChange ? (
        <UnconfirmedChangeNotice onGiveUp={() => setUnanswered(false)} />
      ) : null}
      {loaded ? (
        <div className="user-license-changes">
          {removeOnly ? null : (
            <div className="user-license-changes__actions">
              <Button
                ref={trigger}
                variant="secondary"
                size="sm"
                onClick={() => open("license_assign", null)}
                disabled={catalogue === null || assignableProducts.length === 0 || locked}
              >
                <KeyRound aria-hidden="true" /> Assign license
              </Button>
            </div>
          )}
          {catalogueError ? <Alert variant="warning">{catalogueError}</Alert> : null}
          {assignments.length > 0 ? (
            <ul className="user-license-changes__list" aria-label="License changes">
              {assignments.map((assignment, index) => {
                const reviewed = writable(catalogue, assignment) !== null;
                const blocked = adminProtected || !reviewed || locked;
                const isReadOnly = catalogue !== null && !reviewed;
                const readOnlyId = isReadOnly ? `${reasonId}-${index}` : undefined;
                return (
                  <li key={`${assignment.product_id}:${assignment.sku_id}`}>
                    <span>{assignment.sku_name}</span>
                    {removeOnly ? null : (
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={blocked}
                        onClick={() => open("license_reassign", assignment)}
                        aria-label={`Change ${assignment.sku_name}`}
                      >
                        Change
                      </Button>
                    )}
                    <Button
                      variant="danger"
                      size="sm"
                      disabled={blocked}
                      aria-describedby={readOnlyId}
                      onClick={() => open("license_remove", assignment)}
                      aria-label={`Remove ${assignment.sku_name}`}
                    >
                      Remove
                    </Button>
                    {isReadOnly ? (
                      <small id={readOnlyId}>
                        WGASuite cannot {removeOnly ? "remove" : "change or remove"} this license type.
                        Use the Google Admin console.
                      </small>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          ) : null}
          {adminProtected && assignments.length > 0 ? (
            <p className="user-lifecycle-note">
              Administrator accounts are protected: their licenses cannot be changed or removed here.
            </p>
          ) : null}
        </div>
      ) : null}

      <Modal
        open={selection !== null && !parked}
        onClose={close}
        title={selection ? TITLES[selection.operation] : "License change"}
        description="One no-retry Google License Manager request after a separate, expiring approval."
        initialFocusRef={firstField}
        restoreFocusRef={trigger}
        closeDisabled={busy && preview !== null}
        className="user-lifecycle-modal"
        footer={preview && !unknown ? (
          <>
            <Button variant="secondary" onClick={close} disabled={busy}>Cancel</Button>
            <Button
              variant={preview.operation === "license_assign" ? "primary" : "danger"}
              onClick={() => void execute()}
              loading={busy}
              disabled={
                preview.typed_confirmation !== null && typedConfirmation !== preview.typed_confirmation
              }
            >
              {EXECUTE_LABELS[preview.operation]}
            </Button>
          </>
        ) : undefined}
      >
        {selection && !preview && !unknown ? (
          <form className="user-lifecycle-form" onSubmit={(event) => void prepare(event)}>
            <dl className="user-lifecycle-summary">
              <div><dt>Target</dt><dd>{user.primary_email}</dd></div>
              {selection.assignment ? (
                <div><dt>Current license</dt><dd>{selection.assignment.sku_name}</dd></div>
              ) : null}
            </dl>
            {selection.operation === "license_assign" ? (
              <Select
                ref={firstField}
                label="Product"
                required
                value={productId}
                onChange={(event) => { setProductId(event.target.value); setSkuId(""); }}
                options={[
                  { value: "", label: "Select a product" },
                  ...assignableProducts.map((product) => ({
                    value: product.product_id,
                    label: product.product_name
                  }))
                ]}
              />
            ) : null}
            {selection.operation !== "license_remove" ? (
              <Select
                ref={selection.operation === "license_reassign" ? firstField : undefined}
                label={selection.operation === "license_assign" ? "License (SKU)" : "New license (SKU)"}
                required
                value={skuId}
                disabled={!selectedProduct}
                onChange={(event) => setSkuId(event.target.value)}
                options={[{ value: "", label: "Select a SKU" }, ...skuOptions]}
              />
            ) : null}
            <Alert
              variant={selection.operation === "license_assign" ? "warning" : "danger"}
              icon={<AlertTriangle aria-hidden="true" />}
              title="Impact"
            >
              {selection.operation === "license_assign"
                ? "Google may start billing for this license, and an Annual/Fixed-Term Plan needs an available seat. The user gains the services of the SKU."
                : selection.operation === "license_reassign"
                  ? "Services not included in the new SKU stop working for this user; their data may become inaccessible. Billing follows the new SKU."
                  : "The user loses the services of this SKU (for the last Google Workspace license: Gmail, Drive, Calendar and Meet). Data retention follows Google's policy; export what is needed first."}
            </Alert>
            <label className="user-lifecycle-checkbox">
              <input
                type="checkbox"
                checked={acknowledged}
                onChange={(event) => setAcknowledged(event.target.checked)}
              />
              I understand the access, data and billing impact of this license change.
            </label>
            {needsReauthentication ? (
              <Input
                label="Your WGASuite password"
                type="password"
                value={localPassword}
                required
                autoComplete="current-password"
                hint="Required for recent server-verified reauthentication. It is not sent to Google."
                onChange={(event) => setLocalPassword(event.target.value)}
              />
            ) : null}
            {error ? <Alert variant="danger">{error}</Alert> : null}
            <div className="user-lifecycle-form-actions">
              <Button variant="secondary" onClick={close}>Cancel</Button>
              <Button type="submit" loading={busy} disabled={!formReady}>
                {needsReauthentication ? "Reauthenticate and review" : "Review change"}
              </Button>
            </div>
          </form>
        ) : null}

        {preview && !unknown ? (
          <div className="user-lifecycle-preview">
            <dl className="user-lifecycle-summary">
              <div><dt>Verified target</dt><dd>{preview.primary_email}</dd></div>
              <div><dt>Immutable user ID</dt><dd>{preview.target_google_id}</dd></div>
              <div><dt>Product</dt><dd>{preview.product_name}</dd></div>
              <div>
                <dt>{preview.operation === "license_assign" ? "License" : "Current license"}</dt>
                <dd>{preview.sku_name} <code>{preview.sku_id}</code></dd>
              </div>
              {preview.new_sku_name ? (
                <div><dt>New license</dt><dd>{preview.new_sku_name} <code>{preview.new_sku_id}</code></dd></div>
              ) : null}
            </dl>
            <Alert
              variant={preview.operation === "license_assign" ? "warning" : "danger"}
              icon={<AlertTriangle aria-hidden="true" />}
              title="One no-retry license request"
            >
              <p>{preview.effect}</p>
              <ul className="user-lifecycle-warnings">
                {preview.impact_warnings.map((warning) => <li key={warning}>{warning}</li>)}
              </ul>
            </Alert>
            {preview.typed_confirmation ? (
              <Input
                label={`Type “${preview.typed_confirmation}” to confirm`}
                value={typedConfirmation}
                autoComplete="off"
                spellCheck={false}
                onChange={(event) => setTypedConfirmation(event.target.value)}
              />
            ) : null}
            {error ? <Alert variant="danger">{error}</Alert> : null}
          </div>
        ) : null}

        {unknown ? (
          <div className="user-lifecycle-preview">
            <Alert
              variant={unknown.result?.status === "observed_not_applied" ? "danger" : "warning"}
              title={
                unknown.result?.status === "observed_not_applied"
                  ? "License change was not applied"
                  : "Outcome remains unknown"
              }
            >
              {unknown.result?.message ??
                "Google did not confirm the outcome. WGASuite will not retry the license change."}
            </Alert>
            <p>
              WGASuite will not retry. Correlation ID: <code>{unknown.correlationId}</code>
            </p>
            {unknown.result?.status !== "observed_not_applied" ? (
              <form className="user-lifecycle-form" onSubmit={(event) => void resolve(event)}>
                <h5>
                  <ShieldAlert aria-hidden="true" /> Resolve the unknown outcome
                </h5>
                <p>
                  WGASuite reads the user&apos;s license once and records the change as applied or not
                  applied from what Google shows. It never resubmits the original request.
                </p>
                <Input
                  label={`Type “${LICENSE_RESOLVE_ACKNOWLEDGEMENT}” to confirm`}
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
                    disabled={resolveAcknowledgement !== LICENSE_RESOLVE_ACKNOWLEDGEMENT}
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
    </>
  );
}
