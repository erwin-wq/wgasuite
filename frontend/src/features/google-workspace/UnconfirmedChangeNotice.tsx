import { Button } from "../../components/ui/Button";
import { Alert } from "../../components/ui/Feedback";

/** The only way out of a change that cannot be checked by its confirmation or reference any more. */
export function UnconfirmedChangeNotice({ onGiveUp }: { onGiveUp: () => void }) {
  return (
    <Alert variant="warning" title="The last change was not confirmed">
      <p>
        It may or may not have been applied. Check the current state in the Google Admin console or by
        reading it here again. WGASuite does not send the change again.
      </p>
      <Button variant="secondary" size="sm" onClick={onGiveUp}>
        I have checked this change
      </Button>
    </Alert>
  );
}
