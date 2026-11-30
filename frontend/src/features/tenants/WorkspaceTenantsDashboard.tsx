import {
  CheckCircle2,
  CircleAlert,
  ExternalLink,
  KeyRound,
  RefreshCw,
  ShieldCheck,
  X
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { listWorkspaceTenants } from "../../api/client";
import { Button, IconButton } from "../../components/ui/Button";
import { DataTable, type DataTableColumn } from "../../components/ui/DataTable";
import { Alert, Badge } from "../../components/ui/Feedback";
import { SearchField, Select } from "../../components/ui/FormControls";
import type {
  WorkspaceTenant,
  WorkspaceTenantConnectionHealth,
  WorkspaceTenantLifecycleState
} from "../../types";

interface WorkspaceTenantsDashboardProps {
  onStartOnboarding: () => void;
  onOpenConnection: (tenant: WorkspaceTenant) => void;
  onTestConnection: (tenant: WorkspaceTenant) => Promise<void>;
}

const lifecycleLabels: Record<WorkspaceTenantLifecycleState, string> = {
  draft: "Draft",
  active: "Active",
  disabled: "Disabled",
  disconnected: "Disconnected"
};

const healthLabels: Record<WorkspaceTenantConnectionHealth, string> = {
  unknown: "Unknown",
  untested: "Untested",
  healthy: "Healthy",
  degraded: "Degraded",
  failed: "Failed",
  stale: "Stale"
};

function healthVariant(health: WorkspaceTenantConnectionHealth) {
  if (health === "healthy") return "success" as const;
  if (health === "failed") return "danger" as const;
  if (health === "degraded" || health === "stale") return "warning" as const;
  return "neutral" as const;
}

function lifecycleVariant(state: WorkspaceTenantLifecycleState) {
  if (state === "active") return "success" as const;
  if (state === "disabled" || state === "disconnected") return "warning" as const;
  return "info" as const;
}

function formatTimestamp(value: string | null) {
  if (!value) return "Not available";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short"
  }).format(new Date(value));
}

export function WorkspaceTenantsDashboard({
  onStartOnboarding,
  onOpenConnection,
  onTestConnection
}: WorkspaceTenantsDashboardProps) {
  const [tenants, setTenants] = useState<WorkspaceTenant[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [lifecycle, setLifecycle] = useState("all");
  const [health, setHealth] = useState("all");
  const [loading, setLoading] = useState(true);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadTenants = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const result = await listWorkspaceTenants(signal);
      setTenants(result);
      setSelectedId((current) =>
        current && result.some((tenant) => tenant.id === current) ? current : null
      );
    } catch (loadError) {
      if ((loadError as Error).name !== "AbortError") {
        setError((loadError as Error).message || "Workspace tenants could not be loaded.");
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadTenants(controller.signal);
    return () => controller.abort();
  }, [loadTenants]);

  const filteredTenants = useMemo(() => {
    const query = search.trim().toLocaleLowerCase();
    return tenants.filter((tenant) => {
      const matchesSearch =
        !query ||
        tenant.display_name.toLocaleLowerCase().includes(query) ||
        tenant.customer_name.toLocaleLowerCase().includes(query) ||
        tenant.organization_name.toLocaleLowerCase().includes(query) ||
        tenant.configured_domain?.toLocaleLowerCase().includes(query);
      const matchesLifecycle = lifecycle === "all" || tenant.lifecycle_state === lifecycle;
      const matchesHealth = health === "all" || tenant.connection_health === health;
      return matchesSearch && matchesLifecycle && matchesHealth;
    });
  }, [health, lifecycle, search, tenants]);

  const selectedTenant = tenants.find((tenant) => tenant.id === selectedId) ?? null;
  const summary = useMemo(
    () => ({
      total: tenants.length,
      healthy: tenants.filter(
        (tenant) =>
          tenant.lifecycle_state === "active" &&
          tenant.connection_health === "healthy" &&
          tenant.identity_verification_status === "verified"
      ).length,
      attention: tenants.filter(
        (tenant) =>
          tenant.connection_health === "degraded" || tenant.connection_health === "failed"
      ).length,
      unverified: tenants.filter(
        (tenant) => tenant.identity_verification_status !== "verified"
      ).length
    }),
    [tenants]
  );

  async function handleTest(tenant: WorkspaceTenant) {
    setTestingId(tenant.id);
    setNotice(null);
    try {
      await onTestConnection(tenant);
      setNotice(`Connection verification completed for ${tenant.display_name}.`);
      await loadTenants();
    } catch (testError) {
      setError((testError as Error).message || "Connection verification failed.");
    } finally {
      setTestingId(null);
    }
  }

  const columns: DataTableColumn<WorkspaceTenant>[] = [
    {
      id: "tenant",
      header: "Tenant",
      cell: (tenant) => (
        <button
          type="button"
          className="tenant-name-button"
          onClick={() => setSelectedId(tenant.id)}
        >
          <span className="sr-only">View details for</span>
          <strong>{tenant.display_name}</strong>
          <span>{tenant.organization_name}</span>
        </button>
      )
    },
    { id: "customer", header: "Customer", cell: (tenant) => tenant.customer_name },
    {
      id: "lifecycle",
      header: "Lifecycle",
      cell: (tenant) => (
        <Badge variant={lifecycleVariant(tenant.lifecycle_state)}>
          {lifecycleLabels[tenant.lifecycle_state]}
        </Badge>
      )
    },
    {
      id: "health",
      header: "Connection health",
      cell: (tenant) => (
        <Badge variant={healthVariant(tenant.connection_health)}>
          {healthLabels[tenant.connection_health]}
        </Badge>
      )
    },
    {
      id: "identity",
      header: "Identity",
      cell: (tenant) => (
        <Badge variant={tenant.identity_verification_status === "verified" ? "success" : "warning"}>
          {tenant.identity_verification_status === "verified" ? "Verified" : "Unverified"}
        </Badge>
      )
    },
    {
      id: "verified",
      header: "Last verified",
      cell: (tenant) => formatTimestamp(tenant.last_successful_verification_at)
    },
    {
      id: "actions",
      header: "Actions",
      className: "tenant-table-actions",
      cell: (tenant) => (
        <Button variant="ghost" size="sm" onClick={() => setSelectedId(tenant.id)}>
          Details
        </Button>
      )
    }
  ];

  return (
    <section className="workspace-tenants-dashboard" aria-label="Workspace tenant lifecycle">
      {notice ? <Alert variant="success">{notice}</Alert> : null}
      <div className="tenant-dashboard-actions"><Button onClick={onStartOnboarding}><KeyRound aria-hidden="true" />Connect tenant</Button></div>
      <dl className="tenant-summary" aria-label="Workspace tenant summary">
        <div><dt>Total tenants</dt><dd>{summary.total}</dd></div>
        <div><dt>Healthy</dt><dd>{summary.healthy}</dd></div>
        <div><dt>Needs attention</dt><dd>{summary.attention}</dd></div>
        <div><dt>Unverified identity</dt><dd>{summary.unverified}</dd></div>
      </dl>

      <div className="tenant-toolbar" aria-label="Tenant filters">
        <SearchField
          label="Search Workspace tenants"
          hideLabel
          placeholder="Search tenants"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          onClear={() => setSearch("")}
        />
        <Select
          label="Lifecycle"
          hideLabel
          aria-label="Filter by lifecycle"
          value={lifecycle}
          onChange={(event) => setLifecycle(event.target.value)}
          options={[
            { value: "all", label: "All lifecycle states" },
            ...Object.entries(lifecycleLabels).map(([value, label]) => ({ value, label }))
          ]}
        />
        <Select
          label="Connection health"
          hideLabel
          aria-label="Filter by connection health"
          value={health}
          onChange={(event) => setHealth(event.target.value)}
          options={[
            { value: "all", label: "All health states" },
            ...Object.entries(healthLabels).map(([value, label]) => ({ value, label }))
          ]}
        />
        <Button variant="secondary" size="sm" onClick={() => void loadTenants()}>
          <RefreshCw aria-hidden="true" /> Refresh
        </Button>
      </div>

      <div className={`tenant-inventory-layout ${selectedTenant ? "detail-open" : ""}`}>
        <DataTable
          ariaLabel="Workspace tenants"
          columns={columns}
          rows={filteredTenants}
          rowKey={(tenant) => tenant.id}
          loading={loading}
          error={error}
          errorTitle="Workspace tenants unavailable"
          onRetry={() => void loadTenants()}
          emptyTitle={tenants.length ? "No matching tenants" : "No Workspace tenants"}
          emptyDescription={
            tenants.length
              ? "Clear or change the filters to review another tenant."
              : "Use the existing Connections workflow to configure a Workspace tenant."
          }
          minWidth="64rem"
          stickyLastColumn
        />

        {selectedTenant ? (
          <aside className="tenant-detail-panel" aria-label={`${selectedTenant.display_name} details`}>
            <div className="tenant-detail-heading">
              <div>
                <span>Workspace tenant</span>
                <h2>{selectedTenant.display_name}</h2>
                <p>{selectedTenant.organization_name}</p>
              </div>
              <IconButton
                label="Close tenant details"
                icon={<X aria-hidden="true" />}
                onClick={() => setSelectedId(null)}
              />
            </div>
            <dl className="tenant-detail-list">
              <div><dt>Customer</dt><dd>{selectedTenant.customer_name}</dd></div>
              <div><dt>Customer status</dt><dd>{selectedTenant.customer_status}</dd></div>
              <div><dt>Lifecycle</dt><dd>{lifecycleLabels[selectedTenant.lifecycle_state]}</dd></div>
              <div><dt>Connection health</dt><dd>{healthLabels[selectedTenant.connection_health]}</dd></div>
              <div><dt>Identity</dt><dd>{selectedTenant.identity_verification_status === "verified" ? "Verified" : "Legacy unverified"}</dd></div>
              <div><dt>Verified Google customer ID</dt><dd>{selectedTenant.google_customer_id ?? "Restricted or unavailable"}</dd></div>
              <div><dt>Configured domain</dt><dd>{selectedTenant.configured_domain ?? "Not configured"}</dd></div>
              <div><dt>Verified primary domain</dt><dd>{selectedTenant.verified_primary_domain ?? "Not independently verified"}</dd></div>
              <div><dt>Credential ownership</dt><dd><KeyRound aria-hidden="true" /> {selectedTenant.credential_ownership}</dd></div>
              <div><dt>Delegated administrator</dt><dd>{selectedTenant.delegated_administrator_configured ? "Configured" : "Not configured"}</dd></div>
            </dl>
            <section className="tenant-capabilities" aria-labelledby="tenant-capabilities-title">
              <h3 id="tenant-capabilities-title"><ShieldCheck aria-hidden="true" /> Capability evidence</h3>
              {selectedTenant.capabilities.length ? (
                <ul>
                  {selectedTenant.capabilities.map((capability) => (
                    <li key={capability.capability_key}>
                      {capability.status === "verified" ? <CheckCircle2 aria-hidden="true" /> : <CircleAlert aria-hidden="true" />}
                      <span><strong>{capability.capability_key}</strong><small>{capability.status} · {formatTimestamp(capability.checked_at)}</small></span>
                    </li>
                  ))}
                </ul>
              ) : <p>No revision-bound capability evidence has been recorded.</p>}
            </section>
            <div className="tenant-detail-actions">
              <Button variant="secondary" onClick={() => onOpenConnection(selectedTenant)}>
                <ExternalLink aria-hidden="true" /> View connection
              </Button>
              {selectedTenant.available_actions.includes("test_connection") ? (
                <Button
                  loading={testingId === selectedTenant.id}
                  loadingLabel="Testing connection"
                  onClick={() => void handleTest(selectedTenant)}
                >
                  <RefreshCw aria-hidden="true" /> Test connection
                </Button>
              ) : null}
            </div>
          </aside>
        ) : null}
      </div>
    </section>
  );
}
