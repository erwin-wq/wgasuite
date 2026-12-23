import { RefreshCw, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  executeGroupMembershipChange,
  listGoogleWorkspaceUserGroupMemberships,
  previewGroupMembershipChange,
  reconcileGroupMembershipChange
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { DataTable, DataTablePagination, type DataTableColumn } from "../../components/ui/DataTable";
import { Alert, Badge } from "../../components/ui/Feedback";
import type {
  GoogleWorkspaceUser,
  GoogleWorkspaceUserGroupMembership,
  GoogleWorkspaceUserGroupMembershipResult,
  GroupMembershipPreview
} from "../../types";
import { GroupMembershipConfirmation } from "./GroupMembershipConfirmation";
import {
  groupErrorMessage,
  isAmbiguousGroupMembershipError,
  membershipsErrorMessage
} from "./groupMembershipErrors";
import type { OffboardingPanelProps } from "./offboarding/offboardingContract";
import { UnconfirmedChangeNotice } from "./UnconfirmedChangeNotice";
import { isUnansweredChange, useUnresolvedReport } from "./useUnresolvedReport";

interface UserGroupRemovalProps extends Omit<OffboardingPanelProps, "removeOnly"> {
  organizationId: string;
  user: GoogleWorkspaceUser;
  canMutate: boolean;
}

type PageSize = 10 | 25;
type Phase = "idle" | "previewing" | "removing" | "checking";

const OWNER_HELP =
  "WGASuite does not remove group owners. First change this user's role in the group itself (open the group and choose Change role), then refresh this list. The last direct owner is protected: make someone else an owner first.";

/** The confirmation token can never be reconciled again, so checking it once more is pointless. */
const CHECK_CLOSED_CODES = new Set([
  "group_reconciliation_expired",
  "group_reconciliation_not_available",
  "group_confirmation_invalid"
]);

function removalErrorMessage(error: unknown): string {
  const code = error instanceof ApiError ? error.code : null;
  if (code === "group_owner_protected") return OWNER_HELP;
  if (code === "group_membership_unsupported") {
    return "WGASuite cannot change the members of this group, for example because its membership is dynamic. Manage it in the Google Admin console.";
  }
  if (code === "group_confirmation_used") {
    return "An earlier change of this membership was already submitted and may still be unresolved. Wait a few minutes, refresh the list and review the removal again.";
  }
  return groupErrorMessage(error);
}

/** Removes one user from one group at a time through the guarded group membership flow. */
export function UserGroupRemoval({
  organizationId,
  user,
  canMutate,
  onChanged,
  onUnresolvedChange
}: UserGroupRemovalProps) {
  const [result, setResult] = useState<GoogleWorkspaceUserGroupMembershipResult | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [pageSize, setPageSize] = useState<PageSize>(10);
  const [page, setPage] = useState(0);
  /** Page tokens up to and including the page on screen. */
  const pageTokens = useRef<Array<string | null>>([null]);
  const listSequence = useRef(0);
  const listController = useRef<AbortController | null>(null);

  const [pending, setPending] = useState<GroupMembershipPreview | null>(null);
  const [unresolved, setUnresolved] = useState<GroupMembershipPreview | null>(null);
  const [checkClosed, setCheckClosed] = useState(false);
  /** A submitted removal got no usable answer and cannot be reconciled. */
  const [unanswered, setUnanswered] = useState(false);
  const [feedback, setFeedback] = useState<
    { type: "success" | "danger" | "warning" | "info"; message: string } | null
  >(null);
  const [phase, setPhase] = useState<Phase>("idle");
  /** Changes with the user or organization only, so list reads never invalidate a running change. */
  const subject = useRef(0);
  const inFlight = useRef(false);
  const removeTrigger = useRef<HTMLElement | null>(null);

  useUnresolvedReport(
    phase === "removing" || phase === "checking" || unresolved !== null || unanswered,
    onUnresolvedChange
  );

  const loadPage = useCallback(
    async (tokens: Array<string | null>) => {
      listController.current?.abort();
      const controller = new AbortController();
      listController.current = controller;
      const sequence = ++listSequence.current;
      pageTokens.current = tokens;
      setPage(tokens.length - 1);
      setResult(null);
      setListError(null);
      setIsLoading(true);
      try {
        const next = await listGoogleWorkspaceUserGroupMemberships(
          organizationId,
          user.primary_email,
          pageSize,
          tokens[tokens.length - 1],
          controller.signal
        );
        if (listSequence.current !== sequence) return;
        if (next.user_id !== user.id) {
          setListError("This address now belongs to another account. Look up the user again.");
        } else {
          setResult(next);
        }
      } catch (error) {
        if (listSequence.current === sequence) setListError(membershipsErrorMessage(error));
      } finally {
        if (listSequence.current === sequence) setIsLoading(false);
      }
    },
    [organizationId, pageSize, user.id, user.primary_email]
  );

  useEffect(() => {
    setPending(null);
    setUnresolved(null);
    setCheckClosed(false);
    setUnanswered(false);
    setFeedback(null);
    setPhase("idle");
    inFlight.current = false;
    return () => {
      subject.current += 1;
    };
  }, [organizationId, user.id]);

  /** A change can finish after the address or page size changed; it must reload with the new values. */
  const latestLoadPage = useRef(loadPage);

  useEffect(() => {
    latestLoadPage.current = loadPage;
    void loadPage([null]);
    return () => {
      listSequence.current += 1;
      listController.current?.abort();
    };
  }, [loadPage]);

  function begin(next: Phase): boolean {
    if (inFlight.current) return false;
    inFlight.current = true;
    setPhase(next);
    return true;
  }

  function finish(current: number) {
    if (subject.current !== current) return;
    inFlight.current = false;
    setPhase("idle");
  }

  function completeRemoval(message: string) {
    setPending(null);
    setUnresolved(null);
    setFeedback({ type: "success", message });
    void latestLoadPage.current(pageTokens.current);
    onChanged?.();
  }

  async function review(membership: GoogleWorkspaceUserGroupMembership, trigger: HTMLElement) {
    if (!canMutate || unresolved || !begin("previewing")) return;
    removeTrigger.current = trigger;
    const current = subject.current;
    setFeedback(null);
    try {
      const preview = await previewGroupMembershipChange(
        organizationId,
        "remove",
        membership.group_primary_email,
        user.primary_email
      );
      if (subject.current === current) setPending(preview);
    } catch (error) {
      if (subject.current !== current) return;
      setFeedback({
        type: "danger",
        message: `${membership.group_primary_email}: ${removalErrorMessage(error)}`
      });
    } finally {
      finish(current);
    }
  }

  async function reconcile(preview: GroupMembershipPreview, current: number) {
    setFeedback({
      type: "info",
      message: "Google did not confirm the removal. Checking the direct membership without sending the removal again…"
    });
    try {
      const outcome = await reconcileGroupMembershipChange(
        organizationId,
        "remove",
        preview.confirmation_token
      );
      if (subject.current !== current) return;
      if (outcome.status === "verified") {
        completeRemoval(outcome.message);
      } else {
        setFeedback({ type: "warning", message: outcome.message });
      }
    } catch (error) {
      if (subject.current !== current) return;
      setCheckClosed(error instanceof ApiError && CHECK_CLOSED_CODES.has(error.code ?? ""));
      setFeedback({
        type: "warning",
        message: `The outcome is still unknown. ${groupErrorMessage(error)}`
      });
    }
  }

  async function confirmRemoval() {
    if (!pending || !begin("removing")) return;
    const preview = pending;
    const current = subject.current;
    setFeedback(null);
    try {
      const outcome = await executeGroupMembershipChange(
        organizationId,
        "remove",
        preview.confirmation_token
      );
      if (subject.current === current) completeRemoval(outcome.message);
    } catch (error) {
      if (subject.current !== current) return;
      setPending(null);
      if (isAmbiguousGroupMembershipError(error)) {
        setUnresolved(preview);
        setCheckClosed(false);
        setPhase("checking");
        await reconcile(preview, current);
        return;
      }
      const noAnswer = isUnansweredChange(error);
      if (noAnswer) setUnanswered(true);
      setFeedback({
        type: "danger",
        message: `${preview.group_primary_email}: ${
          noAnswer
            ? "WGASuite got no answer, so the removal may or may not have been applied. The list is being read again; check it before you review another removal."
            : removalErrorMessage(error)
        }`
      });
      void latestLoadPage.current(pageTokens.current);
    } finally {
      finish(current);
    }
  }

  async function checkAgain() {
    if (!unresolved || !begin("checking")) return;
    const current = subject.current;
    await reconcile(unresolved, current);
    finish(current);
  }

  /** Same way out as leaving the group in group management: nothing is claimed about the outcome. */
  function stopChecking() {
    setUnresolved(null);
    setCheckClosed(false);
    setFeedback({
      type: "warning",
      message: "The removal was never confirmed. The list below is a new read; Google can need a few minutes to show a change."
    });
    void loadPage([null]);
  }

  const memberships = result?.memberships ?? [];
  const writeLocked = phase !== "idle" || unresolved !== null;
  const unresolvedGroup = unresolved?.group_primary_email.toLowerCase();

  const columns: DataTableColumn<GoogleWorkspaceUserGroupMembership>[] = [
    {
      id: "group",
      header: "Group",
      cell: (membership) => (
        <span className="group-primary-cell">
          <strong>{membership.group_name}</strong>
          <span>{membership.group_primary_email}</span>
        </span>
      )
    },
    {
      id: "role",
      header: "Role",
      cell: ({ role }) => (
        <Badge variant={role === "OWNER" ? "warning" : role === "MANAGER" ? "info" : "neutral"}>{role}</Badge>
      )
    },
    {
      id: "status",
      header: "Status",
      cell: ({ status }) => (
        <Badge variant={status === "ACTIVE" ? "success" : "neutral"}>{status ?? "Unknown"}</Badge>
      )
    },
    {
      id: "actions",
      header: <span className="sr-only">Membership actions</span>,
      cell: (membership) => {
        if (membership.group_primary_email.toLowerCase() === unresolvedGroup) {
          return <Badge variant="warning">Removal not confirmed</Badge>;
        }
        if (membership.role === "OWNER") return <span>Change the role first</span>;
        return (
          <Button
            variant="danger"
            size="sm"
            aria-label={`Remove from ${membership.group_primary_email}`}
            title={canMutate ? "Review removal" : "Administrator access required"}
            disabled={!canMutate || writeLocked}
            onClick={(event) => void review(membership, event.currentTarget)}
          >
            <Trash2 aria-hidden="true" /> Remove
          </Button>
        );
      }
    }
  ];

  return (
    <section className="user-memberships" aria-labelledby="user-group-removal-heading">
      <div className="user-memberships-heading">
        <div>
          <h4 id="user-group-removal-heading">Remove from groups</h4>
          <p>
            Direct memberships in this Workspace customer, removed one group at a time. Some groups
            cannot be changed here; WGASuite checks that when you review a removal.
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          loading={isLoading}
          loadingLabel="Refreshing memberships"
          disabled={phase !== "idle"}
          onClick={() => void loadPage([null])}
        >
          <RefreshCw aria-hidden="true" /> Refresh
        </Button>
      </div>

      {!canMutate ? (
        <Alert variant="info">Only customer administrators can remove group memberships.</Alert>
      ) : null}
      {feedback ? (
        <Alert variant={feedback.type} aria-live="polite">{feedback.message}</Alert>
      ) : null}
      {unanswered && onUnresolvedChange ? (
        <UnconfirmedChangeNotice onGiveUp={() => setUnanswered(false)} />
      ) : null}
      {unresolved ? (
        <div className="group-reconciliation">
          <div>
            <strong>Outcome still unknown: {unresolved.group_primary_email}</strong>
            <span>
              {checkClosed
                ? "This removal can no longer be checked. Read the memberships again to see the current state."
                : "The removal is not sent again. Other removals wait until this one is checked."}
            </span>
          </div>
          {checkClosed ? (
            <Button variant="secondary" size="sm" onClick={stopChecking}>
              Stop checking and refresh
            </Button>
          ) : (
            <Button
              variant="secondary"
              size="sm"
              loading={phase === "checking"}
              loadingLabel="Checking current state"
              onClick={() => void checkAgain()}
            >
              Check current state
            </Button>
          )}
        </div>
      ) : null}

      <DataTable
        ariaLabel={`Direct group memberships for ${user.primary_email}`}
        columns={columns}
        rows={memberships}
        rowKey={(membership) => membership.group_id}
        loading={isLoading}
        error={listError}
        errorTitle="Memberships could not be loaded"
        onRetry={() => void loadPage([null])}
        emptyTitle="No direct memberships on this page"
        emptyDescription={
          result?.next_page_token
            ? "Continue to the next page; more groups still have to be checked."
            : page > 0
              ? "This is the last page. Earlier pages can still list memberships."
              : "Google reports no direct internal group membership for this user."
        }
        minWidth="42rem"
        className="user-membership-data-table"
      />

      {memberships.some((membership) => membership.role === "OWNER") ? (
        <p className="user-membership-note">{OWNER_HELP}</p>
      ) : null}
      {result && (result.omitted_external_count > 0 || result.omitted_indirect_count > 0) ? (
        <p className="user-membership-note">
          Not removable here, omitted on this page: {result.omitted_external_count} outside this
          customer and {result.omitted_indirect_count} indirect or unavailable.
        </p>
      ) : null}
      {result && !result.verification_complete ? (
        <Alert variant="warning">Not every group on this page could be verified. Refresh to try again.</Alert>
      ) : null}

      <DataTablePagination
        ariaLabel="Group removal pages"
        page={page}
        onPrevious={() => void loadPage(pageTokens.current.slice(0, -1))}
        onNext={() => {
          if (result?.next_page_token) void loadPage([...pageTokens.current, result.next_page_token]);
        }}
        previousDisabled={page === 0}
        nextDisabled={!result?.next_page_token}
        pageSize={pageSize}
        pageSizeOptions={[{ value: 10 }, { value: 25 }]}
        onPageSizeChange={(value) => setPageSize(value as PageSize)}
        disabled={isLoading || phase !== "idle"}
      />

      <GroupMembershipConfirmation
        preview={pending}
        busy={phase === "removing"}
        restoreFocusRef={removeTrigger}
        onCancel={() => setPending(null)}
        onConfirm={() => void confirmRemoval()}
      />
    </section>
  );
}
