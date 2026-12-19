import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, resolveGoogleWorkspaceUserUnresolvedChange } from "../../api/client";
import { UnresolvedChangeResolution } from "./UnresolvedChangeResolution";

vi.mock("../../api/client", async () => {
  const actual = await vi.importActual<typeof import("../../api/client")>("../../api/client");
  return { ...actual, resolveGoogleWorkspaceUserUnresolvedChange: vi.fn() };
});

const CORRELATION = "4f6d2a3e-0d0b-4a8e-9b3c-2f1e5d6c7b8a";

describe("UnresolvedChangeResolution", () => {
  beforeEach(() => vi.clearAllMocks());

  it("is hidden without the platform administrator role", () => {
    const { container } = render(<UnresolvedChangeResolution organizationId="org-1" canResolve={false} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("requires a correlation ID and the exact acknowledgement before one request", async () => {
    vi.mocked(resolveGoogleWorkspaceUserUnresolvedChange).mockResolvedValue({
      correlation_id: CORRELATION,
      operation: "user_delete",
      target_google_id: "user-1",
      previous_status: "unknown",
      observed_state: "active",
      final_status: "failed",
      resolution: "observed_not_applied",
      resolved_by_original_actor: false,
      message: "Google does not show the requested account state."
    });
    const user = userEvent.setup();
    render(<UnresolvedChangeResolution organizationId="org-1" canResolve />);
    const submit = screen.getByRole("button", { name: "Observe and resolve" });
    expect(submit).toBeDisabled();

    await user.type(screen.getByLabelText("Correlation ID"), "not-a-uuid");
    await user.type(screen.getByLabelText(/Type “ACKNOWLEDGE UNKNOWN”/), "ACKNOWLEDGE UNKNOWN");
    expect(submit).toBeDisabled();
    await user.clear(screen.getByLabelText("Correlation ID"));
    await user.type(screen.getByLabelText("Correlation ID"), CORRELATION);
    expect(submit).toBeEnabled();
    await user.click(submit);

    expect(await screen.findByText("Closed as not applied")).toBeInTheDocument();
    expect(resolveGoogleWorkspaceUserUnresolvedChange).toHaveBeenCalledTimes(1);
    expect(resolveGoogleWorkspaceUserUnresolvedChange).toHaveBeenCalledWith("org-1", CORRELATION, expect.any(AbortSignal));
    expect(screen.getByLabelText("Correlation ID")).toHaveValue("");
  });

  it("explains a correlation ID that cannot be resolved", async () => {
    vi.mocked(resolveGoogleWorkspaceUserUnresolvedChange).mockImplementation(async () => {
      throw new ApiError("not available", 409, "google_user_mutation_resolution_not_available");
    });
    const user = userEvent.setup();
    render(<UnresolvedChangeResolution organizationId="org-1" canResolve />);
    await user.type(screen.getByLabelText("Correlation ID"), CORRELATION);
    await user.type(screen.getByLabelText(/Type “ACKNOWLEDGE UNKNOWN”/), "ACKNOWLEDGE UNKNOWN");
    await user.click(screen.getByRole("button", { name: "Observe and resolve" }));

    expect(await screen.findByText(/No unresolved delete, restore or password change/)).toBeInTheDocument();
    expect(resolveGoogleWorkspaceUserUnresolvedChange).toHaveBeenCalledTimes(1);
  });
});
