import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  checkGoogleWorkspaceOrgUnitDelete,
  executeGoogleWorkspaceOrgUnitDelete,
  previewGoogleWorkspaceOrgUnitDelete,
  reauthenticateGoogleWorkspaceOrgUnitDelete,
  reconcileGoogleWorkspaceOrgUnitDelete,
  resolveGoogleWorkspaceOrgUnitDeleteUnknown
} from "../../api/client";
import type {
  GoogleWorkspaceOrgUnitDeleteCheck,
  GoogleWorkspaceOrgUnitDeletePreview,
  GoogleWorkspaceOrgUnitEmptinessCheck
} from "../../types";
import {
  ORGUNIT_DELETE_RESOLVE_ACKNOWLEDGEMENT,
  OrganizationalUnitDelete
} from "./OrganizationalUnitDelete";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    checkGoogleWorkspaceOrgUnitDelete: vi.fn(),
    executeGoogleWorkspaceOrgUnitDelete: vi.fn(),
    previewGoogleWorkspaceOrgUnitDelete: vi.fn(),
    reauthenticateGoogleWorkspaceOrgUnitDelete: vi.fn(),
    reconcileGoogleWorkspaceOrgUnitDelete: vi.fn(),
    resolveGoogleWorkspaceOrgUnitDeleteUnknown: vi.fn()
  };
});

const unit = { id: "id:03target", name: "QA-Delete", path: "/QA-Delete" };
const TYPED = "DELETE OU /QA-Delete";

function item(
  key: GoogleWorkspaceOrgUnitEmptinessCheck["key"],
  overrides: Partial<GoogleWorkspaceOrgUnitEmptinessCheck> = {}
): GoogleWorkspaceOrgUnitEmptinessCheck {
  return {
    key,
    status: "empty",
    count: 0,
    count_complete: true,
    unverifiable_reason: null,
    detail: "None.",
    ...overrides
  };
}

const EMPTY = [
  item("users"),
  item("child_org_units"),
  item("chromeos_devices"),
  item("admin_role_assignments")
];

function checkResult(
  checks = EMPTY,
  overrides: Partial<GoogleWorkspaceOrgUnitDeleteCheck> = {}
): GoogleWorkspaceOrgUnitDeleteCheck {
  const deletable = checks.every((check) => check.status === "empty");
  return {
    org_unit_id: unit.id,
    name: unit.name,
    path: unit.path,
    parent_org_unit_id: "id:00root",
    parent_path: "/",
    checks,
    deletable,
    blocking_code: deletable
      ? null
      : checks.some((check) => check.status === "not_empty")
        ? "google_orgunit_delete_not_empty"
        : "google_orgunit_delete_emptiness_unproven",
    typed_confirmation: TYPED,
    known_limitations: ["Mobile devices follow their user."],
    ...overrides
  };
}

function preview(): GoogleWorkspaceOrgUnitDeletePreview {
  return {
    org_unit_id: unit.id,
    name: unit.name,
    path: unit.path,
    parent_path: "/",
    checks: EMPTY,
    typed_confirmation: TYPED,
    confirmation_token: "confirmation-token-kept-only-in-memory-123456",
    expires_at: "2099-12-12T12:05:00Z",
    effect: "Delete the empty organizational unit /QA-Delete with one orgunits.delete request.",
    impact_warnings: ["Deleting an organizational unit cannot be undone."],
    known_limitations: []
  };
}

function renderDelete(overrides: Partial<ComponentProps<typeof OrganizationalUnitDelete>> = {}) {
  const props = { organizationId: "organization-1", unit, onDeleted: vi.fn(), ...overrides };
  return { ...render(<OrganizationalUnitDelete {...props} />), props };
}

async function checkAndOpen(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Check if empty" }));
  const deleteButton = await screen.findByRole("button", { name: /Delete organizational unit…/ });
  await waitFor(() => expect(deleteButton).toBeEnabled());
  await user.click(deleteButton);
  return screen.findByRole("dialog");
}

describe("OrganizationalUnitDelete", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(reauthenticateGoogleWorkspaceOrgUnitDelete).mockResolvedValue({
      reauthentication_token: "reauthentication-token-kept-only-in-memory",
      expires_at: "2099-12-12T12:05:00Z"
    });
  });

  it("keeps delete disabled until a check proves the unit empty", async () => {
    const user = userEvent.setup();
    vi.mocked(checkGoogleWorkspaceOrgUnitDelete).mockResolvedValue(checkResult());
    renderDelete();

    const deleteButton = screen.getByRole("button", { name: /Delete organizational unit…/ });
    expect(deleteButton).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Check if empty" }));

    await waitFor(() => expect(deleteButton).toBeEnabled());
    expect(checkGoogleWorkspaceOrgUnitDelete).toHaveBeenCalledWith(
      "organization-1",
      unit.id,
      expect.any(AbortSignal)
    );
    const list = screen.getByRole("list", { name: /Emptiness checks for \/QA-Delete/ });
    expect(within(list).getAllByText("Empty")).toHaveLength(4);
    expect(within(list).getByText("ChromeOS devices")).toBeInTheDocument();
  });

  it("shows every check's evidence and keeps delete disabled when one is not verifiable", async () => {
    const user = userEvent.setup();
    vi.mocked(checkGoogleWorkspaceOrgUnitDelete).mockResolvedValue(
      checkResult([
        item("users"),
        item("child_org_units", { status: "not_empty", count: 2, detail: "2 child organizational units." }),
        item("chromeos_devices", {
          status: "unverifiable",
          count: null,
          count_complete: false,
          unverifiable_reason: "delegation_rejected",
          detail: "Not verifiable. Authorize the device scope."
        }),
        item("admin_role_assignments")
      ])
    );
    renderDelete();
    await user.click(screen.getByRole("button", { name: "Check if empty" }));

    expect(await screen.findByText("Not verifiable")).toBeInTheDocument();
    expect(screen.getByText("Not empty")).toBeInTheDocument();
    expect(screen.getByText("Count: 2")).toBeInTheDocument();
    expect(screen.getByText("Count: not verifiable")).toBeInTheDocument();
    expect(
      screen.getByText("https://www.googleapis.com/auth/admin.directory.device.chromeos.readonly")
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Delete organizational unit…/ })).toBeDisabled();
    expect(screen.getByText(/This organizational unit is not empty/)).toBeInTheDocument();
  });

  it("reauthenticates, previews and deletes once after the exact typed confirmation", async () => {
    const user = userEvent.setup();
    vi.mocked(checkGoogleWorkspaceOrgUnitDelete).mockResolvedValue(checkResult());
    vi.mocked(previewGoogleWorkspaceOrgUnitDelete).mockResolvedValue(preview());
    vi.mocked(executeGoogleWorkspaceOrgUnitDelete).mockResolvedValue({
      org_unit_id: unit.id,
      path: unit.path,
      outcome: "deleted",
      message: "Google accepted the delete of the empty organizational unit /QA-Delete."
    });
    const { props } = renderDelete();
    const dialog = await checkAndOpen(user);

    await user.type(within(dialog).getByLabelText(/Your WGASuite password/), "fictional-password");
    await user.click(within(dialog).getByRole("button", { name: "Reauthenticate and review" }));

    expect(reauthenticateGoogleWorkspaceOrgUnitDelete).toHaveBeenCalledWith(
      "organization-1",
      { org_unit_id: unit.id, password: "fictional-password" },
      expect.any(AbortSignal)
    );
    expect(previewGoogleWorkspaceOrgUnitDelete).toHaveBeenCalledWith(
      "organization-1",
      { org_unit_id: unit.id, reauthentication_token: "reauthentication-token-kept-only-in-memory" },
      expect.any(AbortSignal)
    );
    const confirm = await screen.findByRole("button", { name: "Delete organizational unit once" });
    expect(confirm).toBeDisabled();
    await user.type(screen.getByLabelText(`Type “${TYPED}” to confirm`), "DELETE OU /qa-delete");
    expect(confirm).toBeDisabled();
    await user.clear(screen.getByLabelText(`Type “${TYPED}” to confirm`));
    await user.type(screen.getByLabelText(`Type “${TYPED}” to confirm`), TYPED);
    await user.click(confirm);

    await waitFor(() => expect(props.onDeleted).toHaveBeenCalledWith(
      "Google accepted the delete of the empty organizational unit /QA-Delete."
    ));
    expect(executeGoogleWorkspaceOrgUnitDelete).toHaveBeenCalledTimes(1);
    expect(executeGoogleWorkspaceOrgUnitDelete).toHaveBeenCalledWith(
      "organization-1",
      {
        confirmation_token: "confirmation-token-kept-only-in-memory-123456",
        typed_confirmation: TYPED
      },
      expect.any(AbortSignal)
    );
  });

  it("shows the server's fresh evidence when the preview is refused", async () => {
    const user = userEvent.setup();
    vi.mocked(checkGoogleWorkspaceOrgUnitDelete).mockResolvedValue(checkResult());
    vi.mocked(previewGoogleWorkspaceOrgUnitDelete).mockRejectedValue(
      new ApiError("blocked", 409, "google_orgunit_delete_not_empty", {
        detail: {
          code: "google_orgunit_delete_not_empty",
          checks: [
            item("users", { status: "not_empty", count: 1, detail: "1 user." }),
            item("child_org_units"),
            item("chromeos_devices"),
            item("admin_role_assignments")
          ]
        }
      })
    );
    renderDelete();
    const dialog = await checkAndOpen(user);
    await user.type(within(dialog).getByLabelText(/Your WGASuite password/), "fictional-password");
    await user.click(within(dialog).getByRole("button", { name: "Reauthenticate and review" }));

    expect(await within(dialog).findByText(/is not empty. Nothing was deleted/)).toBeInTheDocument();
    expect(within(dialog).getByText("1 user.")).toBeInTheDocument();
    expect(executeGoogleWorkspaceOrgUnitDelete).not.toHaveBeenCalled();
  });

  it("reconciles an unknown outcome read-only and resolves it with the acknowledgement", async () => {
    const user = userEvent.setup();
    vi.mocked(checkGoogleWorkspaceOrgUnitDelete).mockResolvedValue(checkResult());
    vi.mocked(previewGoogleWorkspaceOrgUnitDelete).mockResolvedValue(preview());
    vi.mocked(executeGoogleWorkspaceOrgUnitDelete).mockRejectedValue(
      new ApiError("timeout", 504, "google_timeout", {
        correlationId: "correlation-1",
        reconciliationAvailable: true
      })
    );
    const unknownResult = {
      status: "unknown" as const,
      org_unit_id: unit.id,
      path: unit.path,
      attempts: 4,
      correlation_id: "correlation-1",
      previous_status: "unknown" as const,
      resolved_by_original_actor: true,
      message: "No observation was possible."
    };
    vi.mocked(reconcileGoogleWorkspaceOrgUnitDelete).mockResolvedValue(unknownResult);
    vi.mocked(resolveGoogleWorkspaceOrgUnitDeleteUnknown).mockResolvedValue({
      ...unknownResult,
      status: "observed_deleted_unattributed",
      message: "Google no longer returns this organizational unit."
    });
    const { props } = renderDelete();
    const dialog = await checkAndOpen(user);
    await user.type(within(dialog).getByLabelText(/Your WGASuite password/), "fictional-password");
    await user.click(within(dialog).getByRole("button", { name: "Reauthenticate and review" }));
    await user.type(await screen.findByLabelText(`Type “${TYPED}” to confirm`), TYPED);
    await user.click(screen.getByRole("button", { name: "Delete organizational unit once" }));

    expect(await screen.findByText("Outcome remains unknown")).toBeInTheDocument();
    expect(screen.getByText("correlation-1")).toBeInTheDocument();
    const resolveButton = screen.getByRole("button", { name: "Check Google and resolve" });
    expect(resolveButton).toBeDisabled();
    await user.type(
      screen.getByLabelText(`Type “${ORGUNIT_DELETE_RESOLVE_ACKNOWLEDGEMENT}” to confirm`),
      ORGUNIT_DELETE_RESOLVE_ACKNOWLEDGEMENT
    );
    await user.click(resolveButton);

    await waitFor(() =>
      expect(props.onDeleted).toHaveBeenCalledWith("Google no longer returns this organizational unit.")
    );
    expect(executeGoogleWorkspaceOrgUnitDelete).toHaveBeenCalledTimes(1);
    expect(resolveGoogleWorkspaceOrgUnitDeleteUnknown).toHaveBeenCalledWith(
      "organization-1",
      "correlation-1",
      ORGUNIT_DELETE_RESOLVE_ACKNOWLEDGEMENT,
      expect.any(AbortSignal)
    );
  });

  it("maps a Google rejection to a structured, non-retrying message", async () => {
    const user = userEvent.setup();
    vi.mocked(checkGoogleWorkspaceOrgUnitDelete).mockResolvedValue(checkResult());
    vi.mocked(previewGoogleWorkspaceOrgUnitDelete).mockResolvedValue(preview());
    vi.mocked(executeGoogleWorkspaceOrgUnitDelete).mockRejectedValue(
      new ApiError("rejected", 409, "google_orgunit_delete_rejected")
    );
    renderDelete();
    const dialog = await checkAndOpen(user);
    await user.type(within(dialog).getByLabelText(/Your WGASuite password/), "fictional-password");
    await user.click(within(dialog).getByRole("button", { name: "Reauthenticate and review" }));
    await user.type(await screen.findByLabelText(`Type “${TYPED}” to confirm`), TYPED);
    await user.click(screen.getByRole("button", { name: "Delete organizational unit once" }));

    expect(await screen.findByText(/Google refused the delete/)).toBeInTheDocument();
    expect(executeGoogleWorkspaceOrgUnitDelete).toHaveBeenCalledTimes(1);
    expect(reconcileGoogleWorkspaceOrgUnitDelete).not.toHaveBeenCalled();
  });

  it("resets the evidence when another unit is selected", async () => {
    const user = userEvent.setup();
    vi.mocked(checkGoogleWorkspaceOrgUnitDelete).mockResolvedValue(checkResult());
    const { rerender, props } = renderDelete();
    await user.click(screen.getByRole("button", { name: "Check if empty" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Delete organizational unit…/ })).toBeEnabled()
    );
    rerender(
      <OrganizationalUnitDelete
        {...props}
        unit={{ id: "id:07other", name: "Other", path: "/Other" }}
      />
    );
    expect(screen.getByRole("button", { name: /Delete organizational unit…/ })).toBeDisabled();
    expect(screen.queryByText("Empty")).not.toBeInTheDocument();
  });
});
