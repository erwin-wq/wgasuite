import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  executeGoogleWorkspaceGroupCreate,
  executeGoogleWorkspaceGroupUpdate,
  getGoogleWorkspaceGroupChangeDomains,
  previewGoogleWorkspaceGroupCreate,
  previewGoogleWorkspaceGroupUpdate,
  reauthenticateGoogleWorkspaceGroupCreate,
  reconcileGoogleWorkspaceGroupChange,
  resolveUnknownGoogleWorkspaceGroupChange
} from "../../api/client";
import type {
  GoogleWorkspaceGroup,
  GoogleWorkspaceGroupChangeReconciliationResult,
  GoogleWorkspaceGroupCreatePreview,
  GoogleWorkspaceGroupUpdatePreview
} from "../../types";
import { GroupCreate } from "./GroupCreate";
import { GroupDetailsEdit } from "./GroupDetailsEdit";
import { groupChangeError } from "./groupChangeErrors";

vi.mock("../../api/client", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../api/client")>();
  return {
    ...original,
    executeGoogleWorkspaceGroupCreate: vi.fn(),
    executeGoogleWorkspaceGroupUpdate: vi.fn(),
    getGoogleWorkspaceGroupChangeDomains: vi.fn(),
    previewGoogleWorkspaceGroupCreate: vi.fn(),
    previewGoogleWorkspaceGroupUpdate: vi.fn(),
    reauthenticateGoogleWorkspaceGroupCreate: vi.fn(),
    reconcileGoogleWorkspaceGroupChange: vi.fn(),
    resolveUnknownGoogleWorkspaceGroupChange: vi.fn()
  };
});

const group: GoogleWorkspaceGroup = {
  id: "group-1",
  primary_email: "team@example.test",
  name: "Team",
  description: "Old description",
  aliases: [],
  non_editable_aliases: [],
  direct_members_count: 2,
  membership_mutable: true,
  restriction_reason: null
};

const createPreview: GoogleWorkspaceGroupCreatePreview = {
  operation: "group_create",
  email: "projects@example.test",
  name: "Projects",
  description: "Synthetic group",
  typed_confirmation: "CREATE GROUP projects@example.test",
  confirmation_token: "fictional-group-create-token",
  expires_at: "2099-01-01T00:00:00Z",
  effect: "Google creates one new, empty group.",
  checks: ["No user, user alias, group or group alias uses the address."]
};

const updatePreview: GoogleWorkspaceGroupUpdatePreview = {
  operation: "group_update",
  group_google_id: "group-1",
  primary_email: "team@example.test",
  before_name: "Team",
  before_description: "Old description",
  after_name: "Team renamed",
  after_description: "Old description",
  changed_fields: ["name"],
  confirmation_token: "fictional-group-update-token",
  expires_at: "2099-01-01T00:00:00Z",
  effect: "Only the group's display name and/or description change."
};

function unknownResult(
  operation: "group_create" | "group_update",
  status: GoogleWorkspaceGroupChangeReconciliationResult["status"] = "unknown"
): GoogleWorkspaceGroupChangeReconciliationResult {
  return {
    operation,
    status,
    group_google_id: null,
    primary_email: "projects@example.test",
    attempts: 2,
    correlation_id: "11111111-2222-4333-8444-555555555555",
    previous_status: "unknown",
    resolved_by_original_actor: true,
    message: status === "unknown" ? "The approved group state was not verified." : "Google does not show the approved group state."
  };
}

async function fillCreateForm() {
  vi.mocked(getGoogleWorkspaceGroupChangeDomains).mockResolvedValue({
    eligible_domains: ["example.test", "second.test"]
  });
  fireEvent.click(screen.getByRole("button", { name: "Create group" }));
  await waitFor(() => expect(screen.getByLabelText(/Verified domain/)).toBeEnabled());
  fireEvent.change(screen.getByLabelText(/Group address/), { target: { value: "Projects" } });
  fireEvent.change(screen.getByLabelText(/Group name/), { target: { value: " Projects " } });
  fireEvent.change(screen.getByLabelText(/Description/), { target: { value: "Synthetic group" } });
  fireEvent.change(screen.getByLabelText(/Your WGASuite password/), { target: { value: "fictional-password" } });
}

describe("GroupCreate", () => {
  beforeEach(() => vi.clearAllMocks());

  it("is hidden for non-administrators", () => {
    render(<GroupCreate organizationId="org-1" canMutate={false} onOpenGroup={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Create group" })).not.toBeInTheDocument();
  });

  it("reauthenticates, previews and creates exactly one group after typed confirmation", async () => {
    vi.mocked(reauthenticateGoogleWorkspaceGroupCreate).mockResolvedValue({
      reauthentication_token: "fictional-reauth-token",
      expires_at: "2099-01-01T00:00:00Z"
    });
    vi.mocked(previewGoogleWorkspaceGroupCreate).mockResolvedValue(createPreview);
    vi.mocked(executeGoogleWorkspaceGroupCreate).mockResolvedValue({
      operation: "group_create",
      group_google_id: "group-new",
      primary_email: "projects@example.test",
      name: "Projects",
      description: "Synthetic group",
      outcome: "created",
      message: "The group was created."
    });
    const onOpenGroup = vi.fn();
    render(<GroupCreate organizationId="org-1" canMutate onOpenGroup={onOpenGroup} />);
    await fillCreateForm();
    fireEvent.click(screen.getByRole("button", { name: "Review creation" }));

    expect(await screen.findByText(/Google creates one new, empty group/)).toBeVisible();
    expect(reauthenticateGoogleWorkspaceGroupCreate).toHaveBeenCalledWith("org-1", {
      email: "projects@example.test",
      name: "Projects",
      description: "Synthetic group",
      password: "fictional-password"
    });
    expect(previewGoogleWorkspaceGroupCreate).toHaveBeenCalledWith("org-1", {
      email: "projects@example.test",
      name: "Projects",
      description: "Synthetic group",
      reauthentication_token: "fictional-reauth-token"
    });
    const confirm = screen.getByRole("button", { name: "Create one group" });
    expect(confirm).toBeDisabled();
    const typed = screen.getByLabelText(/Type CREATE GROUP projects@example\.test/);
    fireEvent.change(typed, { target: { value: "projects@example.test" } });
    expect(confirm).toBeDisabled();
    fireEvent.change(typed, { target: { value: "CREATE GROUP projects@example.test" } });
    fireEvent.click(confirm);
    fireEvent.click(confirm);

    expect(await screen.findByText("The group was created.")).toBeVisible();
    expect(executeGoogleWorkspaceGroupCreate).toHaveBeenCalledTimes(1);
    expect(executeGoogleWorkspaceGroupCreate).toHaveBeenCalledWith("org-1", {
      email: "projects@example.test",
      name: "Projects",
      description: "Synthetic group",
      confirmation_token: "fictional-group-create-token",
      typed_confirmation: "CREATE GROUP projects@example.test"
    });
    fireEvent.click(screen.getByRole("button", { name: "Open projects@example.test" }));
    expect(onOpenGroup).toHaveBeenCalledWith("projects@example.test");
  });

  it("rejects an invalid local part before any request", async () => {
    render(<GroupCreate organizationId="org-1" canMutate onOpenGroup={vi.fn()} />);
    await fillCreateForm();
    fireEvent.change(screen.getByLabelText(/Group address/), { target: { value: "bad..name" } });
    expect(screen.getByRole("button", { name: "Review creation" })).toBeDisabled();
    expect(screen.getByText(/single periods/)).toBeVisible();
    expect(reauthenticateGoogleWorkspaceGroupCreate).not.toHaveBeenCalled();
  });

  it("shows a refused password without preparing a preview", async () => {
    vi.mocked(reauthenticateGoogleWorkspaceGroupCreate).mockRejectedValue(
      new ApiError("Failed.", 401, "group_change_reauthentication_failed")
    );
    render(<GroupCreate organizationId="org-1" canMutate onOpenGroup={vi.fn()} />);
    await fillCreateForm();
    fireEvent.click(screen.getByRole("button", { name: "Review creation" }));
    expect(await screen.findByText(/password was not accepted/)).toBeVisible();
    expect(previewGoogleWorkspaceGroupCreate).not.toHaveBeenCalled();
    expect(screen.getByLabelText(/Your WGASuite password/)).toHaveValue("");
  });

  it("reconciles an ambiguous creation once and offers resolve-unknown", async () => {
    vi.mocked(reauthenticateGoogleWorkspaceGroupCreate).mockResolvedValue({
      reauthentication_token: "fictional-reauth-token",
      expires_at: "2099-01-01T00:00:00Z"
    });
    vi.mocked(previewGoogleWorkspaceGroupCreate).mockResolvedValue(createPreview);
    vi.mocked(executeGoogleWorkspaceGroupCreate).mockRejectedValue(
      new ApiError("Timed out.", 504, "google_timeout", {
        correlationId: "11111111-2222-4333-8444-555555555555",
        reconciliationAvailable: true
      })
    );
    vi.mocked(reconcileGoogleWorkspaceGroupChange).mockResolvedValue(unknownResult("group_create"));
    vi.mocked(resolveUnknownGoogleWorkspaceGroupChange).mockResolvedValue(
      unknownResult("group_create", "observed_not_applied")
    );
    render(<GroupCreate organizationId="org-1" canMutate onOpenGroup={vi.fn()} />);
    await fillCreateForm();
    fireEvent.click(screen.getByRole("button", { name: "Review creation" }));
    fireEvent.change(await screen.findByLabelText(/Type CREATE GROUP/), {
      target: { value: "CREATE GROUP projects@example.test" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Create one group" }));

    expect(await screen.findByText(/The approved group state was not verified/)).toBeVisible();
    expect(reconcileGoogleWorkspaceGroupChange).toHaveBeenCalledWith("org-1", "fictional-group-create-token");
    expect(executeGoogleWorkspaceGroupCreate).toHaveBeenCalledTimes(1);
    const heading = screen.getByRole("heading", { name: /Resolve the unknown group creation/ });
    expect(heading).toBeVisible();
    const resolve = screen.getByRole("button", { name: "Check Google and resolve" });
    expect(resolve).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type “RESOLVE UNKNOWN”/), { target: { value: "RESOLVE UNKNOWN" } });
    fireEvent.click(resolve);
    expect(await screen.findByText(/Google does not show the approved group state/)).toBeVisible();
    expect(resolveUnknownGoogleWorkspaceGroupChange).toHaveBeenCalledWith(
      "org-1",
      "11111111-2222-4333-8444-555555555555",
      expect.any(AbortSignal)
    );
  });
});

describe("GroupDetailsEdit", () => {
  beforeEach(() => vi.clearAllMocks());

  it("previews a before/after diff and updates only after acknowledgement", async () => {
    vi.mocked(previewGoogleWorkspaceGroupUpdate).mockResolvedValue(updatePreview);
    vi.mocked(executeGoogleWorkspaceGroupUpdate).mockResolvedValue({
      operation: "group_update",
      group_google_id: "group-1",
      primary_email: "team@example.test",
      name: "Team renamed",
      description: "Old description",
      outcome: "updated",
      message: "The group's details were updated."
    });
    const onUpdated = vi.fn().mockResolvedValue(undefined);
    render(<GroupDetailsEdit organizationId="org-1" group={group} canMutate onUpdated={onUpdated} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit details" }));
    fireEvent.change(screen.getByLabelText(/Group name/), { target: { value: "Team renamed" } });
    const review = screen.getByRole("button", { name: "Review changes" });
    expect(review).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(review);

    expect(await screen.findByRole("table")).toBeVisible();
    expect(previewGoogleWorkspaceGroupUpdate).toHaveBeenCalledWith("org-1", {
      group_google_id: "group-1",
      name: "Team renamed",
      description: null,
      impact_acknowledged: true
    });
    expect(screen.getByRole("rowheader", { name: "Name (changed)" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Confirm update" }));
    await waitFor(() => expect(onUpdated).toHaveBeenCalledTimes(1));
    expect(executeGoogleWorkspaceGroupUpdate).toHaveBeenCalledWith("org-1", {
      group_google_id: "group-1",
      name: "Team renamed",
      description: null,
      impact_acknowledged: true,
      confirmation_token: "fictional-group-update-token"
    });
    expect(screen.getByText("The group's details were updated.")).toBeVisible();
  });

  it("refuses to clear the description and no-op edits", () => {
    render(<GroupDetailsEdit organizationId="org-1" group={group} canMutate onUpdated={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit details" }));
    fireEvent.click(screen.getByRole("checkbox"));
    const review = screen.getByRole("button", { name: "Review changes" });
    expect(review).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/^Description/), { target: { value: "   " } });
    expect(review).toBeDisabled();
    expect(screen.getByText(/Clearing the description is not supported/)).toBeVisible();
  });

  it("reports a changed group and keeps the dialog open for another review", async () => {
    vi.mocked(previewGoogleWorkspaceGroupUpdate).mockRejectedValue(
      new ApiError("Changed.", 409, "group_change_state_changed")
    );
    render(<GroupDetailsEdit organizationId="org-1" group={group} canMutate onUpdated={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit details" }));
    fireEvent.change(screen.getByLabelText(/Group name/), { target: { value: "Team renamed" } });
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Review changes" }));
    expect(await screen.findByText(/Nothing was sent to Google/)).toBeVisible();
    expect(executeGoogleWorkspaceGroupUpdate).not.toHaveBeenCalled();
  });

  it("reconciles an ambiguous update and shows the resolution panel", async () => {
    vi.mocked(previewGoogleWorkspaceGroupUpdate).mockResolvedValue(updatePreview);
    vi.mocked(executeGoogleWorkspaceGroupUpdate).mockRejectedValue(
      new ApiError("Unavailable.", 503, "google_service_unavailable", {
        correlationId: "11111111-2222-4333-8444-555555555555",
        reconciliationAvailable: true
      })
    );
    vi.mocked(reconcileGoogleWorkspaceGroupChange).mockRejectedValue(new ApiError("No.", 502, "google_api_error"));
    const onUpdated = vi.fn().mockResolvedValue(undefined);
    render(<GroupDetailsEdit organizationId="org-1" group={group} canMutate onUpdated={onUpdated} />);
    fireEvent.click(screen.getByRole("button", { name: "Edit details" }));
    fireEvent.change(screen.getByLabelText(/Group name/), { target: { value: "Team renamed" } });
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: "Review changes" }));
    fireEvent.click(await screen.findByRole("button", { name: "Confirm update" }));
    expect(await screen.findByText(/The outcome remains unknown and was not resubmitted/)).toBeVisible();
    expect(screen.getByRole("heading", { name: /Resolve the unknown group update/ })).toBeVisible();
    expect(screen.getByRole("button", { name: "Edit details" })).toBeDisabled();
    expect(onUpdated).toHaveBeenCalledTimes(1);
  });

  it("is read-only for non-administrators", () => {
    render(<GroupDetailsEdit organizationId="org-1" group={group} canMutate={false} onUpdated={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Edit details" })).not.toBeInTheDocument();
    expect(screen.getByText(/Only customer administrators can change group details/)).toBeVisible();
  });
});

describe("groupChangeError", () => {
  it("explains that an absent new group cannot be closed too early", () => {
    const message = groupChangeError(new ApiError("Too early.", 409, "group_change_resolution_too_early"));
    expect(message).toMatch(/at least 10 minutes/);
    expect(message).toMatch(/address stays reserved/);
  });
});
