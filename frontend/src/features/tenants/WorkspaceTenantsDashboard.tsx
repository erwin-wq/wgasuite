import {
  CheckCircle2,
  CircleAlert,
  Clipboard,
  ExternalLink,
  KeyRound,
  RefreshCw,
  ShieldCheck,
  X
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  getWorkspaceOnboardingManifest,
  listWorkspaceTenants,
  verifyWorkspaceTenantCapability
} from "../../api/client";
import { Button, IconButton } from "../../components/ui/Button";
import { DataTable, type DataTableColumn } from "../../components/ui/DataTable";
import { Alert, Badge } from "../../components/ui/Feedback";
import { SearchField, Select } from "../../components/ui/FormControls";
import type {
  WorkspaceTenant,
  WorkspaceOnboardingManifest,
  WorkspaceTenantConnectionHealth,
  WorkspaceTenantLifecycleState
  ,User
} from "../../types";
import { WorkspaceConnectionReplacement } from "./WorkspaceConnectionReplacement";
import { WorkspaceTenantLifecycleActions } from "./WorkspaceTenantLifecycleActions";
import { WorkspaceTenantRemoval } from "./WorkspaceTenantRemoval";

interface WorkspaceTenantsDashboardProps {
  currentUser?: User;
  onStartOnboarding: () => void;
  onOpenConnection: (tenant: WorkspaceTenant) => void;
  onTestConnection: (tenant: WorkspaceTenant) => Promise<void>;
  onTenantAvailabilityChanged: () => Promise<void>;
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
  currentUser,
  onStartOnboarding,
  onOpenConnection,
  onTestConnection,
  onTenantAvailabilityChanged
}: WorkspaceTenantsDashboardProps) {
  const [tenants, setTenants] = useState<WorkspaceTenant[]>([]);
  const [manifest, setManifest] = useState<WorkspaceOnboardingManifest | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [lifecycle, setLifecycle] = useState("all");
  const [health, setHealth] = useState("all");
  const [loading, setLoading] = useState(true);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [runningCapability, setRunningCapability] = useState<string | null>(null);
  const [copied, setCopied] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [replacementOpen, setReplacementOpen] = useState(false);
  const diagnosticController = useRef<AbortController | null>(null);

  const loadTenants = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setLoadError(null);
    try {
      const [result, capabilityManifest] = await Promise.all([
        listWorkspaceTenants(signal),
        getWorkspaceOnboardingManifest(signal)
      ]);
      setTenants(result);
      setManifest(capabilityManifest);
      setSelectedId((current) =>
        current && result.some((tenant) => tenant.id === current) ? current : null
      );
    } catch (loadError) {
      if ((loadError as Error).name !== "AbortError") {
        setLoadError((loadError as Error).message || "Workspace tenants could not be loaded.");
      }
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadTenants(controller.signal);
    return () => {
      controller.abort();
      diagnosticController.current?.abort();
    };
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
  const selectedCapabilities = useMemo(() => {
    if (!selectedTenant || !manifest) return [];
    const evidence = new Map(
      selectedTenant.capabilities.map((item) => [item.capability_key, item])
    );
    return manifest.capabilities.map((capability) => ({
      capability,
      evidence: evidence.get(capability.id) ?? null
    }));
  }, [manifest, selectedTenant]);
  const capabilitySummary = useMemo(() => ({
    verified: selectedCapabilities.filter(({ evidence }) => evidence?.status === "verified").length,
    attention: selectedCapabilities.filter(({ evidence }) => evidence?.status === "failed").length,
    untested: selectedCapabilities.filter(({ capability, evidence }) => capability.verification_supported && !evidence).length,
    stale: selectedCapabilities.filter(({ evidence }) => evidence?.status === "stale").length
  }), [selectedCapabilities]);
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
    setActionError(null);
    try {
      await onTestConnection(tenant);
      setNotice(`Connection verification completed for ${tenant.display_name}.`);
      await loadTenants();
    } catch (testError) {
      setActionError((testError as Error).message || "Connection verification failed.");
    } finally {
      setTestingId(null);
    }
  }

  async function handleCapabilityCheck(tenant: WorkspaceTenant, capabilityId: string) {
    diagnosticController.current?.abort();
    const controller = new AbortController();
    diagnosticController.current = controller;
    setRunningCapability(capabilityId);
    setActionError(null);
    setNotice(null);
    try {
      const evidence = await verifyWorkspaceTenantCapability(
        tenant.id,
        capabilityId,
        tenant.connection_config_revision,
        controller.signal
      );
      setNotice(
        evidence.status === "verified"
          ? `${capabilityId} was verified with one bounded read.`
          : `${capabilityId} completed with status ${evidence.status}.`
      );
      await loadTenants();
    } catch (checkError) {
      if ((checkError as Error).name !== "AbortError") {
        setActionError((checkError as Error).message || "The capability check could not be completed.");
      }
    } finally {
      if (diagnosticController.current === controller) {
        diagnosticController.current = null;
        setRunningCapability(null);
      }
    }
  }

  async function copy(value: string, key: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(key);
      window.setTimeout(() => setCopied((current) => current === key ? null : current), 1500);
    } catch {
      setActionError("The value could not be copied. Select it manually instead.");
    }
  }

  async function handleLifecycleChanged() {
    setReplacementOpen(false);
    await loadTenants();
    await onTenantAvailabilityChanged();
  }

  const columns: DataTableColumn<WorkspaceTenant>[] = [
    {
      id: "tenant",
      header: "Tenant",
      cell: (tenant) => (
        <button
          type="button"
          className="tenant-name-button"
          onClick={() => {
            setReplacementOpen(false);
            setSelectedId(tenant.id);
          }}
        >
          <span className="sr-only">View details for</span>{" "}
          <strong>{tenant.display_name}</strong>{" "}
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
        <Button variant="ghost" size="sm" onClick={() => {
          setReplacementOpen(false);
          setSelectedId(tenant.id);
        }}>
          Details
        </Button>
      )
    }
  ];

  return (
    <section className="workspace-tenants-dashboard" aria-label="Workspace tenant lifecycle">
      {notice ? <Alert variant="success">{notice}</Alert> : null}
      {actionError ? <Alert variant="danger">{actionError}</Alert> : null}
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
          error={loadError}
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
                onClick={() => {
                  setReplacementOpen(false);
                  setSelectedId(null);
                }}
              />
            </div>
            {replacementOpen && manifest ? (
              <WorkspaceConnectionReplacement
                tenant={selectedTenant}
                manifest={manifest}
                onClose={() => setReplacementOpen(false)}
                onChanged={handleLifecycleChanged}
              />
            ) : null}
            <dl className="tenant-detail-list">
              <div><dt>Customer</dt><dd>{selectedTenant.customer_name}</dd></div>
              <div><dt>Customer status</dt><dd>{selectedTenant.customer_status}</dd></div>
              <div><dt>Lifecycle</dt><dd>{lifecycleLabels[selectedTenant.lifecycle_state]}</dd></div>
              <div><dt>Connection health</dt><dd>{healthLabels[selectedTenant.connection_health]}</dd></div>
              <div><dt>Identity</dt><dd>{selectedTenant.identity_verification_status === "verified" ? "Verified" : "Legacy unverified"}</dd></div>
              <div><dt>Verified Google customer ID</dt><dd>{selectedTenant.google_customer_id ?? "Restricted or unavailable"}</dd></div>
              <div><dt>OAuth client ID</dt><dd>{selectedTenant.service_account_client_id ?? "Restricted or unavailable"}</dd></div>
              <div><dt>Configured domain</dt><dd>{selectedTenant.configured_domain ?? "Not configured"}</dd></div>
              <div><dt>Verified primary domain</dt><dd>{selectedTenant.verified_primary_domain ?? "Not independently verified"}</dd></div>
              <div><dt>Credential ownership</dt><dd><KeyRound aria-hidden="true" /> {selectedTenant.credential_ownership}</dd></div>
              <div><dt>Delegated administrator</dt><dd>{selectedTenant.delegated_administrator_configured ? "Configured" : "Not configured"}</dd></div>
              <div><dt>Local credential cleanup</dt><dd>{selectedTenant.cleanup_status}</dd></div>
              <div><dt>Open connection candidates</dt><dd>{selectedTenant.open_candidate_count}</dd></div>
            </dl>
            <WorkspaceTenantLifecycleActions
              tenant={selectedTenant}
              onChanged={handleLifecycleChanged}
              onReconnect={() => setReplacementOpen(true)}
            />
            {currentUser?.role === "platform_admin" && selectedTenant.available_actions.includes("permanent_remove") ? (
              <WorkspaceTenantRemoval tenant={selectedTenant} onRemoved={handleLifecycleChanged} />
            ) : null}
            <section className="tenant-capabilities" aria-labelledby="tenant-capabilities-title">
              <h3 id="tenant-capabilities-title"><ShieldCheck aria-hidden="true" /> Capability diagnostics</h3>
              <p>Checks run only when requested. Each supported check makes at most one read-only Google API request and never proves write access.</p>
              <dl className="tenant-capability-summary" aria-label="Capability evidence summary">
                <div><dt>Verified</dt><dd>{capabilitySummary.verified}</dd></div>
                <div><dt>Attention</dt><dd>{capabilitySummary.attention}</dd></div>
                <div><dt>Not tested</dt><dd>{capabilitySummary.untested}</dd></div>
                <div><dt>Stale</dt><dd>{capabilitySummary.stale}</dd></div>
              </dl>
              {selectedCapabilities.length ? (
                <ul>
                  {selectedCapabilities.map(({ capability, evidence }) => {
                    const status = !capability.verification_supported
                      ? "Unsupported"
                      : evidence?.in_progress
                        ? "In progress"
                        : evidence?.status === "verified"
                          ? "Verified"
                          : evidence?.status === "failed"
                            ? "Failed"
                            : evidence?.status === "stale"
                              ? "Stale"
                              : "Not tested";
                    const verified = status === "Verified";
                    return (
                      <li key={capability.id} className="tenant-capability-item">
                        {verified ? <CheckCircle2 aria-hidden="true" /> : <CircleAlert aria-hidden="true" />}
                        <div>
                          <div className="tenant-capability-heading">
                            <span><strong>{capability.module_name}</strong><small>{capability.id} · {status}</small></span>
                            {capability.verification_supported && selectedTenant.available_actions.includes("run_diagnostics") ? (
                              <Button
                                variant="secondary"
                                size="sm"
                                loading={runningCapability === capability.id}
                                loadingLabel={`Checking ${capability.module_name}`}
                                disabled={runningCapability !== null && runningCapability !== capability.id}
                                onClick={() => void handleCapabilityCheck(selectedTenant, capability.id)}
                              >
                                <RefreshCw aria-hidden="true" /> Run check
                              </Button>
                            ) : null}
                          </div>
                          <small>{evidence?.result_message ?? capability.verification_evidence}</small>
                          <details>
                            <summary>Evidence and troubleshooting</summary>
                            <dl>
                              <div><dt>Last checked</dt><dd>{formatTimestamp(evidence?.checked_at ?? null)}</dd></div>
                              <div><dt>API method</dt><dd>{capability.verification_api_method ?? "No safe generic probe"}</dd></div>
                              <div><dt>Required API</dt><dd>{capability.required_apis.join(", ")}</dd></div>
                              <div><dt>Last successful</dt><dd>{formatTimestamp(evidence?.last_successful_at ?? null)}</dd></div>
                              <div><dt>Request limit</dt><dd>{capability.max_google_requests}</dd></div>
                              <div><dt>Proof boundary</dt><dd>{capability.verification_limitations}</dd></div>
                            </dl>
                            {capability.read_scopes.map((scope) => (
                              <div className="tenant-scope" key={scope}>
                                <code>{scope}</code>
                                <Button variant="ghost" size="sm" onClick={() => void copy(scope, capability.id)}>
                                  <Clipboard aria-hidden="true" />{copied === capability.id ? "Copied" : "Copy scope"}
                                </Button>
                              </div>
                            ))}
                            {capability.write_scopes.length ? <p>Write scopes are listed for setup context only and are not requested or verified by this check.</p> : null}
                            {evidence?.remediation_steps?.length ? <ul className="tenant-remediation">{evidence.remediation_steps.map((step) => <li key={step}>{step}</li>)}</ul> : null}
                            <a href={capability.documentation_url} target="_blank" rel="noreferrer">Google API documentation <ExternalLink aria-hidden="true" /></a>
                          </details>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              ) : <p>Capability definitions could not be loaded.</p>}
            </section>
            {manifest ? (
              <section className="tenant-dwd-guidance" aria-labelledby="tenant-dwd-title">
                <h3 id="tenant-dwd-title">Domain-Wide Delegation guidance</h3>
                <p>Compare the active numeric client ID and exact scope with the existing Admin Console entry. An untested or failed check does not prove a scope is missing.</p>
                <div className="tenant-scope">
                  <code>{selectedTenant.service_account_client_id ?? "Numeric OAuth client ID is restricted or unavailable"}</code>
                  <Button variant="ghost" size="sm" disabled={!selectedTenant.service_account_client_id} onClick={() => void copy(selectedTenant.service_account_client_id ?? "", "client-id")}>
                    <Clipboard aria-hidden="true" />{copied === "client-id" ? "Copied" : "Copy client ID"}
                  </Button>
                </div>
                <a href={manifest.domain_wide_delegation_url} target="_blank" rel="noreferrer">Open Domain-Wide Delegation <ExternalLink aria-hidden="true" /></a>
              </section>
            ) : null}
            <div className="tenant-detail-actions">
              {selectedTenant.available_actions.includes("replace_connection") ? (
                <Button variant="secondary" onClick={() => setReplacementOpen(true)}>
                  <KeyRound aria-hidden="true" /> Replace or repair
                </Button>
              ) : null}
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
