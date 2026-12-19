import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  executeGoogleWorkspaceGroupAlias,
  getGoogleWorkspaceGroupAliasInventory,
  previewGoogleWorkspaceGroupAlias,
  reconcileGoogleWorkspaceGroupAlias,
  resolveUnknownGoogleWorkspaceGroupAlias
} from "../../api/client";
import type {
  GoogleWorkspaceGroup,
  GoogleWorkspaceGroupAliasInventory,
  GoogleWorkspaceGroupAliasPreview
} from "../../types";
import { GroupAliasManagement } from "./GroupAliasManagement";

vi.mock("../../api/client", async (loadOriginal) => {
  const original = await loadOriginal<typeof import("../../api/client")>();
  return {
    ...original,
    executeGoogleWorkspaceGroupAlias: vi.fn(),
    getGoogleWorkspaceGroupAliasInventory: vi.fn(),
    previewGoogleWorkspaceGroupAlias: vi.fn(),
    reconcileGoogleWorkspaceGroupAlias: vi.fn(),
    resolveUnknownGoogleWorkspaceGroupAlias: vi.fn()
  };
});

const group: GoogleWorkspaceGroup = {
  id: "group-1",
  primary_email: "team@example.test",
  name: "Team",
  description: null,
  aliases: ["sales@example.test"],
  non_editable_aliases: ["team@domain-alias.test"],
  direct_members_count: 2,
  membership_mutable: true,
  restriction_reason: null
};

const inventory: GoogleWorkspaceGroupAliasInventory = {
  group_google_id: "group-1",
  primary_email: "team@example.test",
  name: "Team",
  editable_aliases: ["sales@example.test"],
  non_editable_aliases: ["team@domain-alias.test"],
  eligible_domains: ["example.test", "secondary.test"],
  alias_limit: 30,
  inventory_status: "available"
};

function addPreview(alias: string): GoogleWorkspaceGroupAliasPreview {
  return {
    operation: "group_alias_add",
    group_google_id: "group-1",
    primary_email: group.primary_email,
    alias,
    editable_alias_count: 1,
    alias_limit: 30,
    typed_confirmation: alias,
    confirmation_token: "fictional-group-alias-token",
    expires_at: "2099-01-01T00:00:00Z",
    effect: "Google will deliver mail for this alias to the group."
  };
}

function renderPanel(onAliasesChanged = vi.fn().mockResolvedValue(undefined)) {
  vi.mocked(getGoogleWorkspaceGroupAliasInventory).mockResolvedValue(inventory);
  const view = render(
    <GroupAliasManagement
      organizationId="organization-1"
      group={group}
      canMutate
      onAliasesChanged={onAliasesChanged}
    />
  );
  return { onAliasesChanged, ...view };
}

async function reviewAdd(localPart: string, domain = "example.test") {
  fireEvent.click(await screen.findByRole("button", { name: "Add group alias" }));
  fireEvent.change(screen.getByLabelText("Alias local part"), { target: { value: localPart } });
  fireEvent.change(screen.getByLabelText("Verified Workspace domain"), { target: { value: domain } });
  fireEvent.click(screen.getByRole("button", { name: "Review add" }));
}

describe("GroupAliasManagement", () => {
  beforeEach(() => vi.clearAllMocks());

  it("loads the authoritative inventory by immutable group ID", async () => {
    renderPanel();
    expect(await screen.findByText("1 of 30 editable group aliases used")).toBeVisible();
    expect(getGoogleWorkspaceGroupAliasInventory).toHaveBeenCalledWith(
      "organization-1",
      "group-1",
      expect.any(AbortSignal)
    );
    expect(screen.getByText("team@example.test")).toBeVisible();
    expect(screen.getByRole("button", { name: "Remove group alias sales@example.test" })).toBeVisible();
    expect(screen.getByText("team@domain-alias.test")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Remove group alias team@domain-alias/ })).not.toBeInTheDocument();
  });

  it("adds one alias only after exact typed confirmation and refreshes the group", async () => {
    vi.mocked(previewGoogleWorkspaceGroupAlias).mockResolvedValue(addPreview("support@secondary.test"));
    vi.mocked(executeGoogleWorkspaceGroupAlias).mockResolvedValue({
      operation: "group_alias_add",
      group_google_id: "group-1",
      primary_email: group.primary_email,
      alias: "support@secondary.test",
      outcome: "added",
      message: "The editable group alias was added."
    });
    const { onAliasesChanged } = renderPanel();
    await reviewAdd("Support", "secondary.test");
    expect(await screen.findByText(/Google will deliver mail for this alias/)).toBeVisible();
    expect(previewGoogleWorkspaceGroupAlias).toHaveBeenCalledWith(
      "organization-1",
      "add",
      "group-1",
      "support@secondary.test"
    );
    const confirm = screen.getByRole("button", { name: "Confirm one add" });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type support@secondary\.test/), {
      target: { value: "support@secondary.tes" }
    });
    expect(confirm).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type support@secondary\.test/), {
      target: { value: "support@secondary.test" }
    });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await waitFor(() => expect(onAliasesChanged).toHaveBeenCalledTimes(1));
    expect(executeGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1);
    expect(executeGoogleWorkspaceGroupAlias).toHaveBeenCalledWith(
      "organization-1",
      "add",
      "fictional-group-alias-token",
      "support@secondary.test",
      "support@secondary.test"
    );
    expect(await screen.findByText("The editable group alias was added.")).toBeVisible();
  });

  it("removes only the selected editable alias after preview", async () => {
    vi.mocked(previewGoogleWorkspaceGroupAlias).mockResolvedValue({
      ...addPreview("sales@example.test"),
      operation: "group_alias_remove",
      effect: "Removing this alias can stop mail delivery to the group."
    });
    renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Remove group alias sales@example.test" }));
    expect(screen.getByRole("dialog", { name: "Remove group alias" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Review remove" }));
    expect(await screen.findByText(/Removing this alias can stop mail delivery/)).toBeVisible();
    expect(previewGoogleWorkspaceGroupAlias).toHaveBeenCalledWith(
      "organization-1",
      "remove",
      "group-1",
      "sales@example.test"
    );
    expect(screen.getByRole("button", { name: "Confirm one remove" })).toBeDisabled();
    expect(executeGoogleWorkspaceGroupAlias).not.toHaveBeenCalled();
  });

  it("explains stale previews without retrying the write", async () => {
    vi.mocked(previewGoogleWorkspaceGroupAlias).mockResolvedValue(addPreview("late@example.test"));
    vi.mocked(executeGoogleWorkspaceGroupAlias).mockRejectedValue(
      new ApiError("Changed.", 409, "google_group_alias_state_changed")
    );
    const { onAliasesChanged } = renderPanel();
    await reviewAdd("late");
    fireEvent.change(await screen.findByLabelText(/Type late@example\.test/), {
      target: { value: "late@example.test" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm one add" }));
    expect(
      await screen.findByText(
        "The group, its aliases, the connection or the protected preview changed. Refresh and review again."
      )
    ).toBeVisible();
    expect(executeGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1);
    expect(reconcileGoogleWorkspaceGroupAlias).not.toHaveBeenCalled();
    expect(onAliasesChanged).not.toHaveBeenCalled();
  });

  it("reconciles an ambiguous outcome read-only instead of resubmitting", async () => {
    vi.mocked(previewGoogleWorkspaceGroupAlias).mockResolvedValue(addPreview("uncertain@example.test"));
    vi.mocked(executeGoogleWorkspaceGroupAlias).mockRejectedValue(
      new ApiError("Timed out.", 504, "google_timeout", {
        correlationId: "correlation-1",
        reconciliationAvailable: true
      })
    );
    vi.mocked(reconcileGoogleWorkspaceGroupAlias).mockResolvedValue({
      operation: "group_alias_add",
      status: "unknown",
      group_google_id: "group-1",
      alias: "uncertain@example.test",
      alias_present: null,
      attempts: 4,
      correlation_id: "correlation-1",
      message: "The approved group alias state was not verified. Do not retry automatically."
    });
    renderPanel();
    await reviewAdd("uncertain");
    fireEvent.change(await screen.findByLabelText(/Type uncertain@example\.test/), {
      target: { value: "uncertain@example.test" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm one add" }));
    expect(
      await screen.findByText(/The approved group alias state was not verified\. Do not retry automatically\./)
    ).toBeVisible();
    expect(reconcileGoogleWorkspaceGroupAlias).toHaveBeenCalledWith(
      "organization-1",
      "fictional-group-alias-token",
      "uncertain@example.test"
    );
    expect(executeGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1);
  });

  function ambiguousExecute(alias: string) {
    vi.mocked(previewGoogleWorkspaceGroupAlias).mockResolvedValue(addPreview(alias));
    vi.mocked(executeGoogleWorkspaceGroupAlias).mockRejectedValue(
      new ApiError("Timed out.", 504, "google_timeout", {
        correlationId: "correlation-1",
        reconciliationAvailable: true
      })
    );
  }

  function reconciliation(status: "observed_unattributed" | "observed_not_applied" | "unknown") {
    return {
      operation: "group_alias_add" as const,
      status,
      group_google_id: "group-1",
      alias: "uncertain@example.test",
      alias_present: status === "observed_unattributed",
      attempts: 1,
      correlation_id: "correlation-1",
      message: `Reconciliation finished with ${status}.`
    };
  }

  async function confirmAmbiguousAdd() {
    await reviewAdd("uncertain");
    fireEvent.change(await screen.findByLabelText(/Type uncertain@example\.test/), {
      target: { value: "uncertain@example.test" }
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm one add" }));
  }

  it.each([
    ["observed_unattributed", "ui-alert--warning"],
    ["observed_not_applied", "ui-alert--info"],
    ["unknown", "ui-alert--warning"]
  ] as const)(
    "closes a consumed preview after an ambiguous %s outcome and refreshes the group",
    async (status, alertClass) => {
      ambiguousExecute("uncertain@example.test");
      vi.mocked(reconcileGoogleWorkspaceGroupAlias).mockResolvedValue(reconciliation(status));
      const { onAliasesChanged } = renderPanel();
      await confirmAmbiguousAdd();

      const notice = await screen.findByText(new RegExp(`Reconciliation finished with ${status}`));
      expect(notice.closest(".ui-alert")).toHaveClass(alertClass);
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      await waitFor(() => expect(onAliasesChanged).toHaveBeenCalledTimes(1));
      expect(getGoogleWorkspaceGroupAliasInventory).toHaveBeenCalledTimes(2);
      expect(executeGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1);

      // Re-opening starts from a clean form: the consumed preview and typed text are gone.
      fireEvent.click(screen.getByRole("button", { name: "Add group alias" }));
      expect(await screen.findByLabelText("Alias local part")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Confirm one add" })).not.toBeInTheDocument();
      expect(screen.queryByLabelText(/Type uncertain@example\.test/)).not.toBeInTheDocument();
    }
  );

  it("shows a failed reconciliation as an unresolved warning without resubmitting", async () => {
    ambiguousExecute("uncertain@example.test");
    vi.mocked(reconcileGoogleWorkspaceGroupAlias).mockRejectedValue(
      new ApiError("Expired.", 409, "google_group_alias_reconciliation_expired")
    );
    renderPanel();
    await confirmAmbiguousAdd();

    const notice = await screen.findByText(/The outcome remains unknown and was not resubmitted/);
    expect(notice.closest(".ui-alert")).toHaveClass("ui-alert--warning");
    expect(executeGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1);
  });

  it("offers no resolve-unknown action once reconciliation observed the outcome", async () => {
    ambiguousExecute("uncertain@example.test");
    vi.mocked(reconcileGoogleWorkspaceGroupAlias).mockResolvedValue(reconciliation("observed_unattributed"));
    renderPanel();
    await confirmAmbiguousAdd();

    expect(await screen.findByText(/Reconciliation finished with observed_unattributed/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Check Google and resolve" })).not.toBeInTheDocument();
  });

  it("resolves a still-unknown outcome read-only by correlation ID and refreshes the aliases", async () => {
    ambiguousExecute("uncertain@example.test");
    vi.mocked(reconcileGoogleWorkspaceGroupAlias).mockResolvedValue(reconciliation("unknown"));
    vi.mocked(resolveUnknownGoogleWorkspaceGroupAlias).mockResolvedValue({
      ...reconciliation("observed_not_applied"),
      message: "Google does not show the approved group alias state."
    });
    const { onAliasesChanged } = renderPanel();
    await confirmAmbiguousAdd();

    const section = await screen.findByRole("region", { name: /Resolve the unknown group alias add/ });
    expect(section).toHaveTextContent("uncertain@example.test");
    await waitFor(() => expect(onAliasesChanged).toHaveBeenCalledTimes(1));
    const resolve = screen.getByRole("button", { name: "Check Google and resolve" });
    expect(resolve).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type “RESOLVE UNKNOWN”/), { target: { value: "resolve unknown" } });
    expect(resolve).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/Type “RESOLVE UNKNOWN”/), { target: { value: "RESOLVE UNKNOWN" } });
    expect(resolve).toBeEnabled();
    fireEvent.click(resolve);

    const notice = await screen.findByText(/Google does not show the approved group alias state\. Reference: correlation-1\./);
    expect(notice.closest(".ui-alert")).toHaveClass("ui-alert--info");
    expect(resolveUnknownGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1);
    expect(resolveUnknownGoogleWorkspaceGroupAlias).toHaveBeenCalledWith(
      "organization-1",
      "correlation-1",
      expect.any(AbortSignal)
    );
    expect(screen.queryByRole("region", { name: /Resolve the unknown group alias/ })).not.toBeInTheDocument();
    await waitFor(() => expect(onAliasesChanged).toHaveBeenCalledTimes(2));
    expect(getGoogleWorkspaceGroupAliasInventory).toHaveBeenCalledTimes(3);
    expect(executeGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1);
  });

  it("offers the resolve-unknown action with the write's correlation ID when reconciliation fails", async () => {
    ambiguousExecute("uncertain@example.test");
    vi.mocked(reconcileGoogleWorkspaceGroupAlias).mockRejectedValue(
      new ApiError("Expired.", 409, "google_group_alias_reconciliation_expired")
    );
    vi.mocked(resolveUnknownGoogleWorkspaceGroupAlias).mockRejectedValue(
      new ApiError("Not available.", 409, "google_group_alias_reconciliation_not_available")
    );
    const { onAliasesChanged } = renderPanel();
    await confirmAmbiguousAdd();

    await screen.findByRole("region", { name: /Resolve the unknown group alias add/ });
    await waitFor(() => expect(onAliasesChanged).toHaveBeenCalledTimes(1));
    fireEvent.change(screen.getByLabelText(/Type “RESOLVE UNKNOWN”/), { target: { value: "RESOLVE UNKNOWN" } });
    fireEvent.click(screen.getByRole("button", { name: "Check Google and resolve" }));

    expect(await screen.findByText(/No unresolved group alias change with this reference exists/)).toBeVisible();
    expect(resolveUnknownGoogleWorkspaceGroupAlias).toHaveBeenCalledWith(
      "organization-1",
      "correlation-1",
      expect.any(AbortSignal)
    );
    expect(screen.getByRole("button", { name: "Check Google and resolve" })).toBeEnabled();
    expect(onAliasesChanged).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Leave unresolved" }));
    expect(screen.queryByRole("region", { name: /Resolve the unknown group alias/ })).not.toBeInTheDocument();
    expect(screen.getByText(/The outcome remains unknown and was not resubmitted/)).toBeVisible();
  });

  const EARLIER_CORRELATION = "4f6d2a3e-0d0b-4a8e-9b3c-2f1e5d6c7b8a";

  it("resolves an earlier unknown change by a manually entered correlation ID", async () => {
    vi.mocked(resolveUnknownGoogleWorkspaceGroupAlias).mockResolvedValue({
      ...reconciliation("observed_unattributed"),
      correlation_id: EARLIER_CORRELATION,
      message: "The approved group alias state is visible."
    });
    const { onAliasesChanged } = renderPanel();
    const toggle = await screen.findByRole("button", { name: "Resolve an earlier unknown alias change" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByLabelText("Correlation ID")).not.toBeInTheDocument();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("region", { name: /Resolve an earlier unknown alias change/ })).toBeVisible();

    const resolve = screen.getByRole("button", { name: "Check Google and resolve" });
    fireEvent.change(screen.getByLabelText("Correlation ID"), { target: { value: "not-a-uuid" } });
    fireEvent.change(screen.getByLabelText(/Type “RESOLVE UNKNOWN”/), { target: { value: "RESOLVE UNKNOWN" } });
    expect(resolve).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Correlation ID"), { target: { value: ` ${EARLIER_CORRELATION} ` } });
    expect(resolve).toBeEnabled();
    fireEvent.click(resolve);

    const notice = await screen.findByText(
      new RegExp(`The approved group alias state is visible\\. Reference: ${EARLIER_CORRELATION}\\.`)
    );
    expect(notice.closest(".ui-alert")).toHaveClass("ui-alert--warning");
    expect(resolveUnknownGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1);
    expect(resolveUnknownGoogleWorkspaceGroupAlias).toHaveBeenCalledWith(
      "organization-1",
      EARLIER_CORRELATION,
      expect.any(AbortSignal)
    );
    expect(screen.queryByLabelText("Correlation ID")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Resolve an earlier unknown alias change" }))
      .toHaveAttribute("aria-expanded", "false");
    await waitFor(() => expect(onAliasesChanged).toHaveBeenCalledTimes(1));
    expect(getGoogleWorkspaceGroupAliasInventory).toHaveBeenCalledTimes(2);
    expect(executeGoogleWorkspaceGroupAlias).not.toHaveBeenCalled();
  });

  it("explains an earlier correlation ID that cannot be resolved without refreshing", async () => {
    vi.mocked(resolveUnknownGoogleWorkspaceGroupAlias).mockRejectedValue(
      new ApiError("Not available.", 409, "google_group_alias_reconciliation_not_available")
    );
    const { onAliasesChanged } = renderPanel();
    fireEvent.click(await screen.findByRole("button", { name: "Resolve an earlier unknown alias change" }));
    fireEvent.change(screen.getByLabelText("Correlation ID"), { target: { value: EARLIER_CORRELATION } });
    fireEvent.change(screen.getByLabelText(/Type “RESOLVE UNKNOWN”/), { target: { value: "RESOLVE UNKNOWN" } });
    fireEvent.click(screen.getByRole("button", { name: "Check Google and resolve" }));

    expect(await screen.findByText(/No unresolved group alias change with this reference exists/)).toBeVisible();
    expect(resolveUnknownGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Correlation ID")).toHaveValue(EARLIER_CORRELATION);
    expect(onAliasesChanged).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText("Correlation ID")).not.toBeInTheDocument();
  });

  it("hides the earlier-change section for read-only viewers", () => {
    render(
      <GroupAliasManagement organizationId="organization-1" group={group} canMutate={false} onAliasesChanged={vi.fn()} />
    );
    expect(screen.queryByRole("button", { name: "Resolve an earlier unknown alias change" })).not.toBeInTheDocument();
  });

  it("points to the earlier-change section when a preview is blocked by a used confirmation", async () => {
    vi.mocked(previewGoogleWorkspaceGroupAlias).mockRejectedValue(
      new ApiError("Used.", 409, "google_group_alias_confirmation_used")
    );
    renderPanel();
    await reviewAdd("blocked");
    expect(
      await screen.findByText(/An earlier group alias change for this group may still be unresolved\./)
    ).toBeVisible();
  });

  it("does not add the unresolved hint to other preview errors", async () => {
    vi.mocked(previewGoogleWorkspaceGroupAlias).mockRejectedValue(
      new ApiError("Changed.", 409, "google_group_alias_state_changed")
    );
    renderPanel();
    await reviewAdd("changed");
    expect(await screen.findByText(/Refresh and review again\.$/)).toBeVisible();
    expect(screen.queryByText(/may still be unresolved/)).not.toBeInTheDocument();
  });

  it("ignores a late reconciliation result after switching group and clears busy", async () => {
    ambiguousExecute("uncertain@example.test");
    let finishReconcile: ((value: ReturnType<typeof reconciliation>) => void) | undefined;
    vi.mocked(reconcileGoogleWorkspaceGroupAlias).mockReturnValue(
      new Promise((resolve) => { finishReconcile = resolve; })
    );
    const { onAliasesChanged, rerender } = renderPanel();
    await confirmAmbiguousAdd();
    await waitFor(() => expect(reconcileGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1));

    const otherGroup = { ...group, id: "group-2", primary_email: "other@example.test", aliases: [] };
    vi.mocked(getGoogleWorkspaceGroupAliasInventory).mockResolvedValue({
      ...inventory,
      group_google_id: "group-2",
      primary_email: "other@example.test",
      editable_aliases: []
    });
    rerender(
      <GroupAliasManagement
        organizationId="organization-1"
        group={otherGroup}
        canMutate
        onAliasesChanged={onAliasesChanged}
      />
    );
    expect(await screen.findByText("0 of 30 editable group aliases used")).toBeVisible();
    expect(screen.getByRole("button", { name: "Add group alias" })).toBeEnabled();

    finishReconcile?.(reconciliation("observed_unattributed"));
    await waitFor(() => expect(reconcileGoogleWorkspaceGroupAlias).toHaveBeenCalledTimes(1));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByText(/Reconciliation finished/)).not.toBeInTheDocument();
    expect(onAliasesChanged).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Add group alias" })).toBeEnabled();
  });

  it("disables adding when no verified domain is eligible or the limit is reached", async () => {
    vi.mocked(getGoogleWorkspaceGroupAliasInventory).mockResolvedValue({
      ...inventory,
      editable_aliases: Array.from({ length: 30 }, (_, index) => `alias-${index}@example.test`)
    });
    render(
      <GroupAliasManagement organizationId="organization-1" group={group} canMutate onAliasesChanged={vi.fn()} />
    );
    expect(await screen.findByText("30 of 30 editable group aliases used")).toBeVisible();
    expect(screen.getByRole("button", { name: "Add group alias" })).toBeDisabled();
  });

  it("shows the group projection without loading inventory or controls for read-only viewers", () => {
    render(
      <GroupAliasManagement
        organizationId="organization-1"
        group={group}
        canMutate={false}
        onAliasesChanged={vi.fn()}
      />
    );
    expect(screen.getByText("sales@example.test")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Add group alias" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove group alias/ })).not.toBeInTheDocument();
    expect(screen.getByText("Only customer administrators can change group aliases.")).toBeVisible();
    expect(getGoogleWorkspaceGroupAliasInventory).not.toHaveBeenCalled();
  });

  it("ignores a late inventory response after switching tenant", async () => {
    let resolveInventory: ((value: GoogleWorkspaceGroupAliasInventory) => void) | undefined;
    vi.mocked(getGoogleWorkspaceGroupAliasInventory).mockReturnValue(
      new Promise((resolve) => { resolveInventory = resolve; })
    );
    const { rerender } = render(
      <GroupAliasManagement organizationId="organization-1" group={group} canMutate onAliasesChanged={vi.fn()} />
    );
    rerender(
      <GroupAliasManagement
        organizationId="organization-2"
        group={{ ...group, id: "group-2", aliases: [] }}
        canMutate={false}
        onAliasesChanged={vi.fn()}
      />
    );
    resolveInventory?.(inventory);
    await waitFor(() =>
      expect(screen.queryByText("1 of 30 editable group aliases used")).not.toBeInTheDocument()
    );
    expect(screen.queryByText("sales@example.test")).not.toBeInTheDocument();
  });
});
