import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";

interface UnresolvedChangeNoticeProps {
  title: string;
  correlationId: string;
  onReopen: () => void;
  /** Only given once WGASuite no longer accepts the reference, so nothing can be resolved with it. */
  onDismiss?: () => void;
}

/** Keeps a change with an unknown outcome in view after its dialog was closed. */
export function UnresolvedChangeNotice({
  title,
  correlationId,
  onReopen,
  onDismiss
}: UnresolvedChangeNoticeProps) {
  return (
    <Alert variant="warning" title={title}>
      <p>
        The outcome is still unknown and nothing is sent again. Resolve it before starting another
        change here. Correlation ID: <code>{correlationId}</code>
      </p>
      <Button variant="secondary" size="sm" autoFocus onClick={onReopen}>Resolve this change</Button>
      {onDismiss ? (
        <>
          {" "}
          <Button variant="secondary" size="sm" onClick={onDismiss}>Dismiss reference</Button>
        </>
      ) : null}
    </Alert>
  );
}
