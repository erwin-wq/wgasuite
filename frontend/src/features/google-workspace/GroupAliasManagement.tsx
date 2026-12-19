import { AlertTriangle, AtSign, ChevronDown, ChevronRight, Plus, Trash2 } from "lucide-react";
import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceGroupAlias,
  getGoogleWorkspaceGroupAliasInventory,
  previewGoogleWorkspaceGroupAlias,
  reconcileGoogleWorkspaceGroupAlias
} from "../../api/client";
import { Button, IconButton } from "../../components/ui/Button";
import { Card } from "../../components/ui/Card";
import { Alert } from "../../components/ui/Feedback";
import { Input, Select } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceGroup,
  GoogleWorkspaceGroupAliasInventory,
  GoogleWorkspaceGroupAliasPreview,
  GoogleWorkspaceGroupAliasReconciliationResult
} from "../../types";
import { GroupAliasUnknownResolution, type UnresolvedGroupAliasChange } from "./GroupAliasUnknownResolution";

interface GroupAliasManagementProps {
  organizationId: string;
  group: GoogleWorkspaceGroup;
  canMutate: boolean;
  onAliasesChanged: () => Promise<void> | void;
}

const REVIEW_AGAIN_CODES = new Set([
  "google_group_alias_state_changed",
  "google_group_alias_confirmation_expired",
  "google_group_alias_confirmation_used",
  "google_group_alias_confirmation_invalid"
]);

const EARLIER_UNKNOWN_HINT =
  "An earlier group alias change for this group may still be unresolved. If it was reported as unknown, use “Resolve an earlier unknown alias change” below with its reference.";

function groupAliasPreviewError(error: unknown): string {
  const message = groupAliasError(error);
  return error instanceof ApiError && error.code === "google_group_alias_confirmation_used"
    ? `${message} ${EARLIER_UNKNOWN_HINT}`
    : message;
}

function groupAliasError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The group alias operation could not be completed safely.";
  if (REVIEW_AGAIN_CODES.has(error.code ?? "")) {
    return "The group, its aliases, the connection or the protected preview changed. Refresh and review again.";
  }
  if (error.code === "google_group_alias_non_editable") {
    return "The primary address and non-editable aliases cannot be removed through this workflow.";
  }
  if (error.code === "missing_scope_or_permission") {
    return "Authorize the Directory group scope and verify the delegated administrator's Groups privilege.";
  }
  return error.message;
}

function fallbackInventory(group: GoogleWorkspaceGroup): GoogleWorkspaceGroupAliasInventory {
  return {
    group_google_id: group.id,
    primary_email: group.primary_email,
    name: group.name,
    editable_aliases: group.aliases,
    non_editable_aliases: group.non_editable_aliases,
    eligible_domains: [],
    alias_limit: 30,
    inventory_status: "available"
  };
}

export function GroupAliasManagement({
  organizationId,
  group,
  canMutate,
  onAliasesChanged
}: GroupAliasManagementProps) {
  const [inventory, setInventory] = useState(() => fallbackInventory(group));
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ variant: "warning" | "info"; message: string } | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [removeAlias, setRemoveAlias] = useState<string | null>(null);
  const [localPart, setLocalPart] = useState("");
  const [domain, setDomain] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceGroupAliasPreview | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [unresolved, setUnresolved] = useState<UnresolvedGroupAliasChange | null>(null);
  const [earlierResolveOpen, setEarlierResolveOpen] = useState(false);
  const generation = useRef(0);
  const inFlight = useRef(false);
  const controller = useRef<AbortController | null>(null);
  const addTrigger = useRef<HTMLButtonElement>(null);
  const addField = useRef<HTMLInputElement>(null);
  const removeTrigger = useRef<HTMLButtonElement | null>(null);

  const loadInventory = useCallback(async () => {
    if (!canMutate) {
      setInventory(fallbackInventory(group));
      return;
    }
    controller.current?.abort();
    const requestController = new AbortController();
    controller.current = requestController;
    const currentGeneration = generation.current + 1;
    generation.current = currentGeneration;
    setLoading(true);
    setError(null);
    try {
      const result = await getGoogleWorkspaceGroupAliasInventory(
        organizationId,
        group.id,
        requestController.signal
      );
      if (generation.current === currentGeneration) {
        setInventory(result);
        setDomain((current) => current || result.eligible_domains[0] || "");
      }
    } catch (requestError) {
      if (!requestController.signal.aborted && generation.current === currentGeneration) {
        setError(groupAliasError(requestError));
      }
    } finally {
      if (generation.current === currentGeneration) setLoading(false);
    }
  }, [canMutate, group, organizationId]);

  useEffect(() => {
    setInventory(fallbackInventory(group));
    setAddOpen(false);
    setRemoveAlias(null);
    setPreview(null);
    setTypedConfirmation("");
    setLocalPart("");
    setDomain("");
    setBusy(false);
    inFlight.current = false;
    void loadInventory();
    return () => {
      generation.current += 1;
      controller.current?.abort();
    };
  }, [group, loadInventory, organizationId]);

  // A successful change refreshes the same group object; keep the outcome visible across that
  // refresh and clear it only when another group or tenant is selected.
  useEffect(() => {
    setSuccess(null);
    setNotice(null);
    setUnresolved(null);
    setEarlierResolveOpen(false);
  }, [organizationId, group.id]);

  const proposedAlias = useMemo(
    () => (localPart.trim() && domain ? `${localPart.trim().toLowerCase()}@${domain}` : ""),
    [domain, localPart]
  );

  function closeDialog() {
    if (busy) return;
    generation.current += 1;
    controller.current?.abort();
    setAddOpen(false);
    setRemoveAlias(null);
    setPreview(null);
    setTypedConfirmation("");
    setError(null);
  }

  async function requestPreview(event: FormEvent) {
    event.preventDefault();
    const operation = removeAlias ? "remove" : "add";
    const alias = removeAlias ?? proposedAlias;
    if (!alias || busy || inFlight.current) return;
    inFlight.current = true;
    const currentGeneration = generation.current + 1;
    generation.current = currentGeneration;
    setBusy(true);
    setError(null);
    try {
      const result = await previewGoogleWorkspaceGroupAlias(organizationId, operation, group.id, alias);
      if (generation.current === currentGeneration) setPreview(result);
    } catch (requestError) {
      if (generation.current === currentGeneration) setError(groupAliasPreviewError(requestError));
    } finally {
      inFlight.current = false;
      if (generation.current === currentGeneration) setBusy(false);
    }
  }

  async function confirmMutation() {
    if (!preview || typedConfirmation !== preview.typed_confirmation || busy || inFlight.current) return;
    inFlight.current = true;
    const operation = preview.operation === "group_alias_add" ? "add" : "remove";
    const currentGeneration = generation.current + 1;
    generation.current = currentGeneration;
    setBusy(true);
    setError(null);
    setNotice(null);
    setUnresolved(null);
    try {
      const result = await executeGoogleWorkspaceGroupAlias(
        organizationId,
        operation,
        preview.confirmation_token,
        preview.alias,
        typedConfirmation
      );
      if (generation.current !== currentGeneration) return;
      setSuccess(result.message);
      setAddOpen(false);
      setRemoveAlias(null);
      setPreview(null);
      setTypedConfirmation("");
      setLocalPart("");
      setBusy(false);
      await onAliasesChanged();
    } catch (requestError) {
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        if (generation.current !== currentGeneration) return;
        // The approval was consumed: never offer it (or its typed confirmation) again.
        const consumed = preview;
        setPreview(null);
        setTypedConfirmation("");
        let outcome: { variant: "warning" | "info"; message: string };
        // Only a still-unknown outcome is offered the read-only resolve-unknown escape.
        let stillUnknown: UnresolvedGroupAliasChange | null = null;
        try {
          const result = await reconcileGoogleWorkspaceGroupAlias(
            organizationId,
            consumed.confirmation_token,
            consumed.alias
          );
          outcome = {
            variant: result.status === "observed_not_applied" ? "info" : "warning",
            message: `${result.message} Reference: ${result.correlation_id}.`
          };
          if (result.status === "unknown") {
            stillUnknown = {
              correlationId: result.correlation_id,
              alias: result.alias,
              operation: result.operation
            };
          }
        } catch (reconciliationError) {
          outcome = {
            variant: "warning",
            message: `The outcome remains unknown and was not resubmitted. ${groupAliasError(reconciliationError)}`
          };
          if (requestError.correlationId) {
            stillUnknown = {
              correlationId: requestError.correlationId,
              alias: consumed.alias,
              operation: consumed.operation
            };
          }
        }
        if (generation.current !== currentGeneration) return;
        setAddOpen(false);
        setRemoveAlias(null);
        setLocalPart("");
        setSuccess(null);
        setNotice(outcome);
        setUnresolved(stillUnknown);
        setBusy(false);
        await loadInventory();
        await onAliasesChanged();
      } else if (generation.current === currentGeneration) {
        setError(groupAliasError(requestError));
      }
    } finally {
      inFlight.current = false;
      if (generation.current === currentGeneration) setBusy(false);
    }
  }

  async function handleUnknownResolved(result: GoogleWorkspaceGroupAliasReconciliationResult) {
    setUnresolved(null);
    setEarlierResolveOpen(false);
    setSuccess(null);
    setNotice({
      variant: result.status === "observed_not_applied" ? "info" : "warning",
      message: `${result.message} Reference: ${result.correlation_id}.`
    });
    await loadInventory();
    await onAliasesChanged();
  }

  const operation = removeAlias ? "remove" : "add";
  const dialogOpen = addOpen || removeAlias !== null;
  const atLimit = inventory.editable_aliases.length >= inventory.alias_limit;

  return (
    <Card as="section" className="group-alias-panel" padding="md" aria-labelledby="group-aliases-heading">
      <div className="group-add-heading">
        <h3 id="group-aliases-heading">Group addresses</h3>
        <p>Mail sent to an editable alias is delivered to this group. The primary address is never changed here.</p>
      </div>
      <div className="user-alias-management group-alias-management">
        <div className="user-email-groups">
          <div>
            <strong>Primary address</strong>
            <div className="alias-list"><span>{inventory.primary_email}</span></div>
          </div>
          <div>
            <strong>Editable group aliases</strong>
            <div className="alias-list alias-list--editable">
              {inventory.editable_aliases.length > 0 ? inventory.editable_aliases.map((alias) => (
                <span key={alias}>
                  {alias}
                  {canMutate ? <IconButton
                    size="sm"
                    variant="ghost"
                    label={`Remove group alias ${alias}`}
                    icon={<Trash2 aria-hidden="true" />}
                    onClick={(event) => {
                      removeTrigger.current = event.currentTarget;
                      setRemoveAlias(alias);
                      setPreview(null);
                      setError(null);
                    }}
                    disabled={busy || loading}
                  /> : null}
                </span>
              )) : <em>No editable aliases</em>}
            </div>
          </div>
          <div>
            <strong>Non-editable aliases</strong>
            <div className="alias-list">
              {inventory.non_editable_aliases.length > 0
                ? inventory.non_editable_aliases.map((alias) => <span key={alias}>{alias}</span>)
                : <em>No non-editable aliases</em>}
            </div>
          </div>
        </div>

        {canMutate ? <div className="user-alias-toolbar">
          <span>{loading ? "Refreshing group aliases…" : `${inventory.editable_aliases.length} of ${inventory.alias_limit} editable group aliases used`}</span>
          <Button
            ref={addTrigger}
            size="sm"
            variant="secondary"
            onClick={() => { setAddOpen(true); setPreview(null); setError(null); }}
            disabled={loading || busy || inventory.eligible_domains.length === 0 || atLimit}
          >
            <Plus aria-hidden="true" /> Add group alias
          </Button>
        </div> : <p className="group-safety-note">Only customer administrators can change group aliases.</p>}
        {success ? <Alert variant="success">{success}</Alert> : null}
        {notice ? <Alert variant={notice.variant}>{notice.message}</Alert> : null}
        {canMutate && unresolved ? <GroupAliasUnknownResolution
          key={unresolved.correlationId}
          organizationId={organizationId}
          change={unresolved}
          onResolved={handleUnknownResolved}
          onDismiss={() => setUnresolved(null)}
        /> : null}
        {canMutate && !unresolved ? <div className="group-alias-earlier-unknown">
          <Button
            size="sm"
            variant="ghost"
            aria-expanded={earlierResolveOpen}
            aria-controls={earlierResolveOpen ? "group-alias-earlier-unknown-panel" : undefined}
            onClick={() => setEarlierResolveOpen((open) => !open)}
          >
            {earlierResolveOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
            Resolve an earlier unknown alias change
          </Button>
          {earlierResolveOpen ? <div id="group-alias-earlier-unknown-panel">
            <GroupAliasUnknownResolution
              organizationId={organizationId}
              onResolved={handleUnknownResolved}
              onDismiss={() => setEarlierResolveOpen(false)}
            />
          </div> : null}
        </div> : null}
        {error && !dialogOpen ? <Alert variant="danger">{error}</Alert> : null}
      </div>

      <Modal
        open={dialogOpen}
        onClose={closeDialog}
        title={operation === "add" ? "Add group alias" : "Remove group alias"}
        description={operation === "add"
          ? `Add one editable alias to ${inventory.primary_email}.`
          : `Remove one editable alias from ${inventory.primary_email} without changing its primary address.`}
        initialFocusRef={operation === "add" ? addField : undefined}
        restoreFocusRef={operation === "add" ? addTrigger : removeTrigger}
        closeDisabled={busy}
        className="user-alias-modal group-alias-modal"
        footer={preview ? <>
          <Button variant="secondary" onClick={() => { setPreview(null); setTypedConfirmation(""); }} disabled={busy}>Back</Button>
          <Button variant={operation === "remove" ? "danger" : "primary"} loading={busy} disabled={typedConfirmation !== preview.typed_confirmation} onClick={() => void confirmMutation()}>
            Confirm one {operation}
          </Button>
        </> : undefined}
      >
        {!preview ? <form className="user-alias-form" onSubmit={(event) => void requestPreview(event)}>
          {operation === "add" ? <div className="user-alias-address-fields">
            <Input ref={addField} label="Alias local part" required autoComplete="off" value={localPart} onChange={(event) => setLocalPart(event.target.value)} leadingIcon={<AtSign />} />
            <Select label="Verified Workspace domain" required value={domain} onChange={(event) => setDomain(event.target.value)} options={inventory.eligible_domains.map((value) => ({ value, label: `@${value}` }))} />
          </div> : <dl className="user-alias-preview"><div><dt>Editable group alias</dt><dd>{removeAlias}</dd></div></dl>}
          <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />}>
            {operation === "add"
              ? "Google can take up to 24 hours to begin delivering mail for a new group alias."
              : "Mail sent to this address can stop reaching the group, and external systems may still reference it."}
          </Alert>
          {error ? <Alert variant="danger">{error}</Alert> : null}
          <div className="user-profile-form-actions">
            <Button variant="secondary" onClick={closeDialog}>Cancel</Button>
            <Button type="submit" loading={busy} disabled={operation === "add" ? !proposedAlias : !removeAlias}>Review {operation}</Button>
          </div>
        </form> : <div className="user-profile-preview">
          <dl className="user-alias-preview">
            <div><dt>Group</dt><dd>{preview.primary_email}</dd></div>
            <div><dt>Exact alias</dt><dd>{preview.alias}</dd></div>
            <div><dt>Operation</dt><dd>{operation === "add" ? "Add editable group alias" : "Remove editable group alias"}</dd></div>
          </dl>
          <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />}>{preview.effect} Exactly one Google write is submitted without automatic retries.</Alert>
          <Input label={`Type ${preview.typed_confirmation} to confirm`} autoComplete="off" value={typedConfirmation} onChange={(event) => setTypedConfirmation(event.target.value.trim().toLowerCase())} />
          {error ? <Alert variant="danger">{error}</Alert> : null}
        </div>}
      </Modal>
    </Card>
  );
}
