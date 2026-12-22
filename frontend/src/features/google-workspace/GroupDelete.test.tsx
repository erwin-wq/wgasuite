import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  checkGoogleWorkspaceGroupDelete,
  executeGoogleWorkspaceGroupDelete,
  previewGoogleWorkspaceGroupDelete,
  reauthenticateGoogleWorkspaceGroupDelete,
  reconcileGoogleWorkspaceGroupChange,
  resolveUnknownGoogleWorkspaceGroupChange
} from "../../api/client";
import type {
  GoogleWorkspaceGroup,
  GoogleWorkspaceGroupDeleteCheck,
  GoogleWorkspaceGroupDeleteEvidence,
  GoogleWorkspaceGroupDeletePreview
} from "../../types";
import { GroupDelete } from "./GroupDelete";

vi.mock("../../api/client", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../api/client")>();
  return {
    ...original,
    checkGoogleWorkspaceGroupDelete: vi.fn(),
    executeGoogleWorkspaceGroupDelete: vi.fn(),
    previewGoogleWorkspaceGroupDelete: vi.fn(),
    reauthenticateGoogleWorkspaceGroupDelete: vi.fn(),
    reconcileGoogleWorkspaceGroupChange: vi.fn(),
    resolveUnknownGoogleWorkspaceGroupChange: vi.fn()
  };
});

const group: GoogleWorkspaceGroup = {
  id: "group-9",
  primary_email: "retired@example.test",
  name: "Retired team",
  description: null,
  aliases: ["old-team@example.test"],
  non_editable_aliases: [],
  direct_members_count: 3,
  membership_mutable: true,
  restriction_reason: null
};

const evidence: GoogleWorkspaceGroupDeleteEvidence = {
  group_google_id: "group-9",
  primary_email: "retired@example.test",
  name: "Retired team",
  aliases: ["old-team@example.test"],
  non_editable_aliases: [],
  direct_member_count: 3,
  owner_count: 1,
  manager_count: 0,
  nested_group_count: 1,
  admin_role_assignment_count: 0,
  admin_role_names: [],
  parent_group_count: 1,
  parent_groups: [{ id: "p-1", email: "all-staff@example.test", name: "All staff" }],
  refusals: [],
  deletable: true
};

const check: GoogleWorkspaceGroupDeleteCheck = {
  evidence,
  typed_confirmation: "DELETE GROUP retired@example.test",
  known_limitations: ["WGASuite cannot restore a deleted group."]
};

const preview: GoogleWorkspaceGroupDeletePreview = {
  evidence,
  typed_confirmation: "DELETE GROUP retired@example.test",
  confirmation_token: "fictional-group-delete-token",
  expires_at: "2099-01-01T00:00:00Z",
  effect: "Google permanently deletes this group. WGASuite cannot restore the group.",
  known_limitations: []
};

function renderDelete(onDeleted = vi.fn(), canMutate = true) {
  render(<GroupDelete organizationId="org-1" group={group} canMutate={canMutate} onDeleted={onDeleted} />);
  return onDeleted;
}

async function openPreview() {
  fireEvent.click(screen.getByRole("button", { name: "Check" }));
  await screen.findByText("Administrator role assignments");
  fireEvent.click(screen.getByRole("button", { name: /Delete group…/ }));
  fireEvent.change(screen.getByLabelText(/Your WGASuite password/), { target: { value: "synthetic-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Reauthenticate and review" }));
  return screen.findByLabelText("Type “DELETE GROUP retired@example.test” to confirm");
}

describe("GroupDelete", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(checkGoogleWorkspaceGroupDelete).mockResolvedValue(check);
    vi.mocked(reauthenticateGoogleWorkspaceGroupDelete).mockResolvedValue({
      reauthentication_token: "fictional-reauth-token",
      expires_at: "2099-01-01T00:00:00Z"
    });
    vi.mocked(previewGoogleWorkspaceGroupDelete).mockResolvedValue(preview);
  });

  it("shows the evidence and keeps delete disabled until a check passed", async () => {
    renderDelete();
    expect(screen.getByRole("button", { name: /Delete group…/ })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    const list = await screen.findByRole("list", { name: /Deletion checks for retired@example.test/ });
    expect(within(list).getByText("Direct members")).toBeInTheDocument();
    expect(within(list).getByText("old-team@example.test")).toBeInTheDocument();
    expect(within(list).getByText("all-staff@example.test")).toBeInTheDocument();
    expect(within(list).getByText("Clear")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Delete group…/ })).toBeEnabled();
    expect(checkGoogleWorkspaceGroupDelete).toHaveBeenCalledWith("org-1", "group-9", expect.any(AbortSignal));
  });

  it("refuses a group that holds administrator role assignments", async () => {
    vi.mocked(checkGoogleWorkspaceGroupDelete).mockResolvedValue({
      ...check,
      evidence: {
        ...evidence,
        admin_role_assignment_count: 1,
        admin_role_names: ["Help desk admin"],
        refusals: [{ code: "admin_role_assignments", detail: "The group holds administrator role assignments." }],
        deletable: false
      }
    });
    renderDelete();
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    expect(await screen.findByText("Blocks deletion")).toBeInTheDocument();
    expect(screen.getByText("Help desk admin")).toBeInTheDocument();
    expect(screen.getByText(/silently revoke administrator rights/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Delete group…/ })).toBeDisabled();
  });

  it("shows permanent refusals for a too-large group and a role-holding parent group", async () => {
    vi.mocked(checkGoogleWorkspaceGroupDelete).mockResolvedValue({
      ...check,
      evidence: {
        ...evidence,
        direct_member_count: null,
        owner_count: null,
        manager_count: null,
        nested_group_count: null,
        refusals: [
          { code: "group_too_large_to_verify", detail: "The group has more than 2,000 direct members." },
          { code: "parent_group_holds_admin_role", detail: "A group this group belongs to holds administrator role assignments." }
        ],
        deletable: false
      }
    });
    renderDelete();
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    expect(await screen.findByText("Too large to verify")).toBeInTheDocument();
    expect(screen.getByText("Parent group holds an administrator role")).toBeInTheDocument();
    expect(screen.getAllByText("Blocks deletion").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole("button", { name: /Delete group…/ })).toBeDisabled();
  });

  it("requires reauthentication and the exact typed confirmation, then deletes once", async () => {
    vi.mocked(executeGoogleWorkspaceGroupDelete).mockResolvedValue({
      group_google_id: "group-9",
      primary_email: "retired@example.test",
      outcome: "deleted",
      message: "Google accepted the deletion of the group."
    });
    const onDeleted = renderDelete();
    const typed = await openPreview();
    expect(reauthenticateGoogleWorkspaceGroupDelete).toHaveBeenCalledWith(
      "org-1",
      { group_google_id: "group-9", password: "synthetic-password" },
      expect.any(AbortSignal)
    );
    const confirm = screen.getByRole("button", { name: "Delete group once" });
    expect(confirm).toBeDisabled();
    fireEvent.change(typed, { target: { value: "DELETE GROUP other@example.test" } });
    expect(confirm).toBeDisabled();
    fireEvent.change(typed, { target: { value: "DELETE GROUP retired@example.test" } });
    expect(confirm).toBeEnabled();
    fireEvent.click(confirm);
    await waitFor(() => expect(onDeleted).toHaveBeenCalledWith("Google accepted the deletion of the group."));
    expect(executeGoogleWorkspaceGroupDelete).toHaveBeenCalledTimes(1);
    expect(executeGoogleWorkspaceGroupDelete).toHaveBeenCalledWith(
      "org-1",
      {
        group_google_id: "group-9",
        confirmation_token: "fictional-group-delete-token",
        typed_confirmation: "DELETE GROUP retired@example.test"
      },
      expect.any(AbortSignal)
    );
  });

  it("reports a refused preview without preparing a deletion", async () => {
    vi.mocked(previewGoogleWorkspaceGroupDelete).mockRejectedValue(
      new ApiError("Refused.", 409, "group_delete_refused")
    );
    renderDelete();
    fireEvent.click(screen.getByRole("button", { name: "Check" }));
    await screen.findByText("Administrator role assignments");
    fireEvent.click(screen.getByRole("button", { name: /Delete group…/ }));
    fireEvent.change(screen.getByLabelText(/Your WGASuite password/), { target: { value: "synthetic-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Reauthenticate and review" }));
    expect(await screen.findByText(/WGASuite refuses to delete this group/)).toBeInTheDocument();
    expect(executeGoogleWorkspaceGroupDelete).not.toHaveBeenCalled();
  });

  it("reconciles an unknown outcome once and offers the resolve-unknown panel", async () => {
    vi.mocked(executeGoogleWorkspaceGroupDelete).mockRejectedValue(
      new ApiError("Timed out.", 504, "google_timeout", {
        correlationId: "11111111-2222-4333-8444-555555555555",
        reconciliationAvailable: true
      })
    );
    vi.mocked(reconcileGoogleWorkspaceGroupChange).mockResolvedValue({
      operation: "group_delete",
      status: "unknown",
      group_google_id: "group-9",
      primary_email: "retired@example.test",
      attempts: 3,
      correlation_id: "11111111-2222-4333-8444-555555555555",
      previous_status: "unknown",
      resolved_by_original_actor: true,
      message: "Google still shows the group, or it could not be read."
    });
    vi.mocked(resolveUnknownGoogleWorkspaceGroupChange).mockResolvedValue({
      operation: "group_delete",
      status: "observed_applied_unattributed",
      group_google_id: "group-9",
      primary_email: "retired@example.test",
      attempts: 1,
      correlation_id: "11111111-2222-4333-8444-555555555555",
      previous_status: "unknown",
      resolved_by_original_actor: true,
      message: "Google no longer shows the group, so it is recorded as deleted."
    });
    const onDeleted = renderDelete();
    const typed = await openPreview();
    fireEvent.change(typed, { target: { value: "DELETE GROUP retired@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Delete group once" }));
    expect(await screen.findByText(/Resolve the unknown group deletion/)).toBeInTheDocument();
    expect(screen.getByText(/just-deleted group/)).toBeInTheDocument();
    expect(onDeleted).not.toHaveBeenCalled();
    expect(executeGoogleWorkspaceGroupDelete).toHaveBeenCalledTimes(1);
    fireEvent.change(screen.getByLabelText(/RESOLVE UNKNOWN/), { target: { value: "RESOLVE UNKNOWN" } });
    fireEvent.click(screen.getByRole("button", { name: "Check Google and resolve" }));
    await waitFor(() => expect(onDeleted).toHaveBeenCalledTimes(1));
    expect(executeGoogleWorkspaceGroupDelete).toHaveBeenCalledTimes(1);
  });

  it("hides delete controls from non-administrators", () => {
    renderDelete(vi.fn(), false);
    expect(screen.queryByRole("button", { name: "Check" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Delete group…/ })).not.toBeInTheDocument();
    expect(screen.getByText("Only customer administrators can delete groups.")).toBeInTheDocument();
  });
});
