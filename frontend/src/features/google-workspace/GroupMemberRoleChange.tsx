import { ShieldAlert, UserCog } from "lucide-react";
import { FormEvent, type ReactNode, type RefObject, useEffect, useRef, useState } from "react";

import {
  ApiError,
  executeGroupMemberRoleChange,
  previewGroupMemberRoleChange,
  reauthenticateGroupMemberRoleChange,
  reconcileGroupMemberRoleChange
} from "../../api/client";
import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Input, Select } from "../../components/ui/FormControls";
import { Modal } from "../../components/ui/Modal";
import type {
  GoogleWorkspaceGroupMember,
  GroupMemberAssignableRole,
  GroupMemberRolePreview
} from "../../types";

const ROLES: readonly GroupMemberAssignableRole[] = ["MEMBER", "MANAGER", "OWNER"];
const AMBIGUOUS_CODES = new Set([
  "google_timeout",
  "google_network_error",
  "google_service_unavailable",
  "google_api_error"
]);

function isOwnerChange(current: string, target: string): boolean {
  return current === "OWNER" || target === "OWNER";
}

function roleChangeErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "The role change could not be completed safely. Refresh members and try again.";
  }
  const messages: Record<string, string> = {
    group_role_reauthentication_failed:
      "Your WGASuite password was not accepted. No role change was prepared.",
    group_role_reauthentication_required:
      "Ownership changes need a fresh password confirmation. Start the review again.",
    group_role_state_changed:
      "The group, member, role or connection changed after review. Nothing was sent; refresh members and review again.",
    group_role_last_owner_protected:
      "The last direct owner cannot be demoted. Assign another owner first.",
    group_role_member_protected:
      "This member is protected: your own account, the delegated administrator and the service identity are managed in Google Admin.",
    group_role_unchanged: "The member already has this role.",
    group_role_typed_confirmation_invalid:
      "The typed address does not match the member's primary email address.",
    group_member_not_found: "That direct membership no longer exists. Refresh the member list.",
    group_member_unsupported:
      "Only direct, internal users can change role. External and nested members are read-only.",
    group_membership_unsupported:
      "Google does not allow this group's membership to be changed through the Directory API.",
    group_confirmation_invalid: "The approval is no longer valid. Review the change again.",
    group_confirmation_expired: "The approval expired. Review the change again.",
    group_confirmation_used:
      "Another change for this membership is already in progress or submitted. Refresh members first.",
    google_rate_limited: "Google rate-limited this request. Wait before trying again."
  };
  if (error.code && messages[error.code]) return messages[error.code];
  if (error.status === 403) return "Administrator access is required for this organization.";
  return error.message;
}

interface GroupMemberRoleChangeProps {
  organizationId: string;
  groupEmail: string;
  member: GoogleWorkspaceGroupMember | null;
  restoreFocusRef?: RefObject<HTMLElement | null>;
  onClose: () => void;
  onCompleted: (message: string) => void;
}

type UnknownState = { preview: GroupMemberRolePreview; message: string };

export function GroupMemberRoleChange({
  organizationId,
  groupEmail,
  member,
  restoreFocusRef,
  onClose,
  onCompleted
}: GroupMemberRoleChangeProps) {
  const currentRole = member?.role ?? "UNKNOWN";
  const [targetRole, setTargetRole] = useState<GroupMemberAssignableRole | "">("");
  const [localPassword, setLocalPassword] = useState("");
  const [preview, setPreview] = useState<GroupMemberRolePreview | null>(null);
  const [typedConfirmation, setTypedConfirmation] = useState("");
  const [unknown, setUnknown] = useState<UnknownState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const generation = useRef(0);
  const controller = useRef<AbortController | null>(null);
  const inFlight = useRef(false);
  const firstField = useRef<HTMLSelectElement>(null);

  useEffect(() => {
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    inFlight.current = false;
    setTargetRole("");
    setLocalPassword("");
    setPreview(null);
    setTypedConfirmation("");
    setUnknown(null);
    setBusy(false);
    setError(null);
  }, [organizationId, groupEmail, member?.id]);

  useEffect(() => () => controller.current?.abort(), []);

  const ownerChange = targetRole !== "" && isOwnerChange(currentRole, targetRole);
  const options = [
    { value: "", label: "Select a new role" },
    ...ROLES.filter((role) => role !== currentRole).map((role) => ({ value: role, label: role }))
  ];

  // A typed confirmation belongs to exactly one preview: never carry it into the next one.
  function replacePreview(next: GroupMemberRolePreview | null) {
    setPreview(next);
    setTypedConfirmation("");
  }

  function close() {
    if (busy && preview) return;
    generation.current += 1;
    controller.current?.abort();
    controller.current = null;
    setLocalPassword("");
    onClose();
  }

  async function review(event: FormEvent) {
    event.preventDefault();
    if (!member?.email || !targetRole || busy) return;
    if (ownerChange && !localPassword) {
      setError("Enter your WGASuite password to confirm an ownership change.");
      return;
    }
    const current = generation.current + 1;
    generation.current = current;
    const nextController = new AbortController();
    controller.current?.abort();
    controller.current = nextController;
    const transientPassword = localPassword;
    setLocalPassword("");
    setBusy(true);
    setError(null);
    try {
      let reauthenticationToken: string | null = null;
      if (ownerChange) {
        const grant = await reauthenticateGroupMemberRoleChange(
          organizationId,
          {
            group_email: groupEmail,
            member_email: member.email,
            target_role: targetRole,
            password: transientPassword
          },
          nextController.signal
        );
        reauthenticationToken = grant.reauthentication_token;
      }
      const result = await previewGroupMemberRoleChange(
        organizationId,
        {
          group_email: groupEmail,
          member_email: member.email,
          target_role: targetRole,
          reauthentication_token: reauthenticationToken
        },
        nextController.signal
      );
      if (generation.current === current) replacePreview(result);
    } catch (requestError) {
      if (!nextController.signal.aborted && generation.current === current) {
        setError(roleChangeErrorMessage(requestError));
      }
    } finally {
      if (generation.current === current) {
        setBusy(false);
        controller.current = null;
      }
    }
  }

  async function reconcile(state: UnknownState["preview"], current: number) {
    try {
      const result = await reconcileGroupMemberRoleChange(
        organizationId,
        state.confirmation_token,
        state.target_role
      );
      if (generation.current !== current) return;
      if (result.status === "verified") {
        onCompleted(result.message);
      } else {
        setUnknown({ preview: state, message: result.message });
      }
    } catch (reconciliationError) {
      if (generation.current === current) {
        setUnknown({
          preview: state,
          message: `The outcome remains unknown. ${roleChangeErrorMessage(reconciliationError)}`
        });
      }
    }
  }

  async function confirm() {
    if (!preview || busy || inFlight.current) return;
    if (preview.typed_confirmation && typedConfirmation.trim().toLowerCase() !== preview.typed_confirmation.toLowerCase()) {
      return;
    }
    if (Date.parse(preview.expires_at) <= Date.now()) {
      replacePreview(null);
      setError("The approval expired. Review the change again.");
      return;
    }
    inFlight.current = true;
    const current = generation.current + 1;
    generation.current = current;
    setBusy(true);
    setError(null);
    try {
      const result = await executeGroupMemberRoleChange(organizationId, {
        confirmation_token: preview.confirmation_token,
        target_role: preview.target_role,
        typed_confirmation: preview.typed_confirmation ? typedConfirmation.trim() : null
      });
      if (generation.current === current) onCompleted(result.message);
    } catch (requestError) {
      if (generation.current !== current) return;
      if (
        requestError instanceof ApiError &&
        requestError.reconciliationAvailable &&
        AMBIGUOUS_CODES.has(requestError.code ?? "")
      ) {
        const consumed = preview;
        replacePreview(null);
        setUnknown({
          preview: consumed,
          message: "Google did not return a reliable result. Checking the role without resubmitting…"
        });
        await reconcile(consumed, current);
      } else if (
        requestError instanceof ApiError &&
        requestError.code === "group_role_typed_confirmation_invalid"
      ) {
        setError(roleChangeErrorMessage(requestError));
      } else {
        replacePreview(null);
        setError(roleChangeErrorMessage(requestError));
      }
    } finally {
      inFlight.current = false;
      if (generation.current === current) setBusy(false);
    }
  }

  async function checkAgain() {
    if (!unknown || busy) return;
    const current = generation.current + 1;
    generation.current = current;
    setBusy(true);
    try {
      await reconcile(unknown.preview, current);
    } finally {
      if (generation.current === current) setBusy(false);
    }
  }

  const typedMatches =
    !preview?.typed_confirmation ||
    typedConfirmation.trim().toLowerCase() === preview.typed_confirmation.toLowerCase();

  let footer: ReactNode;
  if (unknown) {
    footer = (
      <>
        <Button variant="secondary" onClick={close} disabled={busy}>Close</Button>
        <Button loading={busy} loadingLabel="Checking current role" onClick={() => void checkAgain()}>
          Check current role
        </Button>
      </>
    );
  } else if (preview) {
    footer = (
      <>
        <Button variant="secondary" onClick={close} disabled={busy}>Cancel</Button>
        <Button
          variant={preview.owner_change ? "danger" : "primary"}
          loading={busy}
          loadingLabel="Changing role"
          disabled={!typedMatches}
          onClick={() => void confirm()}
        >
          Change role to {preview.target_role}
        </Button>
      </>
    );
  } else {
    footer = (
      <>
        <Button variant="secondary" onClick={close} disabled={busy}>Cancel</Button>
        <Button
          type="submit"
          form="group-role-form"
          loading={busy}
          loadingLabel="Validating role change"
          disabled={!targetRole || (ownerChange && !localPassword)}
        >
          Review role change
        </Button>
      </>
    );
  }

  return (
    <Modal
      open={member !== null}
      onClose={close}
      title="Change group role"
      description="Only the role of this existing direct membership changes. No member is added or removed."
      initialFocusRef={firstField}
      restoreFocusRef={restoreFocusRef}
      closeDisabled={busy && preview !== null}
      className="group-role-modal"
      footer={footer}
    >
      {member ? (
        <div className="group-confirmation-content">
          <dl className="confirmation-identities">
            <div><dt>Group</dt><dd>{preview?.group_primary_email ?? groupEmail}</dd></div>
            <div><dt>User</dt><dd>{preview?.member_primary_email ?? member.email}</dd></div>
            <div><dt>Current role</dt><dd>{preview?.current_role ?? currentRole}</dd></div>
            {preview ? <div><dt>New role</dt><dd>{preview.target_role}</dd></div> : null}
          </dl>
          {error ? <Alert variant="danger">{error}</Alert> : null}
          {unknown ? (
            <Alert variant="warning" title="Outcome still unknown">
              {unknown.message} The original change will not be sent again.
            </Alert>
          ) : preview ? (
            <>
              <p>{preview.effect}</p>
              {preview.warnings.map((warning) => (
                <Alert key={warning} variant="warning">{warning}</Alert>
              ))}
              {preview.typed_confirmation ? (
                <Input
                  id="group-role-typed-confirmation"
                  label={`Type ${preview.typed_confirmation} to confirm`}
                  autoComplete="off"
                  value={typedConfirmation}
                  onChange={(event) => setTypedConfirmation(event.target.value)}
                />
              ) : null}
              <Alert variant="info">
                This single-use approval expires at {new Date(preview.expires_at).toLocaleTimeString()}.
              </Alert>
            </>
          ) : (
            <form id="group-role-form" className="group-role-form" onSubmit={(event) => void review(event)}>
              <Select
                ref={firstField}
                id="group-role-target"
                label="New role"
                options={options}
                value={targetRole}
                onChange={(event) => {
                  setTargetRole(event.target.value as GroupMemberAssignableRole | "");
                  setError(null);
                }}
                disabled={busy}
              />
              {ownerChange ? (
                <>
                  <p className="group-safety-note">
                    <ShieldAlert aria-hidden="true" />
                    Granting or revoking ownership is privileged. Confirm with your WGASuite password; the password is used once and never stored.
                  </p>
                  <Input
                    id="group-role-password"
                    label="Your WGASuite password"
                    type="password"
                    autoComplete="current-password"
                    value={localPassword}
                    onChange={(event) => setLocalPassword(event.target.value)}
                    disabled={busy}
                  />
                </>
              ) : targetRole ? (
                <p className="group-safety-note">
                  <UserCog aria-hidden="true" />
                  MEMBER and MANAGER changes require review and explicit confirmation.
                </p>
              ) : null}
            </form>
          )}
        </div>
      ) : null}
    </Modal>
  );
}
