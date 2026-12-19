import { AlertCircle, Building2, Info, RefreshCw } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ApiError, listGoogleWorkspaceDeletedUsers } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { DataTable, DataTablePagination, type DataTableColumn } from "../../components/ui/DataTable";
import { Alert } from "../../components/ui/Feedback";
import type { ConnectorConfig, GoogleWorkspaceDeletedUser } from "../../types";
import { formatDeletedUserTimestamp, restoreWindowBadge } from "./deletedUserPresentation";

interface DeletedUserInventoryProps {
  organizationId: string;
  organizationName: string | null;
  connectorConfig: ConnectorConfig | null;
  canSearch: boolean;
  /** Optional per-row action, e.g. the separately approved restore workflow. */
  renderRowAction?: (user: GoogleWorkspaceDeletedUser, actions: DeletedUserRowActions) => ReactNode;
  /** Explains why row actions are unavailable for the current role. */
  actionRestriction?: string | null;
  /** Optional extra panel below the inventory (e.g. the platform-admin resolution tool). */
  footer?: ReactNode;
}

export interface DeletedUserRowActions {
  /** Report a completed action and reload the current page from Google. */
  completed: (message: string) => void;
}

function inventoryErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "The deleted-user inventory could not be loaded. Check your connection and try again.";
  }
  if (error.code === "google_page_token_invalid") {
    return "This page expired. Return to the first page and try again.";
  }
  if (error.code === "missing_scope_or_permission" || error.code === "google_forbidden") {
    return "Google denied this request. Verify the delegated administrator and read-only Directory scope.";
  }
  if (error.code === "google_rate_limited") {
    return "Google rate-limited the request. Wait a moment and try again.";
  }
  if (
    error.code === "google_service_unavailable" ||
    error.code === "google_network_error" ||
    error.code === "google_timeout"
  ) {
    return "Google Directory is temporarily unavailable. Try again shortly.";
  }
  if (error.status === 403) return "Customer administrator access is required to review deleted users.";
  if (error.status === 409) {
    return "The Google Workspace connector is not ready. Complete and test the connection first.";
  }
  return error.message;
}

export function DeletedUserInventory({
  organizationId,
  organizationName,
  connectorConfig,
  canSearch,
  renderRowAction,
  actionRestriction = null,
  footer = null
}: DeletedUserInventoryProps) {
  const [users, setUsers] = useState<GoogleWorkspaceDeletedUser[]>([]);
  const [notice, setNotice] = useState<string | null>(null);
  const [pageSize, setPageSize] = useState<25 | 50 | 100>(50);
  const [pageTokens, setPageTokens] = useState<Array<string | null>>([null]);
  const [pageIndex, setPageIndex] = useState(0);
  const [nextPageToken, setNextPageToken] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const requestSequence = useRef(0);
  const requestController = useRef<AbortController | null>(null);
  const connectorReady = connectorConfig?.status === "connected";

  const loadPage = useCallback(async (
    nextPageSize: 25 | 50 | 100,
    pageToken: string | null,
    nextPageIndex: number
  ) => {
    if (!organizationId || !connectorReady || !canSearch) return;
    requestController.current?.abort();
    const controller = new AbortController();
    requestController.current = controller;
    const sequence = requestSequence.current + 1;
    requestSequence.current = sequence;
    setUsers([]);
    setError(null);
    setIsLoading(true);
    try {
      const result = await listGoogleWorkspaceDeletedUsers(
        organizationId,
        { page_size: nextPageSize, page_token: pageToken },
        controller.signal
      );
      if (requestSequence.current !== sequence) return;
      setUsers(result.users);
      setNotice(result.restore_window_notice);
      setNextPageToken(result.next_page_token);
      setPageIndex(nextPageIndex);
    } catch (loadError) {
      if (controller.signal.aborted || requestSequence.current !== sequence) return;
      setNextPageToken(null);
      setError(inventoryErrorMessage(loadError));
    } finally {
      if (requestSequence.current === sequence) {
        requestController.current = null;
        setIsLoading(false);
      }
    }
  }, [canSearch, connectorReady, organizationId]);

  useEffect(() => {
    requestSequence.current += 1;
    requestController.current?.abort();
    requestController.current = null;
    setUsers([]);
    setNotice(null);
    setPageSize(50);
    setPageTokens([null]);
    setPageIndex(0);
    setNextPageToken(null);
    setError(null);
    setActionNotice(null);
    setIsLoading(false);
    if (organizationId && connectorReady && canSearch) void loadPage(50, null, 0);
    return () => requestController.current?.abort();
  }, [canSearch, connectorReady, loadPage, organizationId]);

  const refreshCurrentPage = useCallback(() => {
    void loadPage(pageSize, pageTokens[pageIndex] ?? null, pageIndex);
  }, [loadPage, pageIndex, pageSize, pageTokens]);

  const rowActions = useMemo<DeletedUserRowActions>(() => ({
    completed: (message: string) => {
      setActionNotice(message);
      refreshCurrentPage();
    }
  }), [refreshCurrentPage]);

  function nextPage() {
    if (!nextPageToken || isLoading) return;
    const tokens = pageTokens.slice(0, pageIndex + 1);
    tokens.push(nextPageToken);
    setPageTokens(tokens);
    void loadPage(pageSize, nextPageToken, pageIndex + 1);
  }

  function previousPage() {
    if (pageIndex === 0 || isLoading) return;
    void loadPage(pageSize, pageTokens[pageIndex - 1] ?? null, pageIndex - 1);
  }

  function changePageSize(value: number) {
    const nextSize = value as 25 | 50 | 100;
    setPageSize(nextSize);
    setPageTokens([null]);
    void loadPage(nextSize, null, 0);
  }

  const columns: DataTableColumn<GoogleWorkspaceDeletedUser>[] = [
    {
      id: "user",
      header: "Deleted user",
      cell: (user) => (
        <span className="directory-user-cell">
          <strong>{user.full_name ?? "Name unavailable"}</strong>
          <span className="directory-long-value">{user.primary_email}</span>
        </span>
      )
    },
    { id: "ou", header: "Last organizational unit", cell: (user) => <span className="directory-long-value">{user.org_unit_path ?? "Not reported"}</span> },
    { id: "deleted", header: "Deleted", cell: (user) => formatDeletedUserTimestamp(user.deletion_time) },
    {
      id: "window",
      header: "Estimated restore window ends",
      cell: (user) => (
        <span className="deleted-user-window">
          <span>{formatDeletedUserTimestamp(user.restore_window_ends_at)}</span>
          {restoreWindowBadge(user)}
        </span>
      )
    },
    ...(renderRowAction
      ? [{
          id: "actions",
          header: <span className="sr-only">Actions</span>,
          cell: (user: GoogleWorkspaceDeletedUser) => renderRowAction(user, rowActions)
        }]
      : [])
  ];

  return (
    <section className="deleted-user-inventory" aria-labelledby="deleted-user-inventory-heading">
      <h2 id="deleted-user-inventory-heading" className="sr-only">Recently deleted users</h2>
      {!organizationId ? (
        <div className="directory-state" role="status"><Building2 aria-hidden="true" />Select an organization to review deleted users.</div>
      ) : !canSearch ? (
        <div className="directory-state warning" role="status"><AlertCircle aria-hidden="true" />Customer administrator access is required.</div>
      ) : !connectorReady ? (
        <div className="directory-state warning" role="status"><AlertCircle aria-hidden="true" />Connect and successfully test Google Workspace for {organizationName ?? "this organization"} before reviewing deleted users.</div>
      ) : (
        <>
          <Alert variant="info" icon={<Info aria-hidden="true" />} title="Read-only inventory">
            {notice ?? "Google lists recently deleted users. The restore window shown is an estimate; Google remains authoritative."}
          </Alert>
          {actionRestriction ? (
            <p className="deleted-user-restriction" role="note">{actionRestriction}</p>
          ) : null}
          {actionNotice ? (
            <Alert variant="success" title="Restore request accepted">{actionNotice}</Alert>
          ) : null}
          <div className="directory-toolbar">
            <span>Page {pageIndex + 1} · Google does not provide a total count</span>
            <Button
              variant="secondary"
              size="sm"
              loading={isLoading}
              loadingLabel="Refreshing deleted users"
              onClick={refreshCurrentPage}
            ><RefreshCw aria-hidden="true" /> Refresh</Button>
          </div>
          <DataTable
            ariaLabel="Recently deleted Workspace users"
            columns={columns}
            rows={users}
            rowKey={(user) => user.id}
            loading={isLoading}
            error={error}
            onRetry={() => { setPageTokens([null]); void loadPage(pageSize, null, 0); }}
            errorActionLabel={pageIndex > 0 ? "Return to first page" : "Try again"}
            emptyTitle="No recently deleted users"
            emptyDescription="Google reported no deleted users on this page."
            minWidth="60rem"
            stickyLastColumn={Boolean(renderRowAction)}
            className="directory-data-table"
          />
          <DataTablePagination
            ariaLabel="Deleted user pages"
            page={pageIndex}
            onPrevious={previousPage}
            onNext={nextPage}
            previousDisabled={pageIndex === 0}
            nextDisabled={!nextPageToken}
            pageSize={pageSize}
            pageSizeOptions={[{ value: 25 }, { value: 50 }, { value: 100 }]}
            onPageSizeChange={(value) => changePageSize(Number(value))}
            disabled={isLoading}
          />
          {footer}
        </>
      )}
    </section>
  );
}
