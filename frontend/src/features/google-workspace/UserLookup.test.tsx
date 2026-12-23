import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  getGoogleWorkspaceUserById,
  lookupGoogleWorkspaceUser,
  resolveUnknownGoogleWorkspaceUserChange
} from "../../api/client";
import type { ConnectorConfig, GoogleWorkspaceUser } from "../../types";
import { UserLookup } from "./UserLookup";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    getGoogleWorkspaceUserById: vi.fn(),
    lookupGoogleWorkspaceUser: vi.fn(),
    resolveUnknownGoogleWorkspaceUserChange: vi.fn()
  };
});

vi.mock("./MailboxDelegates", () => ({
  MailboxDelegates: ({ owner }: { owner: GoogleWorkspaceUser }) => (
    <div data-testid="mailbox-delegates">Delegates for {owner.primary_email}</div>
  )
}));

vi.mock("./UserGroupMemberships", () => ({
  UserGroupMemberships: ({ user }: { user: GoogleWorkspaceUser }) => (
    <div data-testid="user-group-memberships">Groups for {user.primary_email}</div>
  )
}));

vi.mock("./UserDeletion", () => ({
  UserDeletion: ({ onDeleted }: { onDeleted: (message: string) => void }) => (
    <button type="button" onClick={() => onDeleted("Google accepted the deletion request.")}>
      Simulate accepted deletion
    </button>
  )
}));

const connectedConfig: ConnectorConfig = {
  id: "connector-1",
  organization_id: "organization-1",
  connector_type: "google_workspace",
  auth_method: "service_account_domain_wide_delegation",
  status: "connected",
  display_name: "Google Workspace",
  primary_domain: "primary.example",
  admin_subject_email: "admin@primary.example",
  credential_provider: "managed_file",
  credentials_configured: true,
  service_account_email: "scanner@project.iam.gserviceaccount.com",
  service_account_client_id: "123456789012345678901",
  notes: null,
  created_at: "2026-10-10T08:00:00Z",
  updated_at: "2026-10-10T08:00:00Z",
  last_tested_at: "2026-10-10T08:01:00Z",
  last_error_code: null,
  last_error: null
};

const aliasResult: GoogleWorkspaceUser = {
  id: "google-user-123",
  full_name: "Example Person",
  primary_email: "person@primary.example",
  aliases: ["person.alias@primary.example", "person@secondary.example"],
  non_editable_aliases: ["person@legacy.example"],
  suspended: false,
  archived: false,
  org_unit_path: "/Engineering",
  is_mailbox_setup: true,
  is_super_admin: false,
  is_delegated_admin: true,
  is_guest_user: false,
  creation_time: "2020-01-02T03:04:05Z",
  last_login_time: "2026-10-12T08:30:00Z",
  matched_by: "alias",
  profile: {
    first_name: { status: "available", value: "Example" },
    last_name: { status: "available", value: "Person" },
    display_name: { status: "available", value: "Example P." },
    employee_id: { status: "unsupported", value: null },
    department: { status: "available", value: "Engineering" },
    job_title: { status: "available", value: "Platform Engineer" },
    manager: { status: "available", value: "manager@primary.example" },
    organization_name: { status: "available", value: "WGASuite" },
    organization_location: { status: "available", value: "Amsterdam" },
    work_phones: {
      status: "available",
      items: [{ value: "+31 20 000 0000", type: "work", primary: true }]
    },
    work_emails: {
      status: "available",
      items: [{ value: "person.work@primary.example", type: "work", primary: false }]
    },
    recovery_email: { status: "withheld", value: null },
    recovery_phone: { status: "withheld", value: null },
    password_change_required: { status: "available", value: false }
  }
};

function renderLookup(overrides = {}) {
  const props = {
    organizationId: "organization-1",
    organizationName: "Primary Workspace",
    connectorConfig: connectedConfig,
    canSearch: true,
    canManageDelegates: true,
    onOpenGroup: vi.fn(),
    ...overrides
  };
  return { ...render(<UserLookup {...props} />), props };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

describe("UserLookup", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("does not search automatically and identifies missing organization context", () => {
    renderLookup({ organizationId: "", organizationName: null, connectorConfig: null });

    expect(screen.getByText("Select an organization before searching.")).toBeVisible();
    expect(lookupGoogleWorkspaceUser).not.toHaveBeenCalled();
  });

  it("opens an existing user detail from a canonical directory selection", async () => {
    vi.mocked(lookupGoogleWorkspaceUser).mockResolvedValue(aliasResult);

    renderLookup({ initialEmail: "Person@Primary.Example" });

    expect(lookupGoogleWorkspaceUser).toHaveBeenCalledWith(
      "organization-1",
      "person@primary.example",
      expect.any(AbortSignal)
    );
    expect(await screen.findByRole("heading", { name: "Example Person" })).toBeVisible();
    expect(screen.getByTestId("mailbox-delegates")).toHaveTextContent(
      "Delegates for person@primary.example"
    );
  });

  it("distinguishes permission and connector readiness states", () => {
    const { rerender } = renderLookup({ canSearch: false });
    expect(screen.getByText(/Administrator access is required/)).toBeVisible();

    rerender(
      <UserLookup
        organizationId="organization-1"
        organizationName="Primary Workspace"
        connectorConfig={{ ...connectedConfig, status: "configured" }}
        canSearch
        canManageDelegates
        onOpenGroup={vi.fn()}
      />
    );
    expect(screen.getByText(/successfully test Google Workspace/)).toBeVisible();
  });

  it("validates the email address without making a request", async () => {
    const user = userEvent.setup();
    renderLookup();

    await user.type(screen.getByLabelText("Primary email or user alias"), "not-an-email");
    await user.click(screen.getByRole("button", { name: "Look up user" }));

    expect(screen.getByRole("alert")).toHaveTextContent("Enter a valid full email address.");
    expect(lookupGoogleWorkspaceUser).not.toHaveBeenCalled();
  });

  it("submits with Enter, shows loading, and renders an alias match", async () => {
    const pending = deferred<GoogleWorkspaceUser>();
    vi.mocked(lookupGoogleWorkspaceUser).mockReturnValue(pending.promise);
    const user = userEvent.setup();
    renderLookup();

    const input = screen.getByLabelText("Primary email or user alias");
    await user.type(input, "Person.Alias@Primary.Example{enter}");

    expect(screen.getByRole("button", { name: "Searching" })).toBeDisabled();
    expect(lookupGoogleWorkspaceUser).toHaveBeenCalledWith(
      "organization-1",
      "person.alias@primary.example",
      expect.any(AbortSignal)
    );
    pending.resolve(aliasResult);

    expect(await screen.findByRole("heading", { name: "Example Person" })).toBeVisible();
    expect(screen.getAllByText("person@primary.example")[0]).toBeVisible();
    expect(screen.getByText("Matched editable alias")).toBeVisible();
    expect(screen.getByText("person@secondary.example")).toBeVisible();
    expect(screen.getByText("person@legacy.example")).toBeVisible();
    expect(screen.getByText("Active")).toBeVisible();
    expect(screen.getAllByText("/Engineering")[0]).toBeVisible();
    expect(screen.getByText("Gmail mailbox set up")).toBeVisible();
    expect(screen.getByRole("heading", { name: "Example Person" })).toHaveFocus();
    expect(screen.getByText("User found: Example Person.")).toHaveAttribute("aria-live", "polite");
  });

  it("keeps protected actions permission-aware", async () => {
    const standardUser = { ...aliasResult, is_delegated_admin: false };
    vi.mocked(lookupGoogleWorkspaceUser).mockResolvedValue(standardUser);
    const interaction = userEvent.setup();
    const view = renderLookup({ canManageDelegates: false });

    await interaction.type(screen.getByLabelText("Primary email or user alias"), standardUser.primary_email);
    await interaction.click(screen.getByRole("button", { name: "Look up user" }));

    expect(await screen.findByRole("heading", { name: "Example Person" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Suspend user" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Move to Organizational Unit" })).not.toBeInTheDocument();
    expect(screen.getAllByText("Customer administrator access is required.")).toHaveLength(2);

    view.rerender(
      <UserLookup
        organizationId="organization-1"
        organizationName="Primary Workspace"
        connectorConfig={connectedConfig}
        canSearch
        canManageDelegates
        initialEmail={standardUser.primary_email}
        onOpenGroup={vi.fn()}
      />
    );
    expect(await screen.findByRole("button", { name: "Suspend user" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Move to Organizational Unit" })).toBeVisible();
  });

  it("preserves lookup state across theme and density changes without exposing the email in the URL", async () => {
    vi.mocked(lookupGoogleWorkspaceUser).mockResolvedValue(aliasResult);
    const interaction = userEvent.setup();
    renderLookup();

    await interaction.type(screen.getByLabelText("Primary email or user alias"), aliasResult.primary_email);
    await interaction.click(screen.getByRole("button", { name: "Look up user" }));
    expect(await screen.findByRole("heading", { name: "Example Person" })).toBeVisible();

    document.documentElement.dataset.theme = "graphite-copper";
    document.documentElement.dataset.density = "compact";

    expect(screen.getByLabelText("Primary email or user alias")).toHaveValue(aliasResult.primary_email);
    expect(screen.getByRole("heading", { name: "Example Person" })).toBeVisible();
    expect(window.location.href).not.toContain(encodeURIComponent(aliasResult.primary_email));
    expect(document.querySelector(`a[href*="${aliasResult.primary_email}"]`)).not.toBeInTheDocument();

    delete document.documentElement.dataset.theme;
    delete document.documentElement.dataset.density;
  });

  it("renders suspended, archived, empty alias, and unknown mailbox states", async () => {
    vi.mocked(lookupGoogleWorkspaceUser).mockResolvedValue({
      ...aliasResult,
      aliases: [],
      non_editable_aliases: [],
      suspended: true,
      archived: true,
      org_unit_path: null,
      is_mailbox_setup: null,
      matched_by: "primary_email"
    });
    const user = userEvent.setup();
    renderLookup();

    await user.type(screen.getByLabelText("Primary email or user alias"), "person@primary.example");
    await user.click(screen.getByRole("button", { name: "Look up user" }));

    expect(await screen.findByText("Suspended")).toBeVisible();
    expect(screen.getByText("Matched primary email")).toBeVisible();
    expect(screen.getByText("No editable aliases")).toBeVisible();
    expect(screen.getByText("No non-editable aliases")).toBeVisible();
    expect(screen.getByText("Mailbox setup unknown")).toBeVisible();
  });

  it("renders the practical profile while keeping recovery data withheld", async () => {
    vi.mocked(lookupGoogleWorkspaceUser).mockResolvedValue(aliasResult);
    const user = userEvent.setup();
    renderLookup();

    await user.type(
      screen.getByLabelText("Primary email or user alias"),
      aliasResult.primary_email
    );
    await user.click(screen.getByRole("button", { name: "Look up user" }));

    expect(await screen.findByRole("heading", { name: "Work profile" })).toBeVisible();
    expect(screen.getByText("Platform Engineer")).toBeVisible();
    expect(screen.getByText("manager@primary.example")).toBeVisible();
    expect(screen.getByText("+31 20 000 0000")).toBeVisible();
    expect(screen.getByText("person.work@primary.example")).toBeVisible();
    expect(screen.getAllByText("Withheld by privacy policy")).toHaveLength(2);
    expect(
      screen.getByText("Personal and recovery contact values are not requested from Google.")
    ).toBeVisible();
    expect(screen.queryByText(/private recovery/i)).not.toBeInTheDocument();
  });

  it.each([
    [new ApiError("safe not found", 404, "google_user_not_found"), /No Directory user/],
    [new ApiError("safe permission", 403, "missing_scope_or_permission"), /Google denied/],
    [new ApiError("safe rate", 429, "google_rate_limited"), /rate-limited/],
    [new ApiError("safe outage", 503, "google_service_unavailable"), /temporarily unavailable/],
    [new ApiError("safe config", 409, "connector_not_configured"), /connector is not ready/],
    [new Error("network detail"), /Check your connection/]
  ])("shows a useful sanitized failure for %s", async (failure, expectedMessage) => {
    vi.mocked(lookupGoogleWorkspaceUser).mockRejectedValue(failure);
    const user = userEvent.setup();
    renderLookup();

    await user.type(screen.getByLabelText("Primary email or user alias"), "person@example.net");
    await user.click(screen.getByRole("button", { name: "Look up user" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(expectedMessage);
    expect(screen.queryByLabelText("Google Workspace user result")).not.toBeInTheDocument();
  });

  it("clears the query, result, and error state", async () => {
    vi.mocked(lookupGoogleWorkspaceUser).mockResolvedValue(aliasResult);
    const user = userEvent.setup();
    renderLookup();

    const input = screen.getByLabelText("Primary email or user alias");
    await user.type(input, "person.alias@primary.example");
    await user.click(screen.getByRole("button", { name: "Look up user" }));
    expect(await screen.findByText("Matched editable alias")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Clear" }));

    expect(input).toHaveValue("");
    expect(screen.queryByText("Matched editable alias")).not.toBeInTheDocument();
  });

  it("clears the deletion-accepted notice on Clear and on an invalid address", async () => {
    vi.mocked(lookupGoogleWorkspaceUser).mockResolvedValue(aliasResult);
    const user = userEvent.setup();
    renderLookup();
    const input = screen.getByLabelText("Primary email or user alias");

    async function deleteFoundUser() {
      await user.type(input, "person@primary.example");
      await user.click(screen.getByRole("button", { name: "Look up user" }));
      await user.click(await screen.findByRole("button", { name: "Simulate accepted deletion" }));
      expect(screen.getByText("Deletion accepted")).toBeVisible();
    }

    await deleteFoundUser();
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByText("Deletion accepted")).not.toBeInTheDocument();

    await deleteFoundUser();
    await user.type(input, "not-an-email");
    await user.click(screen.getByRole("button", { name: "Look up user" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Enter a valid full email address.");
    expect(screen.queryByText("Deletion accepted")).not.toBeInTheDocument();
  });

  it("discards stale results after an organization switch or newer search", async () => {
    const first = deferred<GoogleWorkspaceUser>();
    const second = deferred<GoogleWorkspaceUser>();
    vi.mocked(lookupGoogleWorkspaceUser)
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const user = userEvent.setup();
    const { rerender } = renderLookup();

    await user.type(
      screen.getByLabelText("Primary email or user alias"),
      "person.alias@primary.example"
    );
    await user.click(screen.getByRole("button", { name: "Look up user" }));

    rerender(
      <UserLookup
        organizationId="organization-2"
        organizationName="Secondary Workspace"
        connectorConfig={{ ...connectedConfig, organization_id: "organization-2" }}
        canSearch
        canManageDelegates
        onOpenGroup={vi.fn()}
      />
    );
    const newInput = screen.getByLabelText("Primary email or user alias");
    expect(newInput).toHaveValue("");
    await user.type(newInput, "second@secondary.example");
    await user.click(screen.getByRole("button", { name: "Look up user" }));

    second.resolve({
      ...aliasResult,
      full_name: "Second Tenant User",
      primary_email: "second@secondary.example",
      matched_by: "primary_email"
    });
    expect(await screen.findByRole("heading", { name: "Second Tenant User" })).toBeVisible();

    first.resolve(aliasResult);
    await waitFor(() =>
      expect(screen.queryByRole("heading", { name: "Example Person" })).not.toBeInTheDocument()
    );
    expect(screen.getByRole("heading", { name: "Second Tenant User" })).toBeVisible();
  });

  it("discards an older request after clear and a newer search", async () => {
    const first = deferred<GoogleWorkspaceUser>();
    const second = deferred<GoogleWorkspaceUser>();
    vi.mocked(lookupGoogleWorkspaceUser)
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const user = userEvent.setup();
    renderLookup();

    let input = screen.getByLabelText("Primary email or user alias");
    await user.type(input, "first@primary.example");
    await user.click(screen.getByRole("button", { name: "Look up user" }));
    await user.click(screen.getByRole("button", { name: "Clear" }));
    input = screen.getByLabelText("Primary email or user alias");
    await user.type(input, "second@primary.example");
    await user.click(screen.getByRole("button", { name: "Look up user" }));

    second.resolve({
      ...aliasResult,
      full_name: "Newest Search Result",
      primary_email: "second@primary.example",
      matched_by: "primary_email"
    });
    expect(await screen.findByRole("heading", { name: "Newest Search Result" })).toBeVisible();

    first.resolve({ ...aliasResult, full_name: "Stale Search Result" });
    await waitFor(() =>
      expect(screen.queryByRole("heading", { name: "Stale Search Result" })).not.toBeInTheDocument()
    );
    expect(screen.getByRole("heading", { name: "Newest Search Result" })).toBeVisible();
  });

  const EARLIER_CORRELATION = "11111111-2222-4333-8444-888888888888";

  async function resolveEarlier(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("button", { name: "Resolve an earlier unknown user change" }));
    const submit = screen.getByRole("button", { name: "Check Google and resolve" });
    await user.type(screen.getByLabelText(/Type “ACKNOWLEDGE UNKNOWN”/), "ACKNOWLEDGE UNKNOWN");
    await user.type(screen.getByLabelText("Correlation ID"), "not-a-reference");
    expect(submit).toBeDisabled();
    await user.clear(screen.getByLabelText("Correlation ID"));
    await user.type(screen.getByLabelText("Correlation ID"), EARLIER_CORRELATION);
    await user.click(submit);
  }

  function resolution(overrides = {}) {
    return {
      correlation_id: EARLIER_CORRELATION,
      operation: "suspend" as const,
      target_google_id: aliasResult.id,
      target_primary_email: aliasResult.primary_email,
      status: "observed_unattributed" as const,
      observed_state: "requested_state" as const,
      previous_status: "unknown" as const,
      resolved_by_original_actor: false,
      message: "Google shows the requested status.",
      ...overrides
    };
  }

  it("resolves an earlier unknown change without a found user", async () => {
    vi.mocked(resolveUnknownGoogleWorkspaceUserChange).mockResolvedValue(
      resolution({ status: "observed_not_applied", observed_state: "user_absent", message: "The user is gone." })
    );
    const user = userEvent.setup();
    renderLookup();
    await resolveEarlier(user);

    expect(await screen.findByText("The user is gone.")).toBeVisible();
    expect(resolveUnknownGoogleWorkspaceUserChange).toHaveBeenCalledWith(
      "organization-1", EARLIER_CORRELATION, expect.any(AbortSignal)
    );
    expect(getGoogleWorkspaceUserById).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("Correlation ID")).not.toBeInTheDocument();
  });

  it("re-reads the shown user after resolving and keeps the outcome visible", async () => {
    vi.mocked(lookupGoogleWorkspaceUser).mockResolvedValue(aliasResult);
    vi.mocked(getGoogleWorkspaceUserById).mockResolvedValue({ ...aliasResult, suspended: true });
    vi.mocked(resolveUnknownGoogleWorkspaceUserChange).mockResolvedValue(resolution());
    const user = userEvent.setup();
    renderLookup();
    await user.type(screen.getByLabelText("Primary email or user alias"), "person@primary.example{enter}");
    await screen.findByRole("heading", { name: "Example Person" });
    await resolveEarlier(user);

    expect(await screen.findByText("Suspended")).toBeVisible();
    expect(screen.getByText("Google shows the requested status.")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByText("Google shows the requested status.")).not.toBeInTheDocument();
  });

  it("hides the resolution from operators who cannot change users", () => {
    renderLookup({ canManageDelegates: false });
    expect(
      screen.queryByRole("button", { name: "Resolve an earlier unknown user change" })
    ).not.toBeInTheDocument();
  });
});
