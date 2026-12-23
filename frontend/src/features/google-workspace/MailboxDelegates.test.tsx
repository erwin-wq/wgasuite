import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  executeGmailDelegateChange,
  listGmailDelegates,
  previewGmailDelegateChange,
  reconcileGmailDelegateChange
} from "../../api/client";
import type {
  GmailDelegateChangePreview,
  GmailDelegateList,
  GmailDelegateReconciliationResult,
  GoogleWorkspaceUser
} from "../../types";
import { MailboxDelegates } from "./MailboxDelegates";

vi.mock("../../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/client")>();
  return {
    ...actual,
    listGmailDelegates: vi.fn(),
    previewGmailDelegateChange: vi.fn(),
    executeGmailDelegateChange: vi.fn(),
    reconcileGmailDelegateChange: vi.fn()
  };
});

const owner: GoogleWorkspaceUser = {
  id: "owner-id",
  full_name: "Mailbox Owner",
  primary_email: "owner@primary.example",
  aliases: ["owner.alias@primary.example"],
  non_editable_aliases: [],
  suspended: false,
  archived: false,
  org_unit_path: "/People",
  is_mailbox_setup: true,
  is_super_admin: false,
  is_delegated_admin: false,
  is_guest_user: false,
  creation_time: "2020-01-02T03:04:05Z",
  last_login_time: "2026-10-12T08:30:00Z",
  matched_by: "primary_email"
};

const populatedList: GmailDelegateList = {
  owner_primary_email: owner.primary_email,
  delegates: [
    { primary_email: "delegate@primary.example", verification_status: "accepted" }
  ]
};

const createPreview: GmailDelegateChangePreview = {
  operation: "create",
  owner_primary_email: owner.primary_email,
  delegate_primary_email: "canonical@primary.example",
  confirmation_token: "confirmation-token-create-1234567890",
  expires_at: "2026-10-10T20:05:00Z",
  effect:
    "The delegate will be able to read, send, and delete messages in the mailbox. Google may take approximately one minute to make access usable."
};

const verifiedReconciliation: GmailDelegateReconciliationResult = {
  operation: "create",
  owner_primary_email: owner.primary_email,
  delegate_primary_email: createPreview.delegate_primary_email,
  status: "verified",
  observed_state: "accepted",
  attempts: 2,
  correlation_id: "00000000-0000-4000-8000-000000000001",
  message:
    "The requested delegate state is now visible in Google. This verifies the current state but does not prove which request caused it."
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function renderDelegates(overrides = {}) {
  return render(
    <MailboxDelegates
      organizationId="organization-1"
      owner={owner}
      canMutate
      {...overrides}
    />
  );
}

describe("MailboxDelegates", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    delete document.documentElement.dataset.theme;
    delete document.documentElement.dataset.density;
    vi.mocked(listGmailDelegates).mockResolvedValue(populatedList);
  });

  it("loads and refreshes delegates for the canonical mailbox owner", async () => {
    const user = userEvent.setup();
    renderDelegates();

    expect(await screen.findByText("delegate@primary.example")).toBeVisible();
    expect(screen.getByRole("table", { name: `Gmail delegates for ${owner.primary_email}` })).toBeVisible();
    expect(screen.getByText("Accepted")).toBeVisible();
    expect(listGmailDelegates).toHaveBeenCalledWith(
      "organization-1",
      "owner@primary.example",
      expect.any(AbortSignal)
    );

    await user.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(listGmailDelegates).toHaveBeenCalledTimes(2));
  });

  it("renders an empty delegate collection as a valid state", async () => {
    vi.mocked(listGmailDelegates).mockResolvedValue({
      owner_primary_email: owner.primary_email,
      delegates: []
    });
    renderDelegates();

    expect(await screen.findByText("No delegates")).toBeVisible();
    expect(screen.getByText("This mailbox has no delegated users.")).toBeVisible();
  });

  it("validates an alias, previews the canonical identity, confirms, and refreshes", async () => {
    vi.mocked(previewGmailDelegateChange).mockResolvedValue(createPreview);
    vi.mocked(executeGmailDelegateChange).mockResolvedValue({
      operation: "create",
      owner_primary_email: owner.primary_email,
      delegate_primary_email: "canonical@primary.example",
      outcome: "created",
      message: "Mailbox delegate added. Google may take approximately one minute."
    });
    const user = userEvent.setup();
    renderDelegates();
    await screen.findByText("delegate@primary.example");

    await user.type(
      screen.getByLabelText("Delegate primary email or alias"),
      "Alias@Primary.Example"
    );
    await user.click(screen.getByRole("button", { name: "Review delegate" }));

    expect(previewGmailDelegateChange).toHaveBeenCalledWith(
      "organization-1",
      "create",
      owner.primary_email,
      "alias@primary.example",
      expect.any(AbortSignal)
    );
    const dialog = await screen.findByRole("dialog", { name: "Grant mailbox access?" });
    expect(dialog).toHaveTextContent(owner.primary_email);
    expect(dialog).toHaveTextContent("canonical@primary.example");
    expect(dialog).toHaveTextContent("read, send, and delete messages");

    await user.click(screen.getByRole("button", { name: "Grant access" }));
    expect(executeGmailDelegateChange).toHaveBeenCalledWith(
      "organization-1",
      "create",
      createPreview.confirmation_token
    );
    expect(await screen.findByText(/Mailbox delegate added/)).toBeVisible();
    await waitFor(() => expect(listGmailDelegates).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("requires deliberate confirmation before removing a delegate", async () => {
    const removePreview: GmailDelegateChangePreview = {
      ...createPreview,
      operation: "remove",
      delegate_primary_email: "delegate@primary.example",
      confirmation_token: "confirmation-token-remove-1234567890",
      effect: "The delegate's access to read, send, and delete mailbox messages will be revoked."
    };
    vi.mocked(previewGmailDelegateChange).mockResolvedValue(removePreview);
    vi.mocked(executeGmailDelegateChange).mockResolvedValue({
      operation: "remove",
      owner_primary_email: owner.primary_email,
      delegate_primary_email: "delegate@primary.example",
      outcome: "removed",
      message: "Mailbox delegate removed."
    });
    const user = userEvent.setup();
    renderDelegates();
    await screen.findByText("delegate@primary.example");

    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(executeGmailDelegateChange).not.toHaveBeenCalled();
    const dialog = await screen.findByRole("dialog", { name: "Revoke mailbox access?" });
    expect(dialog).toHaveTextContent("delegate@primary.example");
    expect(dialog).toHaveTextContent("will be revoked");

    await user.click(screen.getByRole("button", { name: "Revoke access" }));
    expect(executeGmailDelegateChange).toHaveBeenCalledWith(
      "organization-1",
      "remove",
      removePreview.confirmation_token
    );
  });

  it("traps confirmation focus and restores it to the invoking action", async () => {
    vi.mocked(previewGmailDelegateChange).mockResolvedValue(createPreview);
    const user = userEvent.setup();
    renderDelegates();
    await screen.findByText("delegate@primary.example");
    const input = screen.getByLabelText("Delegate primary email or alias");
    await user.type(input, "canonical@primary.example");
    const review = screen.getByRole("button", { name: "Review delegate" });
    await user.click(review);

    const dialog = await screen.findByRole("dialog", { name: "Grant mailbox access?" });
    expect(screen.getByRole("button", { name: "Close dialog" })).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(dialog).not.toBeInTheDocument();
    expect(review).toHaveFocus();
  });

  it("preserves a delegate draft across theme and density changes", async () => {
    const user = userEvent.setup();
    renderDelegates();
    await screen.findByText("delegate@primary.example");
    const input = screen.getByLabelText("Delegate primary email or alias");
    await user.type(input, "draft@primary.example");
    document.documentElement.dataset.theme = "cobalt-ice";
    document.documentElement.dataset.density = "compact";
    expect(input).toHaveValue("draft@primary.example");
  });

  it("disables every write control for a read-only viewer", async () => {
    renderDelegates({ canMutate: false });

    expect(await screen.findByText("delegate@primary.example")).toBeVisible();
    expect(screen.getByRole("button", { name: "Remove" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Review delegate" })).toBeDisabled();
    expect(screen.getByLabelText("Delegate primary email or alias")).toBeDisabled();
    expect(screen.getByText(/Administrator access is required/)).toBeVisible();
  });

  it.each([
    [
      new ApiError("private upstream", 403, "gmail_scope_missing"),
      /Gmail delegation access is not authorized/
    ],
    [
      new ApiError("private upstream", 409, "gmail_api_unavailable"),
      /Gmail API is not enabled/
    ],
    [
      new ApiError("private upstream", 429, "google_rate_limited"),
      /rate-limited/
    ]
  ])("renders a safe configuration or rate-limit error", async (failure, expected) => {
    vi.mocked(listGmailDelegates).mockRejectedValue(failure);
    renderDelegates();

    expect(await screen.findByRole("alert")).toHaveTextContent(expected);
    expect(screen.queryByText("private upstream")).not.toBeInTheDocument();
  });

  it("does not submit an invalid delegate email", async () => {
    const user = userEvent.setup();
    renderDelegates();
    await screen.findByText("delegate@primary.example");

    await user.type(screen.getByLabelText("Delegate primary email or alias"), "invalid");
    await user.click(screen.getByRole("button", { name: "Review delegate" }));

    expect(screen.getByText("Enter a valid full email address.")).toBeVisible();
    expect(previewGmailDelegateChange).not.toHaveBeenCalled();
  });

  it("discards a stale delegate list after an organization switch", async () => {
    const first = deferred<GmailDelegateList>();
    vi.mocked(listGmailDelegates)
      .mockReturnValueOnce(first.promise)
      .mockResolvedValueOnce({
        owner_primary_email: "second@secondary.example",
        delegates: [
          { primary_email: "new@secondary.example", verification_status: "accepted" }
        ]
      });
    const { rerender } = renderDelegates();

    rerender(
      <MailboxDelegates
        organizationId="organization-2"
        owner={{ ...owner, id: "owner-2", primary_email: "second@secondary.example" }}
        canMutate
      />
    );

    expect(await screen.findByText("new@secondary.example")).toBeVisible();
    first.resolve(populatedList);
    await waitFor(() =>
      expect(screen.queryByText("delegate@primary.example")).not.toBeInTheDocument()
    );
    expect(screen.getByText("new@secondary.example")).toBeVisible();
  });

  it("automatically reconciles a timed-out create without resubmitting it", async () => {
    const pendingMutation = deferred<never>();
    vi.mocked(previewGmailDelegateChange).mockResolvedValue(createPreview);
    vi.mocked(executeGmailDelegateChange).mockReturnValue(pendingMutation.promise);
    vi.mocked(reconcileGmailDelegateChange).mockResolvedValue(verifiedReconciliation);
    const user = userEvent.setup();
    renderDelegates();
    await screen.findByText("delegate@primary.example");

    await user.type(
      screen.getByLabelText("Delegate primary email or alias"),
      "canonical@primary.example"
    );
    await user.click(screen.getByRole("button", { name: "Review delegate" }));
    const confirm = await screen.findByRole("button", { name: "Grant access" });
    await user.click(confirm);
    expect(confirm).toBeDisabled();
    await user.click(confirm);
    expect(executeGmailDelegateChange).toHaveBeenCalledTimes(1);

    pendingMutation.reject(
      new ApiError("private timeout", 504, "google_timeout", {
        correlationId: verifiedReconciliation.correlation_id,
        reconciliationAvailable: true
      })
    );
    expect(await screen.findByText(/requested delegate state is now visible/)).toBeVisible();
    expect(reconcileGmailDelegateChange).toHaveBeenCalledWith(
      "organization-1",
      "create",
      createPreview.confirmation_token,
      expect.any(AbortSignal)
    );
    expect(executeGmailDelegateChange).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "Check status" })).not.toBeInTheDocument();
    expect(screen.queryByText("private timeout")).not.toBeInTheDocument();
  });

  it("keeps an unknown create visible and allows read-only status checks", async () => {
    vi.mocked(previewGmailDelegateChange).mockResolvedValue(createPreview);
    vi.mocked(executeGmailDelegateChange).mockRejectedValue(
      new ApiError("private timeout", 504, "google_timeout", {
        correlationId: "00000000-0000-4000-8000-000000000002",
        reconciliationAvailable: true
      })
    );
    vi.mocked(reconcileGmailDelegateChange).mockResolvedValue({
      ...verifiedReconciliation,
      status: "unknown",
      observed_state: "not_observed",
      message:
        "Google still does not show the requested final state. The mutation outcome remains unknown; the original change was not resubmitted."
    });
    const user = userEvent.setup();
    renderDelegates();
    await screen.findByText("delegate@primary.example");

    await user.type(
      screen.getByLabelText("Delegate primary email or alias"),
      "canonical@primary.example"
    );
    await user.click(screen.getByRole("button", { name: "Review delegate" }));
    await user.click(await screen.findByRole("button", { name: "Grant access" }));

    expect(await screen.findByText("Outcome unknown")).toBeVisible();
    expect(screen.getByText(/never repeats the change/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Review delegate" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Check status" }));
    await waitFor(() => expect(reconcileGmailDelegateChange).toHaveBeenCalledTimes(2));
    expect(executeGmailDelegateChange).toHaveBeenCalledTimes(1);
  });

  it("reconciles a timed-out delete when the delegate is absent", async () => {
    const removePreview: GmailDelegateChangePreview = {
      ...createPreview,
      operation: "remove",
      delegate_primary_email: "delegate@primary.example",
      confirmation_token: "confirmation-token-remove-timeout-12345"
    };
    vi.mocked(previewGmailDelegateChange).mockResolvedValue(removePreview);
    vi.mocked(executeGmailDelegateChange).mockRejectedValue(
      new ApiError("private timeout", 504, "google_timeout", {
        reconciliationAvailable: true
      })
    );
    vi.mocked(reconcileGmailDelegateChange).mockResolvedValue({
      ...verifiedReconciliation,
      operation: "remove",
      delegate_primary_email: "delegate@primary.example",
      observed_state: "absent"
    });
    const user = userEvent.setup();
    renderDelegates();
    await screen.findByText("delegate@primary.example");

    await user.click(screen.getByRole("button", { name: "Remove" }));
    await user.click(await screen.findByRole("button", { name: "Revoke access" }));

    expect(await screen.findByText(/requested delegate state is now visible/)).toBeVisible();
    expect(reconcileGmailDelegateChange).toHaveBeenCalledWith(
      "organization-1",
      "remove",
      removePreview.confirmation_token,
      expect.any(AbortSignal)
    );
    expect(executeGmailDelegateChange).toHaveBeenCalledTimes(1);
  });

  it("does not offer reconciliation for a definitive mutation failure", async () => {
    vi.mocked(previewGmailDelegateChange).mockResolvedValue(createPreview);
    vi.mocked(executeGmailDelegateChange).mockRejectedValue(
      new ApiError("private rejection", 403, "gmail_scope_missing")
    );
    const user = userEvent.setup();
    renderDelegates();
    await screen.findByText("delegate@primary.example");

    await user.type(
      screen.getByLabelText("Delegate primary email or alias"),
      "canonical@primary.example"
    );
    await user.click(screen.getByRole("button", { name: "Review delegate" }));
    await user.click(await screen.findByRole("button", { name: "Grant access" }));

    expect(await screen.findByText(/Gmail delegation access is not authorized/)).toBeVisible();
    expect(reconcileGmailDelegateChange).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Check status" })).not.toBeInTheDocument();
  });

  it("discards stale reconciliation after an organization and owner switch", async () => {
    const reconciliation = deferred<GmailDelegateReconciliationResult>();
    vi.mocked(previewGmailDelegateChange).mockResolvedValue(createPreview);
    vi.mocked(executeGmailDelegateChange).mockRejectedValue(
      new ApiError("private timeout", 504, "google_timeout", {
        reconciliationAvailable: true
      })
    );
    vi.mocked(reconcileGmailDelegateChange).mockReturnValue(reconciliation.promise);
    vi.mocked(listGmailDelegates)
      .mockResolvedValueOnce(populatedList)
      .mockResolvedValueOnce({
        owner_primary_email: "second@secondary.example",
        delegates: []
      });
    const user = userEvent.setup();
    const { rerender } = renderDelegates();
    await screen.findByText("delegate@primary.example");
    await user.type(
      screen.getByLabelText("Delegate primary email or alias"),
      "canonical@primary.example"
    );
    await user.click(screen.getByRole("button", { name: "Review delegate" }));
    await user.click(await screen.findByRole("button", { name: "Grant access" }));
    expect(await screen.findByText(/Checking the current state/)).toBeVisible();

    rerender(
      <MailboxDelegates
        organizationId="organization-2"
        owner={{ ...owner, id: "owner-2", primary_email: "second@secondary.example" }}
        canMutate
      />
    );
    expect(await screen.findByText("No delegates")).toBeVisible();
    reconciliation.resolve(verifiedReconciliation);

    await waitFor(() =>
      expect(screen.queryByText(/requested delegate state is now visible/)).not.toBeInTheDocument()
    );
    expect(screen.queryByText("Outcome unknown")).not.toBeInTheDocument();
    expect(executeGmailDelegateChange).toHaveBeenCalledTimes(1);
  });
});

describe("MailboxDelegates in the offboarding assistant", () => {
  const removePreview: GmailDelegateChangePreview = {
    ...createPreview,
    operation: "remove",
    delegate_primary_email: "delegate@primary.example"
  };
  const ambiguous = new ApiError("private timeout", 504, "google_timeout", {
    reconciliationAvailable: true
  });

  beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(listGmailDelegates).mockResolvedValue(populatedList);
    vi.mocked(previewGmailDelegateChange).mockResolvedValue(removePreview);
  });

  async function revoke(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    await user.click(await screen.findByRole("button", { name: "Revoke access" }));
  }

  it("hides the add form with removeOnly and keeps removal available", async () => {
    renderDelegates({ removeOnly: true });
    expect(await screen.findByRole("button", { name: "Remove" })).toBeEnabled();
    expect(screen.queryByText("Grant mailbox access")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Delegate primary email or alias")).not.toBeInTheDocument();
  });

  it("reports one confirmed removal once, and not its preview or cancel", async () => {
    vi.mocked(executeGmailDelegateChange).mockResolvedValue({
      operation: "remove",
      owner_primary_email: owner.primary_email,
      delegate_primary_email: removePreview.delegate_primary_email,
      message: "Access was revoked."
    } as Awaited<ReturnType<typeof executeGmailDelegateChange>>);
    const onChanged = vi.fn();
    const user = userEvent.setup();
    const { rerender } = renderDelegates({ onChanged, removeOnly: true });
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    await user.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(onChanged).not.toHaveBeenCalled();

    await revoke(user);
    expect(await screen.findByText("Access was revoked.")).toBeVisible();
    expect(onChanged).toHaveBeenCalledTimes(1);

    rerender(
      <MailboxDelegates organizationId="organization-1" owner={{ ...owner }} canMutate removeOnly />
    );
    expect(screen.getByText("Access was revoked.")).toBeVisible();
  });

  it("does not report a definitive failure", async () => {
    vi.mocked(executeGmailDelegateChange).mockRejectedValue(
      new ApiError("private", 409, "gmail_delegate_not_found")
    );
    const onChanged = vi.fn();
    renderDelegates({ onChanged });
    await revoke(userEvent.setup());
    expect(await screen.findByText(/no longer exists/)).toBeVisible();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it("keeps an unknown removal through a failed refresh and an equal owner, then reports it once", async () => {
    vi.mocked(executeGmailDelegateChange).mockRejectedValue(ambiguous);
    vi.mocked(reconcileGmailDelegateChange).mockResolvedValueOnce({
      ...verifiedReconciliation,
      operation: "remove",
      status: "unknown",
      message: "Not observed yet."
    });
    const onChanged = vi.fn();
    const user = userEvent.setup();
    const { rerender } = renderDelegates({ onChanged });
    await revoke(user);
    expect(await screen.findByText("Not observed yet.")).toBeVisible();
    expect(onChanged).not.toHaveBeenCalled();

    vi.mocked(listGmailDelegates).mockRejectedValueOnce(
      new ApiError("private", 429, "google_rate_limited")
    );
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByRole("button", { name: "Try again" })).toBeVisible();
    rerender(
      <MailboxDelegates
        organizationId="organization-1"
        owner={{ ...owner }}
        canMutate
        onChanged={onChanged}
      />
    );
    expect(screen.getByText("Outcome unknown")).toBeVisible();

    const check = deferred<GmailDelegateReconciliationResult>();
    vi.mocked(reconcileGmailDelegateChange).mockReturnValueOnce(check.promise);
    await user.click(screen.getByRole("button", { name: "Check status" }));
    // A list read would abort the running check and leave the unknown outcome stuck.
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    check.resolve({ ...verifiedReconciliation, operation: "remove", message: "Now absent." });

    expect(await screen.findByText("Now absent.")).toBeVisible();
    expect(screen.queryByText("Outcome unknown")).not.toBeInTheDocument();
    expect(executeGmailDelegateChange).toHaveBeenCalledTimes(1);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("does not report a change that finishes after unmounting", async () => {
    const pending = deferred<Awaited<ReturnType<typeof executeGmailDelegateChange>>>();
    vi.mocked(executeGmailDelegateChange).mockReturnValue(pending.promise);
    const onChanged = vi.fn();
    const { unmount } = renderDelegates({ onChanged });
    await revoke(userEvent.setup());
    unmount();
    pending.resolve({ message: "Late." } as Awaited<ReturnType<typeof executeGmailDelegateChange>>);
    await pending.promise;
    await Promise.resolve();
    expect(onChanged).not.toHaveBeenCalled();
    expect(listGmailDelegates).toHaveBeenCalledTimes(1);
  });

  it.each(["gmail_reconciliation_expired", "gmail_reconciliation_not_available", "gmail_confirmation_invalid"])(
    "offers a way out only once the token can no longer be checked (%s)",
    async (code) => {
      vi.mocked(executeGmailDelegateChange).mockRejectedValue(ambiguous);
      vi.mocked(reconcileGmailDelegateChange)
        .mockRejectedValueOnce(new ApiError("private", 409, "gmail_user_ineligible"))
        .mockRejectedValueOnce(new ApiError("private", 409, code));
      const onChanged = vi.fn();
      const user = userEvent.setup();
      renderDelegates({ onChanged });
      await revoke(user);

      const check = await screen.findByRole("button", { name: "Check status" });
      expect(screen.queryByRole("button", { name: /Stop checking/ })).not.toBeInTheDocument();
      await user.click(check);
      const stop = await screen.findByRole("button", { name: "Stop checking and refresh" });
      expect(screen.queryByRole("button", { name: "Check status" })).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Remove" })).toBeDisabled();
      await user.click(stop);

      expect(screen.getByText(/The change was never confirmed/)).toBeVisible();
      expect(screen.queryByText("Outcome unknown")).not.toBeInTheDocument();
      expect(await screen.findByRole("button", { name: "Remove" })).toBeEnabled();
      expect(listGmailDelegates).toHaveBeenCalledTimes(2);
      expect(executeGmailDelegateChange).toHaveBeenCalledTimes(1);
      expect(onChanged).not.toHaveBeenCalled();
    }
  );

  const renamed = { ...owner, primary_email: "renamed@primary.example" };
  const lastReadAddress = () => vi.mocked(listGmailDelegates).mock.lastCall?.[1];

  it("keeps an unknown change when the same owner gets another address", async () => {
    vi.mocked(executeGmailDelegateChange).mockRejectedValue(ambiguous);
    vi.mocked(reconcileGmailDelegateChange).mockResolvedValue({
      ...verifiedReconciliation,
      operation: "remove",
      status: "unknown",
      message: "Not observed yet."
    });
    const { rerender } = renderDelegates();
    await revoke(userEvent.setup());
    expect(await screen.findByText("Not observed yet.")).toBeVisible();

    rerender(<MailboxDelegates organizationId="organization-1" owner={renamed} canMutate />);
    expect(await screen.findByRole("button", { name: "Remove" })).toBeDisabled();
    expect(lastReadAddress()).toBe(renamed.primary_email);
    expect(screen.getByText("Outcome unknown")).toBeVisible();
    expect(screen.getByText("Not observed yet.")).toBeVisible();

    rerender(
      <MailboxDelegates organizationId="organization-1" owner={{ ...renamed, id: "owner-2" }} canMutate />
    );
    expect(screen.queryByText("Outcome unknown")).not.toBeInTheDocument();
  });

  it("drops a review that was made for the previous address", async () => {
    const user = userEvent.setup();
    const { rerender } = renderDelegates();
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    expect(await screen.findByRole("dialog")).toBeVisible();
    rerender(<MailboxDelegates organizationId="organization-1" owner={renamed} canMutate />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    const late = deferred<GmailDelegateChangePreview>();
    vi.mocked(previewGmailDelegateChange).mockReturnValueOnce(late.promise);
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    expect(vi.mocked(previewGmailDelegateChange).mock.lastCall?.[2]).toBe(renamed.primary_email);
    rerender(<MailboxDelegates organizationId="organization-1" owner={owner} canMutate />);
    late.resolve(removePreview);
    await waitFor(() => expect(screen.getByRole("button", { name: "Remove" })).toBeEnabled());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(executeGmailDelegateChange).not.toHaveBeenCalled();
  });

  it("reads the current address after a change that was running during the rename", async () => {
    const pending = deferred<Awaited<ReturnType<typeof executeGmailDelegateChange>>>();
    vi.mocked(executeGmailDelegateChange).mockReturnValue(pending.promise);
    const onChanged = vi.fn();
    const { rerender } = renderDelegates({ onChanged });
    await revoke(userEvent.setup());
    rerender(
      <MailboxDelegates organizationId="organization-1" owner={renamed} canMutate onChanged={onChanged} />
    );
    pending.resolve({ message: "Access was revoked." } as Awaited<
      ReturnType<typeof executeGmailDelegateChange>
    >);
    expect(await screen.findByText("Access was revoked.")).toBeVisible();
    expect(listGmailDelegates).toHaveBeenCalledTimes(3);
    expect(lastReadAddress()).toBe(renamed.primary_email);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });
});
