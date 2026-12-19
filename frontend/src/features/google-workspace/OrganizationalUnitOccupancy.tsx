import { Loader2, RefreshCw, Users } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, getGoogleWorkspaceOrganizationalUnitOccupancy } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert, Badge } from "../../components/ui/Feedback";
import type { GoogleWorkspaceOrganizationalUnitOccupancy } from "../../types";
import {
  DIRECTORY_ORGUNIT_READONLY_SCOPE,
  DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,
  DIRECTORY_USER_READONLY_SCOPE
} from "./scopes";

interface OrganizationalUnitOccupancyProps {
  organizationId: string;
  unit: { id: string; name: string; path: string };
}

type OccupancyState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; value: GoogleWorkspaceOrganizationalUnitOccupancy };

function occupancyErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Occupancy could not be loaded. Check the connection and try again.";
  }
  if (
    error.code === "missing_scope_or_permission" ||
    error.code === "delegation_rejected" ||
    error.code === "google_forbidden"
  ) {
    return `Google denied the occupancy read. Authorize ${DIRECTORY_ORGUNIT_READONLY_SCOPE} and ${DIRECTORY_USER_READONLY_SCOPE} for this connector's Domain-Wide Delegation client.`;
  }
  if (error.code === "google_orgunit_not_found") {
    return "Google no longer reports this Organizational Unit. Refresh the hierarchy.";
  }
  if (error.code === "google_rate_limited") {
    return "Google rate-limited the occupancy read. Wait a moment and try again.";
  }
  if (
    error.code === "google_service_unavailable" ||
    error.code === "google_network_error" ||
    error.code === "google_timeout"
  ) {
    return "Google Directory is temporarily unavailable. Try again shortly.";
  }
  if (error.status === 403) {
    return "You do not have permission to read occupancy for this customer.";
  }
  return error.message;
}

function coverageUnavailableMessage(reason: string | null): string {
  if (reason === "missing_scope_or_permission" || reason === "delegation_rejected") {
    return `Google denied the role-assignment read. Authorize ${DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE} to see OU-scoped administrator coverage.`;
  }
  return "Google did not return role assignments for this read. User counts are still shown.";
}

function count(value: number, incomplete: boolean): string {
  return incomplete ? `at least ${value}` : String(value);
}

export function OrganizationalUnitOccupancy({ organizationId, unit }: OrganizationalUnitOccupancyProps) {
  const [state, setState] = useState<OccupancyState>({ kind: "idle" });
  const controllerRef = useRef<AbortController | null>(null);
  const headingId = `ou-occupancy-heading-${unit.id.replace(/[^A-Za-z0-9_-]/g, "-")}`;

  useEffect(() => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    setState({ kind: "idle" });
    return () => controllerRef.current?.abort();
  }, [organizationId, unit.id]);

  const load = useCallback(async () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setState({ kind: "loading" });
    try {
      const value = await getGoogleWorkspaceOrganizationalUnitOccupancy(
        organizationId,
        unit.id,
        controller.signal
      );
      if (controller.signal.aborted) return;
      setState({ kind: "loaded", value });
    } catch (error) {
      if (controller.signal.aborted) return;
      setState({ kind: "error", message: occupancyErrorMessage(error) });
    } finally {
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }, [organizationId, unit.id]);

  const isLoading = state.kind === "loading";
  const value = state.kind === "loaded" ? state.value : null;
  const incomplete = value?.users.status === "incomplete";

  return (
    <section className="ou-occupancy" aria-labelledby={headingId} aria-busy={isLoading}>
      <div className="ou-occupancy-heading">
        <h4 id={headingId}>Occupancy and admin coverage</h4>
        <Button variant="secondary" disabled={isLoading} onClick={() => void load()}>
          {isLoading ? (
            <Loader2 className="spin" aria-hidden="true" />
          ) : value ? (
            <RefreshCw aria-hidden="true" />
          ) : (
            <Users aria-hidden="true" />
          )}{" "}
          {value ? "Refresh occupancy" : "Load occupancy"}
        </Button>
      </div>
      {state.kind === "idle" ? (
        <p className="ou-occupancy-hint">
          Read-only counts of users and OU-scoped administrator assignments for {unit.path}. Google is
          only queried when you load them.
        </p>
      ) : null}
      {state.kind === "loading" ? (
        <p className="ou-occupancy-hint" role="status">
          <Loader2 className="spin" aria-hidden="true" /> Counting users and role assignments…
        </p>
      ) : null}
      {state.kind === "error" ? (
        <Alert variant="danger" title="Occupancy unavailable">
          {state.message}
        </Alert>
      ) : null}
      {value ? (
        <>
          {incomplete ? (
            <Alert variant="warning" title="User count incomplete">
              Counting stopped at the read budget of {value.users.page_budget * value.users.page_size} users
              ({value.users.pages_read} pages). The real numbers are at least the values shown.
            </Alert>
          ) : null}
          <dl className="ou-details ou-occupancy-counts">
            <div>
              <dt>Users directly in this unit</dt>
              <dd>{count(value.users.direct_user_count, incomplete)}</dd>
            </div>
            <div>
              <dt>Users including sub-units</dt>
              <dd>{count(value.users.subtree_user_count, incomplete)}</dd>
            </div>
            <div>
              <dt>Direct child units</dt>
              <dd>{value.child_org_unit_count}</dd>
            </div>
            <div>
              <dt>All descendant units</dt>
              <dd>{value.descendant_org_unit_count}</dd>
            </div>
          </dl>
          {value.users.excluded_user_count > 0 ? (
            <p className="ou-occupancy-hint" role="status">
              {value.users.excluded_user_count} user(s) returned by Google outside this path were not
              counted.
            </p>
          ) : null}
          <h5 className="ou-occupancy-subheading">OU-scoped administrator assignments</h5>
          {value.admin_coverage.status === "unavailable" ? (
            <Alert variant="warning" title="Admin coverage unavailable">
              {coverageUnavailableMessage(value.admin_coverage.unavailable_reason)}
            </Alert>
          ) : (
            <>
              {value.admin_coverage.assignments.length === 0 ? (
                <p className="ou-occupancy-hint">
                  No role assignment is scoped to this unit or its parent units.
                </p>
              ) : (
                <ul className="ou-occupancy-assignments">
                  {value.admin_coverage.assignments.map((assignment) => (
                    <li key={assignment.assignment_id}>
                      <div>
                        <strong>{assignment.role_name ?? `Role ${assignment.role_id}`}</strong>
                        <span>
                          {assignment.assignee_type} <code>{assignment.assigned_to}</code>
                        </span>
                        <span>Scope: {assignment.org_unit_path}</span>
                      </div>
                      <Badge variant={assignment.inherited ? "neutral" : "info"}>
                        {assignment.inherited ? "Inherited from parent" : "This unit"}
                      </Badge>
                    </li>
                  ))}
                </ul>
              )}
              <p className="ou-occupancy-hint">
                Customer-wide assignments (apply to every unit):{" "}
                {value.admin_coverage.customer_scope_assignment_count}. Assignments scoped to
                sub-units: {value.admin_coverage.descendant_scope_assignment_count}. Group-derived
                and effective permissions are not evaluated.
              </p>
            </>
          )}
        </>
      ) : null}
    </section>
  );
}
