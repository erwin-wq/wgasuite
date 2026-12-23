import {
  OFFBOARDING_STEP_IDS,
  type OffboardingStepId,
  type OffboardingStepState,
  type OffboardingStepStates,
  type OffboardingStepStatus
} from "./offboardingContract";

export interface OffboardingStepView {
  id: OffboardingStepId;
  state: OffboardingStepState;
  /** Like `state.status`, but a finished step without the time of its read is `unknown`. */
  status: OffboardingStepStatus;
  /** The skip applies only while no read proves the step done and no change is unresolved. */
  isSkipped: boolean;
  isHandled: boolean;
}

export interface OffboardingSummary {
  views: readonly OffboardingStepView[];
  /** Steps that are still being read, also when they are skipped. */
  loading: readonly OffboardingStepId[];
  skipped: readonly OffboardingStepId[];
  doneCount: number;
  leftCount: number;
  /** Every step is handled and nothing is still being read. */
  isFinished: boolean;
}

function hasReadTime(state: OffboardingStepState): boolean {
  return state.readAt !== null && !Number.isNaN(Date.parse(state.readAt));
}

/** The one place that decides what counts as done, skipped and finished, for page and report. */
export function summarizeOffboarding(
  steps: OffboardingStepStates,
  skippedByChoice: readonly OffboardingStepId[]
): OffboardingSummary {
  const views = OFFBOARDING_STEP_IDS.map((id): OffboardingStepView => {
    const state = steps[id];
    const status = state.status === "done" && !hasReadTime(state) ? "unknown" : state.status;
    const isSkipped = status !== "done" && !state.unresolved && skippedByChoice.includes(id);
    return { id, state, status, isSkipped, isHandled: isSkipped || (status === "done" && !state.unresolved) };
  });
  const loading = views.filter((view) => view.status === "loading").map((view) => view.id);
  const leftCount = views.filter((view) => !view.isHandled).length;
  return {
    views,
    loading,
    skipped: views.filter((view) => view.isSkipped).map((view) => view.id),
    doneCount: views.filter((view) => view.status === "done").length,
    leftCount,
    isFinished: leftCount === 0 && loading.length === 0
  };
}

/** While a change has no confirmed outcome, no read result may count as the state of its step. */
export function withUnresolvedChanges(
  steps: OffboardingStepStates,
  isUnresolved: (id: OffboardingStepId) => boolean
): OffboardingStepStates {
  const result = { ...steps };
  // Google can assign licenses by organizational unit, so an unfinished move can still add one.
  if (isUnresolved("org_unit") && steps.license.status === "done") {
    result.license = {
      ...steps.license,
      status: "unknown",
      summary: "The licenses can still change, because a move to another unit has no confirmed outcome.",
      detail:
        "Google can assign licenses by organizational unit. Finish or resolve the move first; then the licenses are read again."
    };
  }
  for (const id of OFFBOARDING_STEP_IDS) {
    if (!isUnresolved(id)) continue;
    if (steps[id].status === "loading") {
      result[id] = { ...steps[id], unresolved: true };
      continue;
    }
    result[id] = {
      ...steps[id],
      unresolved: true,
      status: "unknown",
      summary: "A change in this step has no confirmed outcome yet.",
      detail:
        "The change is still running, or WGASuite did not get a confirmation. Finish or resolve it in the actions of this step; then the step is read again."
    };
  }
  return result;
}
