import { Ban, CheckCircle2, CircleDashed, CircleHelp, LoaderCircle, SkipForward } from "lucide-react";

import { Badge, type SemanticVariant } from "../../../components/ui/Feedback";
import type { OffboardingStepStatus } from "./offboardingContract";

const STATUS: Record<
  OffboardingStepStatus | "skipped",
  { label: string; variant: SemanticVariant; Icon: typeof Ban }
> = {
  loading: { label: "Reading", variant: "neutral", Icon: LoaderCircle },
  open: { label: "To do", variant: "warning", Icon: CircleDashed },
  done: { label: "Done", variant: "success", Icon: CheckCircle2 },
  blocked: { label: "Blocked", variant: "danger", Icon: Ban },
  unknown: { label: "Unknown", variant: "danger", Icon: CircleHelp },
  skipped: { label: "Skipped", variant: "info", Icon: SkipForward }
};

/** `skipped` must come from the summary, where a step that is proven done is no longer skipped. */
export function OffboardingStatusBadge({
  status,
  skipped
}: {
  status: OffboardingStepStatus;
  skipped: boolean;
}) {
  const { label, variant, Icon } = STATUS[skipped ? "skipped" : status];
  return (
    <Badge
      variant={variant}
      icon={<Icon className={Icon === LoaderCircle ? "ui-spin" : undefined} aria-hidden="true" />}
    >
      {label}
    </Badge>
  );
}
