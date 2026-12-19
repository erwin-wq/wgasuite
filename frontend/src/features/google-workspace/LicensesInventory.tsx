import { AlertCircle, BadgeCheck, Building2, CircleSlash, KeyRound, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { getGoogleWorkspaceLicenseSummary } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Card } from "../../components/ui/Card";
import { DataTable, type DataTableColumn } from "../../components/ui/DataTable";
import { Alert, Badge, EmptyState } from "../../components/ui/Feedback";
import type {
  ConnectorConfig,
  GoogleWorkspaceLicenseProduct,
  GoogleWorkspaceLicenseSummary
} from "../../types";
import { availabilityLabel, licensingErrorMessage } from "./licensingPresentation";
import { LICENSING_SCOPE } from "./scopes";

interface LicensesInventoryProps {
  organizationId: string;
  organizationName: string | null;
  connectorConfig: ConnectorConfig | null;
  canRead: boolean;
}

interface LicenseRow {
  key: string;
  product: GoogleWorkspaceLicenseProduct;
  skuId: string | null;
  skuName: string | null;
  catalogued: boolean;
  assigned: number | null;
}

function toRows(summary: GoogleWorkspaceLicenseSummary): LicenseRow[] {
  const rows: LicenseRow[] = [];
  for (const product of summary.products) {
    const assignedSkus = product.skus.filter((sku) => sku.assigned_count > 0);
    if (assignedSkus.length === 0) {
      rows.push({
        key: product.product_id,
        product,
        skuId: null,
        skuName: null,
        catalogued: true,
        assigned: product.assigned_count
      });
      continue;
    }
    for (const sku of assignedSkus) {
      rows.push({
        key: `${product.product_id}:${sku.sku_id}`,
        product,
        skuId: sku.sku_id,
        skuName: sku.sku_name,
        catalogued: sku.catalogued,
        assigned: sku.assigned_count
      });
    }
  }
  return rows;
}

function statusBadge(product: GoogleWorkspaceLicenseProduct) {
  const label = availabilityLabel(product);
  if (product.availability === "available") {
    return <Badge variant="success" icon={<BadgeCheck aria-hidden="true" />}>{label}</Badge>;
  }
  if (product.availability === "not_available") {
    return <Badge variant="neutral" icon={<CircleSlash aria-hidden="true" />}>{label}</Badge>;
  }
  return <Badge variant="warning" icon={<AlertCircle aria-hidden="true" />}>{label}</Badge>;
}

function assignedLabel(row: LicenseRow): string {
  if (row.assigned === null) return "Not counted";
  if (row.product.availability === "incomplete") return `At least ${row.assigned}`;
  return String(row.assigned);
}

const columns: readonly DataTableColumn<LicenseRow>[] = [
  {
    id: "product",
    header: "Product",
    cell: (row) => (
      <span className="license-product">
        <strong>{row.product.product_name}</strong>
        <code>{row.product.product_id}</code>
      </span>
    )
  },
  {
    id: "sku",
    header: "SKU",
    cell: (row) =>
      row.skuId === null ? (
        <span className="domain-muted">
          {row.product.availability === "available" ? "No assignments" : "Not applicable"}
        </span>
      ) : (
        <span className="license-product">
          <span>{row.skuName}</span>
          <code>{row.skuId}</code>
          {row.catalogued ? null : <small>Not in WGASuite's catalogue</small>}
        </span>
      )
  },
  { id: "assigned", header: "Assigned", cell: (row) => assignedLabel(row) },
  { id: "status", header: "Status", cell: (row) => statusBadge(row.product) }
];

export function LicensesInventory({
  organizationId,
  organizationName,
  connectorConfig,
  canRead
}: LicensesInventoryProps) {
  const [summary, setSummary] = useState<GoogleWorkspaceLicenseSummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const requestSequence = useRef(0);
  const requestController = useRef<AbortController | null>(null);
  const connectorReady = connectorConfig?.status === "connected";

  const loadSummary = useCallback(async () => {
    if (!organizationId || !connectorReady || !canRead) return;
    requestController.current?.abort();
    const controller = new AbortController();
    requestController.current = controller;
    const sequence = requestSequence.current + 1;
    requestSequence.current = sequence;
    setIsLoading(true);
    setError(null);
    try {
      const result = await getGoogleWorkspaceLicenseSummary(organizationId, controller.signal);
      if (requestSequence.current !== sequence) return;
      setSummary(result);
    } catch (loadError) {
      if (controller.signal.aborted || requestSequence.current !== sequence) return;
      setSummary(null);
      setError(licensingErrorMessage(loadError));
    } finally {
      if (requestSequence.current === sequence) {
        requestController.current = null;
        setIsLoading(false);
      }
    }
  }, [canRead, connectorReady, organizationId]);

  useEffect(() => {
    requestSequence.current += 1;
    requestController.current?.abort();
    requestController.current = null;
    setSummary(null);
    setError(null);
    setIsLoading(false);
    return () => requestController.current?.abort();
  }, [canRead, connectorReady, organizationId]);

  const rows = useMemo(() => (summary ? toRows(summary) : []), [summary]);
  const notAvailable = summary
    ? summary.products.filter((product) => product.availability === "not_available")
    : [];
  const allForbidden =
    summary !== null &&
    summary.products.length > 0 &&
    summary.products.every(
      (product) =>
        product.availability === "not_available" && product.unavailable_reason === "forbidden"
    );

  if (!organizationId) {
    return <EmptyState title="Select an organization" icon={<Building2 aria-hidden="true" />}>Choose an organization from the workspace selector to view its licenses.</EmptyState>;
  }
  if (!canRead) {
    return <EmptyState title="Access unavailable" icon={<AlertCircle aria-hidden="true" />}>Connector-operation access is required to view this inventory.</EmptyState>;
  }
  if (!connectorReady) {
    return <EmptyState title="Connect Google Workspace" icon={<KeyRound aria-hidden="true" />}>Connect and successfully test Google Workspace for {organizationName ?? "this organization"} before loading licenses.</EmptyState>;
  }

  return (
    <section className="domains-inventory licenses-inventory" aria-labelledby="licenses-inventory-heading">
      <div className="workspace-section-heading domains-heading">
        <div>
          <h2 id="licenses-inventory-heading">License inventory</h2>
          <p>Read-only license assignment counts per product and SKU from Google License Manager.</p>
        </div>
        <Button variant="secondary" disabled={isLoading} onClick={() => void loadSummary()}>
          <RefreshCw className={isLoading ? "spin" : ""} aria-hidden="true" />
          {summary || error ? "Refresh" : "Load license summary"}
        </Button>
      </div>

      <Alert variant="info" title="Read-only view">
        WGASuite does not assign, change or remove licenses here. Google offers no read-only
        licensing scope, so the connector needs <code>{LICENSING_SCOPE}</code>; WGASuite only issues
        read requests with it.
      </Alert>

      {summary ? (
        <div className="domain-summary" aria-label="License inventory summary">
          <Card padding="sm"><KeyRound aria-hidden="true" /><span><strong>{summary.total_assigned_count}</strong> Assigned licenses{summary.incomplete ? " (at least)" : ""}</span></Card>
          <Card padding="sm"><BadgeCheck aria-hidden="true" /><span><strong>{summary.available_product_count}</strong> Products available</span></Card>
          <Card padding="sm"><CircleSlash aria-hidden="true" /><span><strong>{notAvailable.length}</strong> Not available</span></Card>
        </div>
      ) : null}

      {summary?.incomplete ? (
        <Alert variant="warning" title="Incomplete inventory">
          The read budget was reached before every assignment could be counted. Counts marked
          &ldquo;At least&rdquo; are lower bounds and products marked &ldquo;Not checked&rdquo; were
          skipped. Refresh to try again.
        </Alert>
      ) : null}
      {allForbidden ? (
        <Alert variant="warning" title="No product could be read">
          Google refused every product. Verify that the delegated administrator has license
          management privileges in the Google Admin console.
        </Alert>
      ) : null}

      {summary || error || isLoading ? (
        <DataTable
          ariaLabel="Google Workspace license assignments by product and SKU"
          columns={columns}
          rows={rows}
          rowKey={(row) => row.key}
          loading={isLoading && rows.length === 0}
          error={error}
          errorTitle="License inventory unavailable"
          onRetry={() => void loadSummary()}
          emptyTitle="No license products returned"
          emptyDescription="Google returned no license data for this customer."
          minWidth="44rem"
          className="domains-data-table"
        />
      ) : (
        <EmptyState title="License summary not loaded" icon={<KeyRound aria-hidden="true" />}>
          Loading the summary reads every catalogued product for this tenant. No tenant-wide scan
          runs automatically.
        </EmptyState>
      )}
    </section>
  );
}
