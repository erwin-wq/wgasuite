import { AlertTriangle, AtSign, Plus, Trash2 } from "lucide-react";
import { FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  ApiError,
  executeGoogleWorkspaceUserAlias,
  getGoogleWorkspaceUserAliasInventory,
  previewGoogleWorkspaceUserAlias,
  reconcileGoogleWorkspaceUserAlias
} from "../../api/client";
import { Button, IconButton } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Select } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceUser,
  GoogleWorkspaceUserAliasInventory,
  GoogleWorkspaceUserAliasPreview
} from "../../types";
import {
  EARLIER_UNKNOWN_USER_CHANGE_HINT,
  unknownUserChangeReference
} from "./googleWorkspaceUserPresentation";

interface UserAliasManagementProps {
  organizationId: string;
  user: GoogleWorkspaceUser;
  canMutate: boolean;
  onRefreshById: (userId: string) => Promise<void>;
}

function aliasError(error: unknown): string {
  if (!(error instanceof ApiError)) return "The alias operation could not be completed safely.";
  const reviewAgain = new Set([
    "google_user_alias_state_changed",
    "google_user_alias_confirmation_expired"
  ]);
  if (error.code === "google_user_alias_confirmation_used") {
    return `The protected preview is no longer available. Refresh and review again. ${EARLIER_UNKNOWN_USER_CHANGE_HINT}`;
  }
  if (reviewAgain.has(error.code ?? "")) {
    return "The user, alias inventory, or protected preview changed. Refresh and review again.";
  }
  if (error.code === "google_user_alias_non_editable") {
    return "Primary and non-editable aliases cannot be removed through this workflow.";
  }
  return error.message;
}

function fallbackInventory(user: GoogleWorkspaceUser): GoogleWorkspaceUserAliasInventory {
  return {
    target_google_id: user.id,
    primary_email: user.primary_email,
    editable_aliases: user.aliases,
    non_editable_aliases: user.non_editable_aliases,
    eligible_domains: [],
    alias_limit: 30,
    inventory_status: "available"
  };
}

export function UserAliasManagement({
  organizationId,
  user,
  canMutate,
  onRefreshById
}: UserAliasManagementProps) {
  const [inventory, setInventory] = useState(() => fallbackInventory(user));
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [removeAlias, setRemoveAlias] = useState<string | null>(null);
  const [localPart, setLocalPart] = useState("");
  const [domain, setDomain] = useState("");
  const [preview, setPreview] = useState<GoogleWorkspaceUserAliasPreview | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const generation = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const addTrigger = useRef<HTMLButtonElement>(null);
  const addField = useRef<HTMLInputElement>(null);
  const removeTrigger = useRef<HTMLButtonElement | null>(null);

  const loadInventory = useCallback(async () => {
    if (!canMutate) {
      setInventory(fallbackInventory(user));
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
      const result = await getGoogleWorkspaceUserAliasInventory(
        organizationId,
        user.id,
        requestController.signal
      );
      if (generation.current === currentGeneration) {
        setInventory(result);
        setDomain((current) => current || result.eligible_domains[0] || "");
      }
    } catch (requestError) {
      if (!requestController.signal.aborted && generation.current === currentGeneration) {
        setError(aliasError(requestError));
      }
    } finally {
      if (generation.current === currentGeneration) setLoading(false);
    }
  }, [canMutate, organizationId, user]);

  useEffect(() => {
    setInventory(fallbackInventory(user));
    setAddOpen(false);
    setRemoveAlias(null);
    setPreview(null);
    setTypedConfirmation("");
    setLocalPart("");
    setDomain("");
    void loadInventory();
    return () => {
      generation.current += 1;
      controller.current?.abort();
    };
  }, [loadInventory, organizationId, user]);

  // A successful mutation refreshes the same user, which produces a new `user` object.
  // Keep the outcome visible across that refresh; clear it only for another user or tenant.
  useEffect(() => {
    setSuccess(null);
  }, [organizationId, user.id]);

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
    if (!alias || busy) return;
    const currentGeneration = generation.current + 1;
    generation.current = currentGeneration;
    setBusy(true);
    setError(null);
    try {
      const result = await previewGoogleWorkspaceUserAlias(
        organizationId,
        operation,
        user.id,
        alias
      );
      if (generation.current === currentGeneration) setPreview(result);
    } catch (requestError) {
      if (generation.current === currentGeneration) setError(aliasError(requestError));
    } finally {
      if (generation.current === currentGeneration) setBusy(false);
    }
  }

  async function confirmMutation() {
    if (!preview || typedConfirmation !== preview.typed_confirmation || busy) return;
    const operation = preview.operation === "user_alias_add" ? "add" : "remove";
    const currentGeneration = generation.current + 1;
    generation.current = currentGeneration;
    setBusy(true);
    setError(null);
    try {
      const result = await executeGoogleWorkspaceUserAlias(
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
      await onRefreshById(user.id);
      await loadInventory();
    } catch (requestError) {
      if (requestError instanceof ApiError && requestError.reconciliationAvailable) {
        try {
          const result = await reconcileGoogleWorkspaceUserAlias(
            organizationId,
            preview.confirmation_token,
            preview.alias
          );
          if (generation.current === currentGeneration) {
            setError(result.message + (
              result.status === "unknown" ? unknownUserChangeReference(requestError.correlationId) : ""
            ));
          }
        } catch (reconciliationError) {
          if (generation.current === currentGeneration) {
            setError(aliasError(reconciliationError) + unknownUserChangeReference(requestError.correlationId));
          }
        }
      } else if (generation.current === currentGeneration) {
        setError(aliasError(requestError));
      }
    } finally {
      if (generation.current === currentGeneration) setBusy(false);
    }
  }

  const operation = removeAlias ? "remove" : "add";
  const dialogOpen = addOpen || removeAlias !== null;

  return (
    <div className="user-alias-management">
      <div className="user-email-groups">
        <div>
          <strong>Primary email</strong>
          <div className="alias-list"><span>{inventory.primary_email}</span></div>
        </div>
        <div>
          <strong>Editable user aliases</strong>
          <div className="alias-list alias-list--editable">
            {inventory.editable_aliases.length > 0 ? inventory.editable_aliases.map((alias) => (
              <span key={alias}>
                {alias}
                {canMutate ? <IconButton
                  size="sm"
                  variant="ghost"
                  label={`Remove alias ${alias}`}
                  icon={<Trash2 aria-hidden="true" />}
                  onClick={(event) => {
                    removeTrigger.current = event.currentTarget;
                    setRemoveAlias(alias);
                    setPreview(null);
                    setError(null);
                  }}
                  disabled={busy}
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
        <span>{loading ? "Refreshing aliases…" : `${inventory.editable_aliases.length} of ${inventory.alias_limit} editable aliases used`}</span>
        <Button
          ref={addTrigger}
          size="sm"
          variant="secondary"
          onClick={() => { setAddOpen(true); setPreview(null); setError(null); }}
          disabled={loading || inventory.eligible_domains.length === 0 || inventory.editable_aliases.length >= inventory.alias_limit}
        >
          <Plus aria-hidden="true" /> Add alias
        </Button>
      </div> : null}
      {success ? <Alert variant="success">{success}</Alert> : null}
      {error && !dialogOpen ? <Alert variant="danger">{error}</Alert> : null}

      <Modal
        open={dialogOpen}
        onClose={closeDialog}
        title={operation === "add" ? "Add user alias" : "Remove user alias"}
        description={operation === "add"
          ? "Add one editable alias to this existing mailbox."
          : "Remove one editable alias without changing the primary address."}
        initialFocusRef={operation === "add" ? addField : undefined}
        restoreFocusRef={operation === "add" ? addTrigger : removeTrigger}
        closeDisabled={busy}
        className="user-alias-modal"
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
          </div> : <dl className="user-alias-preview"><div><dt>Editable alias</dt><dd>{removeAlias}</dd></div></dl>}
          <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />}>
            {operation === "add"
              ? "Google can take up to 24 hours to begin delivering mail to a new alias."
              : "Mail sent to this address can stop arriving, and external systems may still reference it."}
          </Alert>
          {error ? <Alert variant="danger">{error}</Alert> : null}
          <div className="user-profile-form-actions">
            <Button variant="secondary" onClick={closeDialog}>Cancel</Button>
            <Button type="submit" loading={busy} disabled={operation === "add" ? !proposedAlias : !removeAlias}>Review {operation}</Button>
          </div>
        </form> : <div className="user-profile-preview">
          <dl className="user-alias-preview">
            <div><dt>Primary email</dt><dd>{preview.primary_email}</dd></div>
            <div><dt>Exact alias</dt><dd>{preview.alias}</dd></div>
            <div><dt>Operation</dt><dd>{operation === "add" ? "Add editable alias" : "Remove editable alias"}</dd></div>
          </dl>
          <Alert variant="warning" icon={<AlertTriangle aria-hidden="true" />}>{preview.effect} Exactly one Google write is submitted without automatic retries.</Alert>
          <Input label={`Type ${preview.typed_confirmation} to confirm`} autoComplete="off" value={typedConfirmation} onChange={(event) => setTypedConfirmation(event.target.value.trim().toLowerCase())} />
          {error ? <Alert variant="danger">{error}</Alert> : null}
        </div>}
      </Modal>
    </div>
  );
}
