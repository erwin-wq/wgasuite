import { useEffect, useRef } from "react";

import { ApiError } from "../../api/client";

/**
 * True when a submitted change may or may not have been applied: the answer of WGASuite was lost,
 * or the API says that the outcome still has to be reconciled.
 */
export function isUnansweredChange(error: unknown): boolean {
  return (
    !(error instanceof ApiError) ||
    error.reconciliationAvailable ||
    (error.status >= 500 && !error.code)
  );
}

/** Reports `true` when a change is submitted and `false` once it is settled, reset or unmounted. */
export function useUnresolvedReport(
  unresolved: boolean,
  onUnresolvedChange: ((unresolved: boolean) => void) | undefined
): void {
  const latest = useRef(onUnresolvedChange);

  useEffect(() => {
    latest.current = onUnresolvedChange;
  }, [onUnresolvedChange]);

  useEffect(() => {
    if (!unresolved) return;
    latest.current?.(true);
    return () => latest.current?.(false);
  }, [unresolved]);
}
