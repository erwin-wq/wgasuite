import { Printer } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { flushSync } from "react-dom";

import { Button } from "../../../components/ui/Button";
import {
  OFFBOARDING_NOT_COVERED,
  OFFBOARDING_STEP_IDS,
  OFFBOARDING_STEP_TITLES,
  type OffboardingReportProps,
  type OffboardingStepState,
  type OffboardingStepStatus
} from "./offboardingContract";

const STATUS_WORDS: Record<OffboardingStepStatus, string> = {
  loading: "Still being read",
  open: "Open: something is still attached",
  done: "Done",
  blocked: "Blocked: WGASuite cannot do this",
  unknown: "Unknown: the state could not be verified"
};

const TIME_FORMAT = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "long",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  timeZoneName: "short"
});

function formatTime(value: string | null): string | null {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime()) ? TIME_FORMAT.format(date) : null;
}

/** A finished step without the time of its read has no proof, so it is reported as unknown. */
function provenStatus(step: OffboardingStepState): OffboardingStepStatus {
  return step.status === "done" && !formatTime(step.readAt) ? "unknown" : step.status;
}

function countSteps(count: number): string {
  return `${count} ${count === 1 ? "step" : "steps"}`;
}

function itemsHeading(status: OffboardingStepStatus): string {
  if (status === "loading" || status === "unknown") return "Found so far; this list may be incomplete";
  return status === "done" ? "Shown by this read" : "Still attached at the time of the read";
}

export function OffboardingReport({ organizationName, user, steps, skipped }: OffboardingReportProps) {
  const [printedAt, setPrintedAt] = useState<string | null>(null);
  const reasonId = useId();
  const headingId = useId();

  // The browser fires these for the button and for Ctrl+P. flushSync, because the browser takes
  // its snapshot of the page as soon as the beforeprint handlers return.
  useEffect(() => {
    const stamp = () => flushSync(() => setPrintedAt(new Date().toISOString()));
    const clear = () => setPrintedAt(null);
    window.addEventListener("beforeprint", stamp);
    window.addEventListener("afterprint", clear);
    return () => {
      window.removeEventListener("beforeprint", stamp);
      window.removeEventListener("afterprint", clear);
    };
  }, []);

  const rows = OFFBOARDING_STEP_IDS.map((id) => {
    const status = provenStatus(steps[id]);
    return { id, step: steps[id], status, isSkipped: status !== "done" && skipped.includes(id) };
  });
  const loading = rows.filter((row) => row.status === "loading");
  const skippedCount = rows.filter((row) => row.isSkipped).length;
  const unfinishedCount = rows.filter((row) => row.status !== "done" && !row.isSkipped).length;

  let headline: string;
  if (loading.length > 0) {
    headline = `Not complete: ${countSteps(loading.length)} still being read`;
  } else if (unfinishedCount > 0) {
    const skippedPart = skippedCount > 0 ? `, ${skippedCount} skipped` : "";
    headline = `Not complete: ${countSteps(unfinishedCount)} of ${rows.length} not done${skippedPart}`;
  } else if (skippedCount > 0) {
    headline = `Complete with ${skippedCount} skipped`;
  } else {
    headline = `Complete: all ${rows.length} steps are done`;
  }

  return (
    <div className="offboarding-report-panel">
      <div className="offboarding-report-toolbar">
        <Button
          onClick={() => window.print()}
          disabled={loading.length > 0}
          aria-describedby={loading.length > 0 ? reasonId : undefined}
        >
          <Printer aria-hidden="true" />
          Print report
        </Button>
        {loading.length > 0 ? (
          <p id={reasonId} role="status">
            Printing is available when every step has been read. Still being read:{" "}
            {loading.map((row) => OFFBOARDING_STEP_TITLES[row.id]).join(", ")}.
          </p>
        ) : null}
      </div>

      <article className="offboarding-report" aria-labelledby={headingId}>
        <header>
          <h2 id={headingId}>Offboarding report</h2>
          <p className="offboarding-report__headline">{headline}</p>
          <dl className="offboarding-report__facts">
            <div><dt>Organization</dt><dd>{organizationName ?? "Name not available"}</dd></div>
            <div><dt>User</dt><dd>{user.full_name ?? "No name returned by Google"}</dd></div>
            <div><dt>Primary address</dt><dd>{user.primary_email}</dd></div>
            <div><dt>Immutable Google user ID</dt><dd>{user.id}</dd></div>
            <div>
              <dt>Time of this report</dt>
              <dd>{formatTime(printedAt) ?? "Set at the moment of printing"}</dd>
            </div>
          </dl>
          <p>
            &ldquo;Done&rdquo; means that Google showed nothing left to do for that step at the time of
            the read. It does not mean that WGASuite made the change, and the state can have changed
            since that read.
          </p>
        </header>

        <ol className="offboarding-report__steps">
          {rows.map(({ id, step, status, isSkipped }) => (
            <li key={id} aria-label={OFFBOARDING_STEP_TITLES[id]}>
              <div className="offboarding-report__step-head">
                <h3>{OFFBOARDING_STEP_TITLES[id]}</h3>
                <p className="offboarding-report__status">
                  {isSkipped ? <>Skipped by choice. State: </> : null}
                  {STATUS_WORDS[status]}
                </p>
                {status === step.status ? <p>{step.summary}</p> : (
                  <p>The time of the read is missing, so this step is not proven.</p>
                )}
              </div>
              {step.detail ? <p>{step.detail}</p> : null}
              {step.items.length > 0 ? (
                <>
                  <p className="offboarding-report__items-heading">{itemsHeading(status)}:</p>
                  <ul>
                    {step.items.map((item) => (
                      <li key={item.key}>
                        {item.label}
                        {item.detail ? <span> ({item.detail})</span> : null}
                      </li>
                    ))}
                  </ul>
                </>
              ) : isSkipped ? <p>No list of what is still attached is available for this skipped step.</p> : null}
              <p className="offboarding-report__read">
                Read from Google: {formatTime(step.readAt) ?? "no completed read"}
              </p>
            </li>
          ))}
        </ol>

        <section className="offboarding-report__not-covered">
          <h3>Not covered by this report</h3>
          <ul>
            {OFFBOARDING_NOT_COVERED.map((item) => <li key={item}>{item}</li>)}
          </ul>
        </section>
      </article>
    </div>
  );
}
