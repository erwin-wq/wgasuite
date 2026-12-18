import { Badge } from "../../components/ui/Feedback";
import type { GoogleWorkspaceDeletedUser } from "../../types";

export function formatDeletedUserTimestamp(value: string | null): string {
  if (!value) return "Not reported";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "Not reported";
  return parsed.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit"
  });
}

export function restoreWindowBadge(user: GoogleWorkspaceDeletedUser) {
  if (user.within_estimated_restore_window === true) {
    return <Badge variant="warning">Within estimated window</Badge>;
  }
  if (user.within_estimated_restore_window === false) {
    return <Badge variant="neutral">Estimated window passed</Badge>;
  }
  return <Badge variant="neutral">Window unknown</Badge>;
}
