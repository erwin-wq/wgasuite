import {
  OFFBOARDING_PROGRESS_KEY,
  OFFBOARDING_STEP_IDS,
  type OffboardingProgress,
  type OffboardingStepId
} from "./offboardingContract";

const PROGRESS_FIELDS = ["organizationId", "skipped", "userId", "version"];
/** An opaque ID. An address never matches, so a corrupted entry cannot be used as a lookup. */
const ID_PATTERN = /^[A-Za-z0-9_-]{1,128}$/;

function isId(value: unknown): value is string {
  return typeof value === "string" && ID_PATTERN.test(value);
}

function isSkippedList(value: unknown): value is OffboardingStepId[] {
  return (
    Array.isArray(value) &&
    new Set(value).size === value.length &&
    value.every((id) => (OFFBOARDING_STEP_IDS as readonly unknown[]).includes(id))
  );
}

export function parseOffboardingProgress(raw: string): OffboardingProgress | null {
  let value: unknown;
  try {
    value = JSON.parse(raw);
  } catch {
    return null;
  }
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  if (Object.keys(value).sort().join() !== PROGRESS_FIELDS.join()) return null;
  const { version, organizationId, userId, skipped } = value as Record<string, unknown>;
  if (version !== 1 || !isId(organizationId) || !isId(userId) || !isSkippedList(skipped)) return null;
  return { version, organizationId, userId, skipped };
}

export function clearOffboardingProgress(): void {
  try {
    window.sessionStorage.removeItem(OFFBOARDING_PROGRESS_KEY);
  } catch {
    // Nothing can be stored when browser storage is unavailable.
  }
}

/** Returns the progress of this organization; an invalid or foreign entry is removed. */
export function readOffboardingProgress(organizationId: string): OffboardingProgress | null {
  let raw: string | null;
  try {
    raw = window.sessionStorage.getItem(OFFBOARDING_PROGRESS_KEY);
  } catch {
    return null;
  }
  if (raw === null) return null;
  const progress = parseOffboardingProgress(raw);
  if (progress?.organizationId === organizationId) return progress;
  clearOffboardingProgress();
  return null;
}

export function writeOffboardingProgress(
  organizationId: string,
  userId: string,
  skipped: readonly OffboardingStepId[]
): void {
  const progress: OffboardingProgress = {
    version: 1,
    organizationId,
    userId,
    skipped: OFFBOARDING_STEP_IDS.filter((id) => skipped.includes(id))
  };
  try {
    window.sessionStorage.setItem(OFFBOARDING_PROGRESS_KEY, JSON.stringify(progress));
  } catch {
    // The assistant keeps working without surviving a reload.
  }
}
