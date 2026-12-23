import {
  AlertCircle,
  AtSign,
  Building2,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  RefreshCw,
  Search,
  UserRound
} from "lucide-react";
import { type FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  getGoogleWorkspaceUserById,
  lookupGoogleWorkspaceUser
} from "../../../api/client";
import { Button } from "../../../components/ui/Button";
import { Card } from "../../../components/ui/Card";
import { Alert, Badge } from "../../../components/ui/Feedback";
import { Input } from "../../../components/ui/FormControls";
import type {
  ConnectorConfig,
  GoogleWorkspaceUser,
  GoogleWorkspaceUserChangeResolutionResult
} from "../../../types";
import { googleWorkspaceUserLookupError } from "../googleWorkspaceUserPresentation";
import { MailboxDelegates } from "../MailboxDelegates";
import { UserGroupRemoval } from "../UserGroupRemoval";
import { UserLicenses } from "../UserLicenses";
import { UserOrgUnitMove } from "../UserOrgUnitMove";
import { UserSecurity } from "../UserSecurity";
import { UserStatusManagement } from "../UserStatusManagement";
import {
  OFFBOARDING_NOT_COVERED,
  OFFBOARDING_STEP_IDS,
  OFFBOARDING_STEP_TITLES,
  type OffboardingStepId,
  type OffboardingStepStatus
} from "./offboardingContract";
import {
  clearOffboardingProgress,
  readOffboardingProgress,
  writeOffboardingProgress
} from "./offboardingProgress";
import { isProtectedAdministrator } from "./offboardingRefusals";
import { OffboardingReport } from "./OffboardingReport";
import { OffboardingStatusBadge } from "./OffboardingStatusBadge";
import { summarizeOffboarding, withUnresolvedChanges } from "./offboardingSummary";
import { useOffboardingSteps } from "./useOffboardingSteps";

interface OffboardingAssistantProps {
  organizationId: string;
  organizationName: string | null;
  connectorConfig: ConnectorConfig | null;
  /** Customer administrators only, for reading as well as for changing. */
  canManage: boolean;
  /** The signed-in administrator; several workflows refuse a change to their own account. */
  actorEmail: string | null;
  isPlatformAdmin: boolean;
  onOpenGroup: (groupEmail: string) => void;
}

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

const STEP_NOTES: Record<OffboardingStepId, string> = {
  delegates:
    "Gmail does not show or change the delegates of a suspended or archived user. Do this before you suspend the account.",
  suspend:
    "A suspended user cannot sign in. No data is deleted. Administrators, archived users, your own account and the accounts that WGASuite connects with cannot be suspended here.",
  apps:
    "Each app needs its own confirmation. Changes are not possible for guests, archived users and, unless you are a platform administrator, for anyone with an administrator role. How Google handles this for a suspended user has not been verified live, so check the new status after each change.",
  app_passwords:
    "Each app password needs its own confirmation. Changes are not possible for guests, archived users and, unless you are a platform administrator, for anyone with an administrator role. How Google handles this for a suspended user has not been verified live, so check the new status after each change.",
  groups:
    "An owner must first become a manager or member, and the last direct owner of a group is protected. Arrange this in the group before you suspend the account, because opening a group leaves this page. External and indirect memberships cannot be removed here.",
  org_unit:
    "There is no unit that is right for everyone, so WGASuite cannot tell when this step is finished. It is done once a new read shows another unit than when you opened this page. If the user is already in the right unit, choose “Keep the current unit”.",
  license:
    "The check covers only the license products reviewed by WGASuite, and some license types can be removed only in the Google Admin console. Licenses of administrators, guests and archived users cannot be removed here."
};

function isMissingUser(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 404 || error.code === "google_user_not_found");
}

/** Another organization always starts with an empty page. */
export function OffboardingAssistant(props: OffboardingAssistantProps) {
  return <Assistant key={props.organizationId} {...props} />;
}

function Assistant({
  organizationId,
  organizationName,
  connectorConfig,
  canManage,
  actorEmail,
  isPlatformAdmin,
  onOpenGroup
}: OffboardingAssistantProps) {
  const {
    user,
    steps: readSteps,
    start,
    stop,
    refreshAll,
    refreshStep,
    refreshAfterChange,
    trackDelegateChange
  } = useOffboardingSteps(organizationId, { connectorConfig, actorEmail, isPlatformAdmin });
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [isPicking, setIsPicking] = useState(false);
  /** The way out that waits for a confirmation. */
  const [leaving, setLeaving] = useState<{ to: "user" } | { to: "group"; email: string } | null>(null);
  const [skipped, setSkipped] = useState<readonly OffboardingStepId[]>([]);
  const [expanded, setExpanded] = useState<readonly OffboardingStepId[]>([]);
  /** Opened panels stay mounted until another user is chosen. */
  const [mounted, setMounted] = useState<readonly OffboardingStepId[]>([]);
  /** Steps with a running or unresolved change, with the user as it was when that change began. */
  const [pending, setPending] = useState<Partial<Record<OffboardingStepId, GoogleWorkspaceUser>>>({});
  /** Steps that were read again for a confirmed change in the update that is being rendered. */
  const rereadSteps = useRef(new Set<OffboardingStepId>());
  const [outcomes, setOutcomes] = useState<Partial<Record<OffboardingStepId, string>>>({});
  const pickController = useRef<AbortController | null>(null);
  const hasUser = useRef(false);
  const focusUser = useRef(false);
  const focusSearch = useRef(false);
  const searchInput = useRef<HTMLInputElement>(null);
  const userHeading = useRef<HTMLHeadingElement>(null);
  const groupTrigger = useRef<HTMLButtonElement | null>(null);
  const connectorReady = connectorConfig?.status === "connected";

  const openUser = useCallback(
    (nextUser: GoogleWorkspaceUser, nextSkipped: readonly OffboardingStepId[]) => {
      hasUser.current = true;
      writeOffboardingProgress(organizationId, nextUser.id, nextSkipped);
      setSkipped(nextSkipped);
      setExpanded([]);
      setMounted([]);
      setPending({});
      setOutcomes({});
      setLeaving(null);
      setQuery("");
      start(nextUser);
    },
    [organizationId, start]
  );

  /** Reads one user; only the last request may still change the page. */
  const pick = useCallback(
    async (
      read: (signal: AbortSignal) => Promise<GoogleWorkspaceUser>,
      onFound: (found: GoogleWorkspaceUser) => void,
      onFailed: (failure: unknown) => void
    ) => {
      pickController.current?.abort();
      const controller = new AbortController();
      pickController.current = controller;
      setError(null);
      setNotice(null);
      setIsPicking(true);
      try {
        const found = await read(controller.signal);
        if (!controller.signal.aborted) onFound(found);
      } catch (failure) {
        if (!controller.signal.aborted) onFailed(failure);
      } finally {
        if (pickController.current === controller) setIsPicking(false);
      }
    },
    []
  );

  // After a reload: same organization, same immutable user, everything read again.
  useEffect(() => {
    if (!organizationId || hasUser.current) return;
    // Also without permission: this drops the progress of another organization.
    const progress = readOffboardingProgress(organizationId);
    if (!progress || !canManage || !connectorReady) return;
    void pick(
      async (signal) => {
        const found = await getGoogleWorkspaceUserById(organizationId, progress.userId, signal);
        if (found.id !== progress.userId) throw new Error("Unexpected user");
        return found;
      },
      (found) => openUser(found, progress.skipped),
      (failure) => {
        if (isMissingUser(failure)) {
          clearOffboardingProgress();
          setError("Google no longer returns the user you were working on. Look up another user.");
        } else {
          setError(
            `The user you were working on could not be read again. ${googleWorkspaceUserLookupError(failure)}`
          );
        }
      }
    );
  }, [canManage, connectorReady, openUser, organizationId, pick]);

  useEffect(() => () => pickController.current?.abort(), []);

  // The panels report first, because the effects of children run before those of their parent.
  useEffect(() => rereadSteps.current.clear());

  useEffect(() => {
    if (user && focusUser.current) {
      focusUser.current = false;
      userHeading.current?.focus();
    }
    if (!user && focusSearch.current) {
      focusSearch.current = false;
      searchInput.current?.focus();
    }
  }, [user]);

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const email = query.trim().toLowerCase();
    if (!EMAIL_PATTERN.test(email)) {
      setError("Enter a valid full email address.");
      return;
    }
    void pick(
      (signal) => lookupGoogleWorkspaceUser(organizationId, email, signal),
      (found) => {
        focusUser.current = true;
        openUser(found, []);
      },
      (failure) => setError(googleWorkspaceUserLookupError(failure))
    );
  }

  function leaveUser(message: string | null) {
    hasUser.current = false;
    focusSearch.current = true;
    clearOffboardingProgress();
    stop();
    setSkipped([]);
    setExpanded([]);
    setMounted([]);
    setPending({});
    setOutcomes({});
    setLeaving(null);
    setNotice(message);
  }

  if (!organizationId) {
    return (
      <GuardMessage icon={<Building2 aria-hidden="true" />}>
        Select an organization before starting an offboarding.
      </GuardMessage>
    );
  }
  if (!canManage) {
    return (
      <GuardMessage warning icon={<AlertCircle aria-hidden="true" />}>
        Customer administrator access is required to offboard a user.
      </GuardMessage>
    );
  }
  if (!user) {
    return connectorReady ? (
      <div className="user-lookup">
        <p className="sr-only" aria-live="polite" aria-atomic="true">
          {isPicking ? "Reading the user from the Google Workspace Directory." : ""}
        </p>
        <form className="user-lookup-form" onSubmit={handleSubmit} noValidate>
          <Input
            ref={searchInput}
            id="offboarding-user-query"
            className="user-lookup-field"
            label="Address of the user who is leaving"
            hint="Enter one complete primary address or alias. Looking up a user changes nothing."
            leadingIcon={<AtSign />}
            type="email"
            autoComplete="off"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setError(null);
            }}
            placeholder="person@example.com"
            disabled={isPicking}
          />
          <div className="user-lookup-actions">
            <Button type="submit" loading={isPicking} loadingLabel="" disabled={!query.trim()}>
              {isPicking ? null : <Search aria-hidden="true" />}
              {isPicking ? "Searching" : "Look up user"}
            </Button>
          </div>
        </form>
        {notice ? <Alert variant="info">{notice}</Alert> : null}
        {error ? (
          <div className="user-lookup-state error" role="alert">
            <AlertCircle aria-hidden="true" />
            {error}
          </div>
        ) : null}
        <NotCovered />
      </div>
    ) : (
      <GuardMessage warning icon={<AlertCircle aria-hidden="true" />}>
        Connect and successfully test Google Workspace for {organizationName ?? "this organization"}{" "}
        before starting an offboarding.
      </GuardMessage>
    );
  }

  // The panels below only exist while a user is open, so these handlers can rely on this user.
  const currentUser = user;
  const steps = withUnresolvedChanges(readSteps, (id) => pending[id] !== undefined);
  const summary = summarizeOffboarding(steps, skipped);
  const licenseReady = summary.views.every((view) => view.id === "license" || view.isHandled);
  const progressText = `${summary.doneCount} of ${summary.views.length} steps done, ${summary.skipped.length} skipped, ${summary.leftCount} left.`;
  const pendingTitles = OFFBOARDING_STEP_IDS.filter((id) => pending[id]).map(
    (id) => OFFBOARDING_STEP_TITLES[id]
  );

  function toggleSkip(id: OffboardingStepId) {
    const next = skipped.includes(id) ? skipped.filter((other) => other !== id) : [...skipped, id];
    setSkipped(next);
    writeOffboardingProgress(organizationId, currentUser.id, next);
  }

  function togglePanel(id: OffboardingStepId) {
    setMounted((current) => (current.includes(id) ? current : [...current, id]));
    setExpanded((current) =>
      current.includes(id) ? current.filter((other) => other !== id) : [...current, id]
    );
  }

  /**
   * These two panels reset themselves when the status or the unit changes. While their own change
   * is unresolved they keep the user it began with, so a read cannot throw away the confirmation.
   */
  function panelUser(id: OffboardingStepId): GoogleWorkspaceUser {
    return (id === "suspend" || id === "org_unit" ? pending[id] : null) ?? currentUser;
  }

  function readAfterChange(id: OffboardingStepId): Promise<unknown> {
    rereadSteps.current.add(id);
    return refreshAfterChange(id);
  }

  function handleUnresolvedChange(id: OffboardingStepId, unresolved: boolean) {
    setPending((current) => {
      if (unresolved) return { [id]: currentUser, ...current };
      const next = { ...current };
      delete next[id];
      return next;
    });
    if (id === "delegates") trackDelegateChange(unresolved);
    if (!unresolved && !rereadSteps.current.has(id)) void refreshAfterChange(id);
  }

  /** For the two panels that leave showing the outcome to their parent. */
  async function finishUserChange(id: "suspend" | "org_unit", message: string) {
    setOutcomes((current) => ({ ...current, [id]: message }));
    await readAfterChange(id);
  }

  async function handleChangeResolved(
    id: "suspend" | "org_unit",
    resolution: GoogleWorkspaceUserChangeResolutionResult
  ) {
    if (resolution.target_google_id === currentUser.id && resolution.observed_state === "user_absent") {
      leaveUser(`${resolution.message} Google no longer returns this user, so the offboarding was closed.`);
      return;
    }
    await finishUserChange(id, resolution.message);
  }

  function renderPanel(id: OffboardingStepId): ReactNode {
    const shared = { organizationId, user: panelUser(id), canMutate: true };
    const onChanged = () => void readAfterChange(id);
    const onUnresolvedChange = (unresolved: boolean) => handleUnresolvedChange(id, unresolved);
    switch (id) {
      case "delegates":
        return (
          <MailboxDelegates
            organizationId={organizationId}
            owner={shared.user}
            canMutate
            removeOnly
            onChanged={onChanged}
            onUnresolvedChange={onUnresolvedChange}
          />
        );
      case "suspend":
        return (
          <UserStatusManagement
            {...shared}
            connectorConfig={connectorConfig}
            onRefresh={() => finishUserChange(id, "Google confirmed the change to the account access.")}
            onChangeResolved={(resolution) => handleChangeResolved(id, resolution)}
            onUnresolvedChange={onUnresolvedChange}
          />
        );
      case "apps":
      case "app_passwords":
        return (
          <UserSecurity
            organizationId={organizationId}
            user={shared.user}
            sections={id}
            onChanged={onChanged}
            onUnresolvedChange={onUnresolvedChange}
          />
        );
      case "groups":
        return (
          <UserGroupRemoval
            {...shared}
            onChanged={onChanged}
            onUnresolvedChange={onUnresolvedChange}
          />
        );
      case "org_unit":
        return (
          <UserOrgUnitMove
            {...shared}
            connectorConfig={connectorConfig}
            onRefresh={() => finishUserChange(id, "Google confirmed the move.")}
            onChangeResolved={(resolution) => handleChangeResolved(id, resolution)}
            onUnresolvedChange={onUnresolvedChange}
          />
        );
      case "license":
        return (
          <UserLicenses
            {...shared}
            removeOnly
            onChanged={onChanged}
            onUnresolvedChange={onUnresolvedChange}
          />
        );
    }
  }

  function renderWarning(id: OffboardingStepId): ReactNode {
    if (id === "suspend" && steps.suspend.status === "open" && steps.delegates.status !== "done") {
      return (
        <Alert variant="warning" title="Delegates come first" role="note">
          {steps.delegates.status === "open"
            ? "This mailbox still has delegates."
            : "It is not certain that this mailbox has no delegates."}{" "}
          After the suspension they can no longer be seen or removed until the account is active again.
          You can still suspend now if security requires it.
        </Alert>
      );
    }
    if (id === "license") {
      return (
        <>
          <Alert variant="warning" title="Removing a license can delete data" role="note">
            Google can delete the mail, files and other data of the user after the license is removed.
            Transfer or export what you need first.
          </Alert>
          {licenseReady ? null : (
            <Alert variant="info" role="note">
              The license actions become available when all other steps are done or skipped.
            </Alert>
          )}
        </>
      );
    }
    return null;
  }

  return (
    <div className="offboarding">
      <p className="sr-only" aria-live="polite" aria-atomic="true">
        {summary.loading.length > 0 ? "Reading the current state from Google." : progressText}
      </p>

      <Card className="offboarding-card offboarding-user" aria-labelledby="offboarding-user-heading">
        <UserRound aria-hidden="true" />
        <div className="offboarding-user__identity">
          <h2 id="offboarding-user-heading" ref={userHeading} tabIndex={-1}>
            {user.full_name ?? "Name unavailable"}
          </h2>
          <span>{user.primary_email}</span>
        </div>
        <AccountBadge user={user} status={steps.suspend.status} />
        <div className="offboarding-user__actions">
          <Button variant="secondary" size="sm" onClick={refreshAll} disabled={!connectorReady}>
            <RefreshCw aria-hidden="true" /> Read everything again
          </Button>
          <Button
            variant="secondary"
            size="sm"
            aria-expanded={leaving?.to === "user"}
            onClick={() => setLeaving((current) => (current?.to === "user" ? null : { to: "user" }))}
          >
            Choose another user
          </Button>
        </div>
      </Card>

      {leaving ? (
        <Alert
          key={leaving.to === "group" ? leaving.email : "user"}
          variant="warning"
          title={leaving.to === "group" ? `Leave this page to open ${leaving.email}?` : "Leave this user?"}
        >
          {pendingTitles.length > 0 ? (
            <p>
              A change is still running or has an unknown outcome in: {pendingTitles.join(", ")}. Finish
              or resolve it first; after leaving you can no longer do that here.
            </p>
          ) : null}
          {leaving.to === "group" ? (
            <p>
              This page then forgets the organizational unit the user started in and the earlier check of
              the mailbox delegates. A suspended user&apos;s delegates cannot be checked again. Your
              skipped steps are kept, and every step is read again when you come back.
            </p>
          ) : pendingTitles.length === 0 ? (
            <p>Your skipped steps are forgotten.</p>
          ) : null}
          <div className="offboarding-actions">
            <Button
              variant="danger"
              size="sm"
              onClick={() => (leaving.to === "group" ? onOpenGroup(leaving.email) : leaveUser(null))}
            >
              {pendingTitles.length > 0
                ? "Leave anyway"
                : leaving.to === "group"
                  ? "Leave and open the group"
                  : "Leave this user"}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              // The question appears above the list of groups, possibly out of view.
              autoFocus={leaving.to === "group"}
              onClick={() => {
                setLeaving(null);
                if (leaving.to === "group") groupTrigger.current?.focus();
              }}
            >
              Stay
            </Button>
          </div>
        </Alert>
      ) : null}
      {connectorReady ? null : (
        <Alert variant="warning" title="Google Workspace is not connected">
          Nothing can be read or changed until the connection works again.
        </Alert>
      )}
      {isProtectedAdministrator(user) ? (
        <Alert variant="danger" title="Remove the administrator role first">
          {user.is_super_admin || user.is_delegated_admin
            ? "This user is an administrator."
            : "The administrator status of this user could not be verified."}{" "}
          WGASuite does not suspend or move administrators and does not remove their licenses.{" "}
          {isPlatformAdmin
            ? ""
            : "Their apps and app passwords can be removed only by a WGASuite platform administrator. "}
          Remove the role in the Google Admin console, then choose “Read everything again”.
        </Alert>
      ) : null}

      <Card className="offboarding-card" aria-labelledby="offboarding-overview-heading">
        <h2 id="offboarding-overview-heading">What is still attached</h2>
        <p>{progressText}</p>
        <ul className="offboarding-overview">
          {summary.views.map(({ id, status, isSkipped }) => (
            <li key={id}>
              <strong>{OFFBOARDING_STEP_TITLES[id]}</strong>
              <OffboardingStatusBadge status={status} skipped={isSkipped} />
              <span>{steps[id].summary}</span>
              {steps[id].items.length > 0 ? (
                <details>
                  <summary>
                    Show {steps[id].items.length} {steps[id].items.length === 1 ? "item" : "items"}
                    <span className="sr-only"> for {OFFBOARDING_STEP_TITLES[id]}</span>
                  </summary>
                  <ul>
                    {steps[id].items.map((item) => (
                      <li key={item.key}>
                        <span>
                          {item.label}
                          {item.detail ? <small> {item.detail}</small> : null}
                        </span>
                        {id === "groups" ? (
                          <Button
                            variant="ghost"
                            size="sm"
                            aria-label={`Open group ${item.label}`}
                            onClick={(event) => {
                              groupTrigger.current = event.currentTarget;
                              setLeaving({ to: "group", email: item.label });
                            }}
                          >
                            Open group <ExternalLink aria-hidden="true" />
                          </Button>
                        ) : null}
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </li>
          ))}
        </ul>
      </Card>

      <ol className="offboarding-steps" aria-label="Offboarding steps">
        {summary.views.map(({ id, state, status, isSkipped }, index) => {
          const title = OFFBOARDING_STEP_TITLES[id];
          const isLoading = status === "loading";
          const isLocked = id === "license" && !licenseReady;
          const isMounted = mounted.includes(id);
          const isOpen = expanded.includes(id);
          // Visible but not usable for a new change; an unresolved change can always be finished.
          const isInert = isLocked && !pending[id];
          const panelId = `offboarding-panel-${id}`;
          return (
            <li key={id}>
              <Card
                as="article"
                className="offboarding-card"
                aria-labelledby={`offboarding-step-${id}`}
                aria-busy={isLoading}
              >
                <div className="offboarding-step__heading">
                  <h3 id={`offboarding-step-${id}`}>
                    {index + 1}. {title}
                  </h3>
                  <OffboardingStatusBadge status={status} skipped={isSkipped} />
                </div>
                <p>{state.summary}</p>
                {state.detail ? <p className="offboarding-step__detail">{state.detail}</p> : null}
                <p className="offboarding-step__note">{STEP_NOTES[id]}</p>
                {renderWarning(id)}
                {outcomes[id] ? (
                  <Alert variant="info" title="Result of the last change">
                    {outcomes[id]} The status of this step comes from a new read.
                  </Alert>
                ) : null}
                <div className="offboarding-actions">
                  <Button
                    size="sm"
                    aria-expanded={isOpen}
                    aria-controls={isMounted ? panelId : undefined}
                    aria-label={`${isOpen ? "Hide" : "Show"} actions for ${title}`}
                    disabled={isLocked && !isMounted}
                    onClick={() => togglePanel(id)}
                  >
                    {isOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
                    {isOpen ? "Hide actions" : "Show actions"}
                  </Button>
                  <Button
                    variant="secondary"
                    size="sm"
                    aria-label={`Read ${title} again`}
                    disabled={!connectorReady || isLoading}
                    onClick={() => refreshStep(id)}
                  >
                    <RefreshCw aria-hidden="true" /> Read again
                  </Button>
                  {status !== "done" && !state.unresolved ? (
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={isSkipped ? `Undo skip of ${title}` : undefined}
                      aria-describedby={`offboarding-step-${id}`}
                      disabled={isLoading && !isSkipped}
                      onClick={() => toggleSkip(id)}
                    >
                      {isSkipped
                        ? "Undo skip"
                        : id === "org_unit"
                          ? "Keep the current unit"
                          : "Skip this step"}
                    </Button>
                  ) : null}
                </div>
                {isMounted ? (
                  <div
                    id={panelId}
                    className="offboarding-panel"
                    hidden={!isOpen}
                    {...(isInert ? { inert: "" } : {})}
                  >
                    {id === "delegates" && (user.suspended || status === "blocked") ? (
                      <Alert variant="info" role="note">
                        A list shown below was read earlier and may no longer be correct.
                      </Alert>
                    ) : null}
                    {renderPanel(id)}
                  </div>
                ) : null}
              </Card>
            </li>
          );
        })}
      </ol>

      {summary.isFinished ? (
        <Alert
          variant={summary.skipped.length > 0 ? "warning" : "success"}
          title={
            summary.skipped.length > 0
              ? `Finished with ${summary.skipped.length} skipped ${summary.skipped.length === 1 ? "step" : "steps"}`
              : "All steps are done"
          }
        >
          {summary.skipped.length > 0
            ? `${summary.doneCount} of ${summary.views.length} steps are done. Skipped: ${summary.skipped
                .map((id) => OFFBOARDING_STEP_TITLES[id])
                .join(", ")}.`
            : "Google showed nothing left to do for any step at the time of its read."}
        </Alert>
      ) : null}

      <NotCovered />
      <OffboardingReport
        organizationName={organizationName}
        user={user}
        steps={steps}
        skipped={skipped}
      />
    </div>
  );
}

function GuardMessage({
  icon,
  warning = false,
  children
}: {
  icon: ReactNode;
  warning?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="user-lookup">
      <div className={`user-lookup-state${warning ? " warning" : ""}`} role="status">
        {icon}
        <span>{children}</span>
      </div>
    </div>
  );
}

function AccountBadge({
  user,
  status
}: {
  user: GoogleWorkspaceUser;
  status: OffboardingStepStatus;
}) {
  if (status === "loading") return <Badge>Reading account status</Badge>;
  if (status === "unknown") return <Badge variant="warning">Account status unknown</Badge>;
  if (user.suspended) return <Badge variant="warning">Suspended</Badge>;
  return user.archived ? <Badge variant="warning">Archived</Badge> : <Badge variant="success">Active</Badge>;
}

function NotCovered() {
  return (
    <Card className="offboarding-card" aria-labelledby="offboarding-not-covered-heading">
      <h2 id="offboarding-not-covered-heading">Not part of this page</h2>
      <ul className="offboarding-not-covered">
        {OFFBOARDING_NOT_COVERED.map((item) => (
          <li key={item}>{item}</li>
        ))}
        <li>
          Resolving an earlier change with an unknown outcome; use “Resolve an earlier unknown user
          change” on the User lookup page
        </li>
      </ul>
    </Card>
  );
}
