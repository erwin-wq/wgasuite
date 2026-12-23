import { AlertCircle, KeyRound, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { listGoogleWorkspaceUserLicenses } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert, ErrorState, Skeleton } from "../../components/ui/Feedback";
import type { GoogleWorkspaceUser, GoogleWorkspaceUserLicenseInventory } from "../../types";
import { licensingErrorMessage } from "./licensingPresentation";
import type { OffboardingPanelProps } from "./offboarding/offboardingContract";
import { UserLicenseChanges } from "./UserLicenseChanges";

interface UserLicensesProps extends OffboardingPanelProps {
  organizationId: string;
  user: GoogleWorkspaceUser;
  /** Customer administrators get the guarded LIC-001.2 assign / change / remove actions. */
  canMutate?: boolean;
}

export function UserLicenses({
  organizationId,
  user,
  canMutate = false,
  onChanged,
  onUnresolvedChange,
  removeOnly = false
}: UserLicensesProps) {
  const [changeMessage, setChangeMessage] = useState<string | null>(null);
  const [inventory, setInventory] = useState<GoogleWorkspaceUserLicenseInventory | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  const sequence = useRef(0);

  const load = useCallback(async () => {
    const request = ++sequence.current;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    setInventory(null);
    setError(null);
    setLoading(true);
    try {
      const result = await listGoogleWorkspaceUserLicenses(
        organizationId,
        user.id,
        nextController.signal
      );
      if (request !== sequence.current || nextController.signal.aborted) return;
      setInventory(result);
    } catch (caught) {
      if (request !== sequence.current || nextController.signal.aborted) return;
      setError(licensingErrorMessage(caught));
    } finally {
      if (request === sequence.current) setLoading(false);
    }
  }, [organizationId, user.id]);

  useEffect(() => {
    sequence.current += 1;
    controller.current?.abort();
    controller.current = null;
    setInventory(null);
    setError(null);
    setLoading(false);
    setChangeMessage(null);
    return () => controller.current?.abort();
  }, [organizationId, user.id]);

  return (
    <section
      className="user-detail-section user-admin-role-assignments user-licenses"
      aria-labelledby="user-licenses-heading"
    >
      <div className="user-detail-section-heading user-admin-role-assignments__heading">
        <KeyRound aria-hidden="true" />
        <div>
          <h4 id="user-licenses-heading">Licenses</h4>
          <p>On-demand, read-only license assignments for this verified user.</p>
        </div>
        <Button
          type="button"
          variant="secondary"
          size="sm"
          disabled={loading}
          onClick={() => void load()}
        >
          <RefreshCw className={loading ? "spin" : ""} aria-hidden="true" />
          {inventory || error ? "Refresh licenses" : "Load licenses"}
        </Button>
      </div>

      {/* Outside the results: a confirmed change must stay visible when the reload fails. */}
      {changeMessage ? <Alert variant="success">{changeMessage}</Alert> : null}
      {loading ? (
        <div aria-busy="true">
          <span className="sr-only">Loading licenses.</span>
          <Skeleton lines={3} />
        </div>
      ) : null}
      {error ? (
        <ErrorState title="Licenses unavailable" actionLabel="Try again" onAction={() => void load()}>
          {error}
        </ErrorState>
      ) : null}
      {!loading && !error && !inventory ? (
        <div className="user-admin-role-assignments__idle">
          <KeyRound aria-hidden="true" />
          <p>Load licenses to check this user against WGASuite's reviewed product catalogue.</p>
        </div>
      ) : null}
      {inventory ? (
        <div className="user-admin-role-assignments__results">
          {inventory.incomplete ? (
            <Alert variant="warning" title="Incomplete license check">
              {inventory.unchecked_sku_count} catalogued SKUs could not be checked within the read
              budget. Refresh to try again.
            </Alert>
          ) : null}
          {inventory.assignments.length === 0 ? (
            <div className="user-admin-role-assignments__empty" role="status">
              <KeyRound aria-hidden="true" />
              Google returned no catalogued license assignment for this user.
            </div>
          ) : (
            <ul className="user-admin-role-assignments__list">
              {inventory.assignments.map((assignment) => (
                <li key={`${assignment.product_id}:${assignment.sku_id}`}>
                  <div className="user-admin-role-assignments__title">
                    <div>
                      <strong>{assignment.sku_name}</strong>
                      <code>{assignment.sku_id}</code>
                    </div>
                  </div>
                  <dl>
                    <div><dt>Product</dt><dd>{assignment.product_name}</dd></div>
                    <div><dt>Product ID</dt><dd><code>{assignment.product_id}</code></dd></div>
                  </dl>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
      {/* Always mounted, so a reload or a failed load cannot drop an unresolved change. */}
      <UserLicenseChanges
        organizationId={organizationId}
        user={user}
        assignments={inventory?.assignments ?? null}
        canMutate={canMutate}
        onChanged={(message) => {
          setChangeMessage(message);
          void load();
          onChanged?.();
        }}
        onUnresolvedChange={onUnresolvedChange}
        removeOnly={removeOnly}
      />
      {inventory && inventory.unavailable_product_ids.length > 0 ? (
        <p className="user-admin-role-assignments__uncertainty">
          <AlertCircle aria-hidden="true" />
          {inventory.unavailable_product_ids.length} products are not available to this tenant
          or could not be read and were skipped.
        </p>
      ) : null}
    </section>
  );
}
