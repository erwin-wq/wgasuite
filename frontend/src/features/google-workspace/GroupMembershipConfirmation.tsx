import type { RefObject } from "react";

import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";
import { Modal } from "../../components/ui/Modal";
import type { GroupMembershipPreview } from "../../types";

interface GroupMembershipConfirmationProps {
  /** The reviewed change; `null` keeps the dialog closed. */
  preview: GroupMembershipPreview | null;
  busy: boolean;
  restoreFocusRef: RefObject<HTMLElement | null>;
  onCancel: () => void;
  onConfirm: () => void;
}

/** Explicit confirmation of one reviewed direct membership change. */
export function GroupMembershipConfirmation({
  preview,
  busy,
  restoreFocusRef,
  onCancel,
  onConfirm
}: GroupMembershipConfirmationProps) {
  return (
    <Modal
      open={preview !== null}
      onClose={onCancel}
      title={`Confirm membership ${preview?.operation ?? "change"}`}
      description={preview?.effect}
      closeDisabled={busy}
      restoreFocusRef={restoreFocusRef}
      footer={preview ? (
        <>
          <Button variant="secondary" onClick={onCancel} disabled={busy}>Cancel</Button>
          <Button
            variant={preview.operation === "remove" ? "danger" : "primary"}
            loading={busy}
            loadingLabel={`Confirming ${preview.operation}`}
            onClick={onConfirm}
          >
            Confirm {preview.operation}
          </Button>
        </>
      ) : undefined}
    >
      {preview ? (
        <div className="group-confirmation-content">
          <dl className="confirmation-identities">
            <div><dt>Group</dt><dd>{preview.group_primary_email}</dd></div>
            <div><dt>User</dt><dd>{preview.member_primary_email}</dd></div>
            <div><dt>Role</dt><dd>{preview.member_role}</dd></div>
          </dl>
          <Alert variant="warning">
            This single-use approval expires at {new Date(preview.expires_at).toLocaleTimeString()}.
          </Alert>
        </div>
      ) : null}
    </Modal>
  );
}
