import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  executeGoogleWorkspaceUserProfileUpdate,
  executeGoogleWorkspaceUserRename,
  previewGoogleWorkspaceUserProfileUpdate,
  previewGoogleWorkspaceUserRename
} from "../../api/client";
import type { GoogleWorkspaceUser } from "../../types";
import { UserProfileManagement } from "./UserProfileManagement";

vi.mock("../../api/client", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../api/client")>();
  return {
    ...original,
    executeGoogleWorkspaceUserProfileUpdate: vi.fn(),
    executeGoogleWorkspaceUserRename: vi.fn(),
    previewGoogleWorkspaceUserProfileUpdate: vi.fn(),
    previewGoogleWorkspaceUserRename: vi.fn(),
    reconcileGoogleWorkspaceUserUpdate: vi.fn()
  };
});

const profileValue = (value: string | null) => ({
  status: value ? "available" as const : "not_configured" as const,
  value
});

const user: GoogleWorkspaceUser = {
  id: "user-1",
  full_name: "Casey Example",
  primary_email: "casey@example.test",
  aliases: [],
  non_editable_aliases: [],
  suspended: false,
  archived: false,
  org_unit_path: "/",
  is_mailbox_setup: true,
  matched_by: "primary_email",
  is_super_admin: false,
  is_delegated_admin: false,
  is_guest_user: false,
  creation_time: null,
  last_login_time: null,
  suspension_reason: null,
  deletion_time: null,
  profile: {
    first_name: profileValue("Casey"),
    last_name: profileValue("Example"),
    display_name: profileValue("Casey Example"),
    employee_id: { status: "unsupported", value: null },
    department: profileValue("Engineering"),
    job_title: profileValue("Engineer"),
    manager: profileValue("manager@example.test"),
    organization_name: profileValue("Example Co"),
    organization_location: profileValue("Amsterdam"),
    work_phones: { status: "available", items: [{ value: "+31 20", type: "work", primary: true }] },
    work_emails: { status: "not_configured", items: [] },
    recovery_email: { status: "withheld", value: null },
    recovery_phone: { status: "withheld", value: null },
    password_change_required: { status: "available", value: false }
  }
};

function renderManagement(onRefreshById = vi.fn().mockResolvedValue(undefined)) {
  render(
    <UserProfileManagement
      organizationId="organization-1"
      user={user}
      canMutate
      onRefreshById={onRefreshById}
    />
  );
  return onRefreshById;
}

describe("UserProfileManagement", () => {
  beforeEach(() => vi.clearAllMocks());

  it("previews and executes only changed work-profile fields", async () => {
    vi.mocked(previewGoogleWorkspaceUserProfileUpdate).mockResolvedValue({
      target_google_id: "user-1",
      primary_email: user.primary_email,
      changes: [{ field: "job_title", current: "Engineer", proposed: "Senior Engineer", clearing: false }],
      confirmation_token: "profile-token",
      expires_at: "2099-01-01T00:00:00Z",
      effect: "Only selected work fields change."
    });
    vi.mocked(executeGoogleWorkspaceUserProfileUpdate).mockResolvedValue({
      target_google_id: "user-1",
      primary_email: user.primary_email,
      changed_fields: ["organizations"],
      outcome: "updated",
      message: "Updated."
    });
    const refresh = renderManagement();
    fireEvent.click(screen.getByRole("button", { name: "Edit profile" }));
    fireEvent.change(screen.getByLabelText("Job title"), { target: { value: "Senior Engineer" } });
    fireEvent.click(screen.getByRole("button", { name: "Review changes" }));
    expect(await screen.findByText(/Only selected work fields change/)).toBeVisible();
    expect(previewGoogleWorkspaceUserProfileUpdate).toHaveBeenCalledWith(
      "organization-1",
      "user-1",
      { job_title: "Senior Engineer" }
    );
    fireEvent.click(screen.getByRole("button", { name: "Confirm one update" }));
    await waitFor(() => expect(executeGoogleWorkspaceUserProfileUpdate).toHaveBeenCalledTimes(1));
    expect(refresh).toHaveBeenCalledWith("user-1");
  });

  it("sends explicit empty arrays when clearing visible work contacts", async () => {
    vi.mocked(previewGoogleWorkspaceUserProfileUpdate).mockResolvedValue({
      target_google_id: "user-1",
      primary_email: user.primary_email,
      changes: [{ field: "work_phones", current: ["+31 20"], proposed: [], clearing: true }],
      confirmation_token: "profile-token",
      expires_at: "2099-01-01T00:00:00Z",
      effect: "Work contacts only."
    });
    renderManagement();
    fireEvent.click(screen.getByRole("button", { name: "Edit profile" }));
    fireEvent.change(screen.getByLabelText("Work telephone numbers"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Review changes" }));
    await waitFor(() => expect(previewGoogleWorkspaceUserProfileUpdate).toHaveBeenCalledWith(
      "organization-1",
      "user-1",
      { work_phones: [] }
    ));
  });

  it("requires exact typed confirmation and refreshes by immutable ID after rename", async () => {
    vi.mocked(previewGoogleWorkspaceUserRename).mockResolvedValue({
      target_google_id: "user-1",
      current_primary_email: user.primary_email,
      new_primary_email: "casey.renamed@example.test",
      destination_domain: "example.test",
      domain_verified: true,
      collision_check: "no_directory_user_found",
      typed_confirmation: "casey.renamed@example.test",
      confirmation_token: "rename-token",
      expires_at: "2099-01-01T00:00:00Z",
      effect: "The sign-in address changes."
    });
    vi.mocked(executeGoogleWorkspaceUserRename).mockResolvedValue({
      target_google_id: "user-1",
      previous_primary_email: user.primary_email,
      primary_email: "casey.renamed@example.test",
      old_address_alias_observed: true,
      outcome: "renamed",
      message: "Renamed."
    });
    const refresh = renderManagement();
    fireEvent.click(screen.getByRole("button", { name: "Change primary email" }));
    fireEvent.change(screen.getByLabelText("New primary email"), { target: { value: "casey.renamed@example.test" } });
    fireEvent.click(screen.getByRole("button", { name: "Review rename" }));
    const confirm = await screen.findByRole("button", { name: "Confirm one rename" });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type casey\.renamed@example\.test/), {
      target: { value: "casey.renamed@example.test" }
    });
    expect(confirm).toBeEnabled();
    fireEvent.click(confirm);
    await waitFor(() => expect(executeGoogleWorkspaceUserRename).toHaveBeenCalledTimes(1));
    expect(refresh).toHaveBeenCalledWith("user-1");
  });

  it("hides mutation actions from unauthorized users", () => {
    render(
      <UserProfileManagement
        organizationId="organization-1"
        user={user}
        canMutate={false}
        onRefreshById={vi.fn()}
      />
    );
    expect(screen.queryByRole("button", { name: "Edit profile" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change primary email" })).not.toBeInTheDocument();
  });

  it("ignores a late preview after the tenant changes", async () => {
    let resolvePreview: ((value: Awaited<ReturnType<typeof previewGoogleWorkspaceUserRename>>) => void) | undefined;
    vi.mocked(previewGoogleWorkspaceUserRename).mockReturnValue(
      new Promise((resolve) => { resolvePreview = resolve; })
    );
    const { rerender } = render(
      <UserProfileManagement
        organizationId="organization-1"
        user={user}
        canMutate
        onRefreshById={vi.fn()}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Change primary email" }));
    fireEvent.change(screen.getByLabelText("New primary email"), {
      target: { value: "late@example.test" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Review rename" }));
    rerender(
      <UserProfileManagement
        organizationId="organization-2"
        user={user}
        canMutate
        onRefreshById={vi.fn()}
      />
    );
    resolvePreview?.({
      target_google_id: "user-1",
      current_primary_email: user.primary_email,
      new_primary_email: "late@example.test",
      destination_domain: "example.test",
      domain_verified: true,
      collision_check: "no_directory_user_found",
      typed_confirmation: "late@example.test",
      confirmation_token: "late-token",
      expires_at: "2099-01-01T00:00:00Z",
      effect: "Late result"
    });
    await waitFor(() => expect(screen.queryByText("Late result")).not.toBeInTheDocument());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
