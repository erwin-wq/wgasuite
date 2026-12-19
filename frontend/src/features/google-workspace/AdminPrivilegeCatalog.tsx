import { CircleHelp, KeyRound, RefreshCw } from "lucide-react";
import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from "react";

import { ApiError, listGoogleWorkspaceAdminPrivileges } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { DataTable, type DataTableColumn } from "../../components/ui/DataTable";
import { Badge, EmptyState, ErrorState, Skeleton } from "../../components/ui/Feedback";
import { SearchField } from "../../components/ui/FormControls";
import type { GoogleWorkspacePrivilege, GoogleWorkspacePrivilegeCatalog } from "../../types";
import { DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE } from "./scopes";

interface AdminPrivilegeCatalogProps {
  organizationId: string;
  onLoaded?: (catalog: GoogleWorkspacePrivilegeCatalog | null) => void;
}

function catalogErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return "The privilege catalogue could not be loaded.";
  if (["missing_scope_or_permission", "delegation_rejected", "google_forbidden"].includes(error.code ?? "")) {
    return `Google denied role-management access. Authorize ${DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE} for this connector and verify the delegated administrator can read privileges.`;
  }
  if (error.status === 403) return "You do not have permission to view this tenant's privilege catalogue.";
  return error.message;
}

function privilegeKey(privilege: GoogleWorkspacePrivilege): string {
  return `${privilege.service_id}:${privilege.parent_privilege_name ?? ""}:${privilege.privilege_name}`;
}

export function AdminPrivilegeCatalog({ organizationId, onLoaded }: AdminPrivilegeCatalogProps) {
  const [catalog, setCatalog] = useState<GoogleWorkspacePrivilegeCatalog | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search.trim().toLocaleLowerCase());
  const controller = useRef<AbortController | null>(null);
  const sequence = useRef(0);
  const onLoadedRef = useRef(onLoaded);
  useEffect(() => {
    onLoadedRef.current = onLoaded;
  }, [onLoaded]);

  const load = useCallback(async () => {
    const request = ++sequence.current;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    setLoading(true);
    setError(null);
    try {
      const result = await listGoogleWorkspaceAdminPrivileges(organizationId, nextController.signal);
      if (request !== sequence.current || nextController.signal.aborted) return;
      setCatalog(result);
      onLoadedRef.current?.(result);
    } catch (caught) {
      if (request !== sequence.current || nextController.signal.aborted) return;
      setCatalog(null);
      onLoadedRef.current?.(null);
      setError(catalogErrorMessage(caught));
    } finally {
      if (request === sequence.current) setLoading(false);
    }
  }, [organizationId]);

  useEffect(() => {
    sequence.current += 1;
    controller.current?.abort();
    controller.current = null;
    setCatalog(null);
    setError(null);
    setLoading(false);
    setSearch("");
    onLoadedRef.current?.(null);
    return () => controller.current?.abort();
  }, [organizationId]);

  const rows = useMemo(() => {
    const values = catalog?.privileges ?? [];
    if (!deferredSearch) return values;
    return values.filter((privilege) =>
      [privilege.privilege_name, privilege.service_name ?? "", privilege.service_id, privilege.parent_privilege_name ?? ""]
        .some((value) => value.toLocaleLowerCase().includes(deferredSearch))
    );
  }, [catalog, deferredSearch]);

  const columns = useMemo<readonly DataTableColumn<GoogleWorkspacePrivilege>[]>(() => [
    {
      id: "service",
      header: "Service",
      cell: (privilege) => privilege.service_name ?? <code>{privilege.service_id}</code>
    },
    {
      id: "privilege",
      header: "Privilege",
      cell: (privilege) => (
        <span className="admin-privilege-name" style={{ paddingInlineStart: `${Math.min(privilege.depth, 8) * 1}rem` }}>
          <code>{privilege.privilege_name}</code>
          {privilege.parent_privilege_name ? <small>Part of {privilege.parent_privilege_name}</small> : null}
        </span>
      )
    },
    {
      id: "ou",
      header: "OU-scopable",
      cell: (privilege) => privilege.is_ou_scopable
        ? <Badge variant="info">OU-scopable</Badge>
        : <Badge variant="neutral">Customer-wide only</Badge>
    }
  ], []);

  return (
    <section className="admin-role-detail admin-privilege-catalog" aria-labelledby="admin-privilege-catalog-heading">
      <div className="admin-role-detail-heading">
        <div>
          <span className="eyebrow">Authoritative read-only catalogue</span>
          <h3 id="admin-privilege-catalog-heading">Privilege catalogue</h3>
          <p>Privileges Google offers for administrator roles in this tenant. Loaded on demand.</p>
        </div>
        <Button variant="secondary" size="sm" disabled={loading} onClick={() => void load()}>
          <RefreshCw className={loading ? "spin" : ""} aria-hidden="true" />
          {catalog || error ? "Refresh catalogue" : "Load catalogue"}
        </Button>
      </div>
      {loading ? <div aria-busy="true"><span className="sr-only">Loading privilege catalogue.</span><Skeleton lines={4} /></div> : null}
      {error ? <ErrorState title="Privilege catalogue unavailable" actionLabel="Try again" onAction={() => void load()}>{error}</ErrorState> : null}
      {!loading && !error && !catalog ? (
        <p className="admin-privilege-catalog__idle"><KeyRound aria-hidden="true" /> Load the catalogue to see readable service names and which privileges can be limited to an organizational unit.</p>
      ) : null}
      {catalog ? (
        <>
          <p className="admin-privilege-catalog__summary" role="status">
            <strong>{catalog.privilege_count}</strong> privileges across <strong>{catalog.service_count}</strong> services
          </p>
          <SearchField className="admin-roles-search" label="Search privileges" value={search} onChange={(event) => setSearch(event.target.value)} onClear={() => setSearch("")} placeholder="Privilege or service name" />
          {rows.length ? (
            <DataTable<GoogleWorkspacePrivilege>
              ariaLabel="Privilege catalogue"
              columns={columns}
              rows={rows}
              rowKey={privilegeKey}
              emptyTitle="No privileges returned"
              emptyDescription="Google returned no privileges for this customer."
              minWidth="36rem"
            />
          ) : (
            <EmptyState title={search ? "No matching privileges" : "No privileges returned"} icon={<CircleHelp aria-hidden="true" />}>
              {search ? "Try another search." : "Google returned no privileges for this customer."}
            </EmptyState>
          )}
        </>
      ) : null}
    </section>
  );
}
