import { useId } from "react";

import { Alert, Badge } from "../../components/ui/Feedback";
import type {
  GoogleWorkspaceUserOrgUnitMoveAdminCoverage,
  GoogleWorkspaceUserOrgUnitMoveCoverageAssignment
} from "../../types";
import { DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE } from "./scopes";

interface UserOrgUnitMoveAdminCoverageProps {
  coverage: GoogleWorkspaceUserOrgUnitMoveAdminCoverage;
}

type ChangeKind = "gained" | "lost" | "unchanged";

type BadgeVariant = "info" | "warning" | "neutral";

const GROUPS: {
  kind: ChangeKind;
  title: string;
  empty: string;
  badge: BadgeVariant;
  badgeText: string;
}[] = [
  {
    kind: "gained",
    title: "Gain administrative scope",
    empty: "No OU-scoped assignment gains scope over this user.",
    badge: "info",
    badgeText: "Gains"
  },
  {
    kind: "lost",
    title: "Lose administrative scope",
    empty: "No OU-scoped assignment loses scope over this user.",
    badge: "warning",
    badgeText: "Loses"
  },
  {
    kind: "unchanged",
    title: "Keep administrative scope",
    empty: "No OU-scoped assignment covers both units.",
    badge: "neutral",
    badgeText: "Keeps"
  }
];

function unavailableMessage(reason: string | null): string {
  const code = reason ?? "unknown";
  if (reason === "missing_scope_or_permission" || reason === "delegation_rejected") {
    return `Google denied the role-assignment read (${code}). Authorize ${DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE} to see which delegated administrators gain or lose scope. The move can still be reviewed and confirmed.`;
  }
  return `Google did not return role assignments for this preview (${code}). The move can still be reviewed and confirmed.`;
}

function AssignmentList({
  items,
  badge,
  badgeText,
  label
}: {
  items: GoogleWorkspaceUserOrgUnitMoveCoverageAssignment[];
  badge: BadgeVariant;
  badgeText: string;
  label: string;
}) {
  return (
    <ul className="ou-occupancy-assignments" aria-label={label}>
      {items.map((item) => (
        <li key={item.assignment_id}>
          <div>
            <strong>{item.role_name ?? `Role ${item.role_id}`}</strong>
            <span>
              {item.assignee_type} <code>{item.assigned_to}</code>
            </span>
            <span>Scope: {item.org_unit_path}</span>
          </div>
          <Badge variant={badge}>{badgeText}</Badge>
        </li>
      ))}
    </ul>
  );
}

/** Informational admin-coverage diff for the guarded OU move preview (DIR-003.6 follow-up). */
export function UserOrgUnitMoveAdminCoverage({ coverage }: UserOrgUnitMoveAdminCoverageProps) {
  const headingId = useId();
  return (
    <section className="ou-move-coverage" aria-labelledby={headingId}>
      <h4 id={headingId}>Admin coverage change</h4>
      {coverage.status === "unavailable" ? (
        <Alert variant="warning" title="Admin coverage unavailable">
          {unavailableMessage(coverage.unavailable_reason)}
        </Alert>
      ) : (
        <>
          {GROUPS.map(({ kind, title, empty, badge, badgeText }) => {
            const items = coverage[kind];
            return (
              <div key={kind} className="ou-move-coverage-group">
                <h5>
                  {title} ({items.length})
                </h5>
                {items.length === 0 ? (
                  <p className="ou-occupancy-hint">{empty}</p>
                ) : (
                  <AssignmentList items={items} badge={badge} badgeText={badgeText} label={title} />
                )}
              </div>
            );
          })}
          <p className="ou-occupancy-hint">
            Customer-wide assignments (unchanged by a move): {coverage.customer_scope_assignment_count}.
            Group-derived and effective permissions are not evaluated. Informational only; not part of
            the confirmation.
          </p>
        </>
      )}
    </section>
  );
}
