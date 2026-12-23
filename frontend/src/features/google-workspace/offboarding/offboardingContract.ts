import type { GoogleWorkspaceUser } from "../../../types";

/**
 * Shared contract of the offboarding assistant.
 *
 * The assistant adds no write of its own: every change runs through an existing guarded
 * single-item flow. A step is only `done` when a fresh Google read, made after the last change,
 * proves it. Nothing here is stored except `OffboardingProgress`.
 */

/**
 * Display order. Delegates come before the suspension because Gmail refuses to read or change the
 * delegates of a suspended mailbox owner; the license comes last because removing it can delete data.
 */
export const OFFBOARDING_STEP_IDS = [
  "delegates",
  "suspend",
  "apps",
  "app_passwords",
  "groups",
  "org_unit",
  "license"
] as const;

export type OffboardingStepId = (typeof OFFBOARDING_STEP_IDS)[number];

export const OFFBOARDING_STEP_TITLES: Record<OffboardingStepId, string> = {
  delegates: "Mailbox delegates",
  suspend: "Suspend the account",
  apps: "Connected apps",
  app_passwords: "App passwords",
  groups: "Group memberships",
  org_unit: "Organizational unit",
  license: "Licenses"
};

export type OffboardingStepStatus =
  /** Not read yet, or being read again after a change. Never shown as finished. */
  | "loading"
  /** A complete read shows something is still to do and WGASuite can act on it. */
  | "open"
  /** A complete, fresh read proves there is nothing left to do. */
  | "done"
  /** A read succeeded, but WGASuite cannot act; `detail` says why and what to do instead. */
  | "blocked"
  /** The read failed, was truncated or was incomplete, so the state is unknown. Never `done`. */
  | "unknown";

/** One thing that is still attached, for example a group address or an app name. */
export interface OffboardingStepItem {
  key: string;
  label: string;
  detail?: string;
}

export interface OffboardingStepState {
  id: OffboardingStepId;
  status: OffboardingStepStatus;
  /** One plain sentence with the current state. */
  summary: string;
  /** Why a step is blocked or unknown, or a caveat on a finished step. */
  detail: string | null;
  items: readonly OffboardingStepItem[];
  /** ISO time at which the read behind this state finished; null while loading or after a failure. */
  readAt: string | null;
  /** A change is running or has no confirmed outcome. The step never counts as handled then. */
  unresolved?: boolean;
}

export type OffboardingStepStates = Record<OffboardingStepId, OffboardingStepState>;

/** Everything that may be kept in `sessionStorage`. No address, name or read result. */
export interface OffboardingProgress {
  version: 1;
  organizationId: string;
  /** Immutable Google user ID. */
  userId: string;
  skipped: OffboardingStepId[];
}

export const OFFBOARDING_PROGRESS_KEY = "wgasuite.offboarding.v1";

/** Work the assistant does not do. The page and the report both show this list. */
export const OFFBOARDING_NOT_COVERED = [
  "Transferring Drive files, calendars or other data to someone else",
  "Forwarding mail or setting an automatic reply",
  "Removing administrator roles; do this first in the Google Admin console",
  "Revoking several apps at once; each app and app password needs its own confirmation"
] as const;

/** Input of the printable report. The report never reads Google and never stores anything. */
export interface OffboardingReportProps {
  organizationName: string | null;
  user: GoogleWorkspaceUser;
  steps: OffboardingStepStates;
  skipped: readonly OffboardingStepId[];
}

/**
 * Optional props that the existing panels gain so the assistant can reuse them. Leaving them out
 * keeps the behaviour of the user lookup page exactly as it was.
 */
export interface OffboardingPanelProps {
  /**
   * Called once after every confirmed change, including one confirmed by a later reconciliation or
   * resolution. Not called for a preview, a cancel, a failure or an outcome that is still unknown.
   */
  onChanged?: () => void;
  /**
   * Called with `true` when a change is submitted and with `false` once its outcome is confirmed,
   * refused, resolved or explicitly given up. Also `false` after a user or organization switch and
   * on unmount. A lost answer counts as unresolved, so with this prop the panel offers a way out.
   */
  onUnresolvedChange?: (unresolved: boolean) => void;
  /** Hides actions that attach something new (add a delegate, assign or change a license). */
  removeOnly?: boolean;
}
