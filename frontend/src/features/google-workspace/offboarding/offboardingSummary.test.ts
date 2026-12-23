import { describe, expect, it } from "vitest";

import {
  OFFBOARDING_STEP_IDS,
  type OffboardingStepId,
  type OffboardingStepState,
  type OffboardingStepStates
} from "./offboardingContract";
import { summarizeOffboarding, withUnresolvedChanges } from "./offboardingSummary";

function steps(changes: Partial<Record<OffboardingStepId, Partial<OffboardingStepState>>> = {}) {
  return Object.fromEntries(
    OFFBOARDING_STEP_IDS.map((id) => [
      id,
      { id, status: "done", summary: "", detail: null, items: [], readAt: "2026-12-23T09:00:00Z", ...changes[id] }
    ])
  ) as unknown as OffboardingStepStates;
}

describe("offboarding summary", () => {
  it("lets a proven step win over its skip", () => {
    expect(summarizeOffboarding(steps(), ["apps"])).toMatchObject({
      skipped: [],
      doneCount: 7,
      leftCount: 0,
      isFinished: true
    });
    expect(summarizeOffboarding(steps({ apps: { status: "open" } }), ["apps"])).toMatchObject({
      skipped: ["apps"],
      doneCount: 6,
      isFinished: true
    });
  });

  it("is not finished while a skipped step is loading", () => {
    const summary = summarizeOffboarding(steps({ apps: { status: "loading", readAt: null } }), ["apps"]);
    expect(summary).toMatchObject({ loading: ["apps"], leftCount: 0, isFinished: false });
  });

  it("does not accept done without the time of its read", () => {
    expect(summarizeOffboarding(steps({ apps: { readAt: null } }), []).views[2].status).toBe("unknown");
  });

  it("turns an unresolved step unknown, unless it is still being read", () => {
    const state = withUnresolvedChanges(
      steps({ groups: { status: "loading", readAt: null } }),
      (id) => id === "apps" || id === "groups"
    );
    expect(state.apps).toMatchObject({ status: "unknown", summary: expect.stringContaining("no confirmed outcome") });
    expect(state.groups.status).toBe("loading");
    expect(state.license.status).toBe("done");
    expect(summarizeOffboarding(state, []).isFinished).toBe(false);
  });

  it("does not count a step with an unresolved change as handled, even when it is skipped or read again", () => {
    for (const status of ["open", "loading", "done"] as const) {
      const state = withUnresolvedChanges(steps({ apps: { status } }), (id) => id === "apps");
      expect(summarizeOffboarding(state, ["apps"])).toMatchObject({
        skipped: [],
        leftCount: 1,
        isFinished: false
      });
    }
  });

  it("does not trust an empty license list while a move is unresolved", () => {
    const moving = (id: OffboardingStepId) => id === "org_unit";
    expect(withUnresolvedChanges(steps(), moving).license).toMatchObject({
      status: "unknown",
      summary: expect.stringContaining("move to another unit")
    });
    expect(withUnresolvedChanges(steps({ license: { status: "open" } }), moving).license.status).toBe("open");
  });
});
