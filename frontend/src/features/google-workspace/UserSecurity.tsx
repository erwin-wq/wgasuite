import { AlertCircle, Fingerprint, RefreshCw, Trash2, Unplug } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { getGoogleWorkspaceUserSecurity } from "../../api/client";
import { Button } from "../../components/ui/Button";
import { DataTable, type DataTableColumn } from "../../components/ui/DataTable";
import { Alert, Badge, ErrorState, Skeleton } from "../../components/ui/Feedback";
import type {
  GoogleWorkspaceAppPassword,
  GoogleWorkspaceOAuthToken,
  GoogleWorkspaceUser,
  GoogleWorkspaceUserSecurity,
  GoogleWorkspaceUserSecuritySection
} from "../../types";
import type { OffboardingPanelProps } from "./offboarding/offboardingContract";
import { UnconfirmedChangeNotice } from "./UnconfirmedChangeNotice";
import { securitySectionMessage, userSecurityErrorMessage } from "./userSecurityPresentation";
import { UserSecurityWriteDialog, type UserSecurityWriteTarget } from "./UserSecurityWriteDialog";
import { useUnresolvedReport } from "./useUnresolvedReport";

type UserSecuritySections = "all" | "apps" | "app_passwords";

interface UserSecurityProps extends Omit<OffboardingPanelProps, "removeOnly"> {
  organizationId: string;
  user: GoogleWorkspaceUser;
  /** Limits the panel to one list; the data of the other sections is then not shown. */
  sections?: UserSecuritySections;
}

const SECTION_COPY: Record<
  UserSecuritySections,
  { title: string; noun: string; intro: string; idle: string }
> = {
  all: {
    title: "Security",
    noun: "security",
    intro:
      "On-demand 2-Step Verification, connected apps, app passwords and backup codes. Loading changes nothing; revoking one app or deleting one app password is a separate, guarded step.",
    idle: "Load security to see this user's sign-in protections and connected apps. Nothing is changed."
  },
  apps: {
    title: "Connected apps",
    noun: "connected apps",
    intro:
      "Third-party apps with OAuth access to this account. Loading changes nothing; revoking one app is a separate, guarded step.",
    idle: "Load connected apps to see which apps can access this account. Nothing is changed."
  },
  app_passwords: {
    title: "App passwords",
    noun: "app passwords",
    intro:
      "App-specific passwords of this account. Loading changes nothing; deleting one app password is a separate, guarded step.",
    idle: "Load app passwords to see which ones exist for this account. Nothing is changed."
  }
};

function formatTimestamp(value: string | null, empty: string): string {
  if (!value) return empty;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return empty;
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(date);
}

function SectionUnavailable({ title, section }: { title: string; section: GoogleWorkspaceUserSecuritySection }) {
  return (
    <Alert variant={section.reason === "scope_missing" ? "warning" : "danger"} title={`${title} unavailable`}>
      {securitySectionMessage(section)}
    </Alert>
  );
}

function TwoStepVerification({ state }: { state: GoogleWorkspaceUserSecurity["two_step_verification"] }) {
  if (state.status !== "ok") return <SectionUnavailable title="2-Step Verification" section={state} />;
  return (
    <div className="user-security__badges" aria-label="2-Step Verification state">
      <Badge variant={state.enrolled ? "success" : "warning"}>
        {state.enrolled ? "2SV enrolled" : "2SV not enrolled"}
      </Badge>
      <Badge variant={state.enforced ? "info" : "neutral"}>
        {state.enforced ? "2SV enforced" : "2SV not enforced"}
      </Badge>
    </div>
  );
}

function ScopeList({ token }: { token: GoogleWorkspaceOAuthToken }) {
  const count = token.scopes.length;
  if (count === 0) return <span>No scopes</span>;
  const label = `${count} ${count === 1 ? "scope" : "scopes"}`;
  return (
    <details className="user-security__scopes">
      <summary>{label}</summary>
      <ul aria-label={`Scopes granted to ${token.display_text ?? token.client_id}`}>
        {token.scopes.map((scope) => (
          <li key={scope}><code>{scope}</code></li>
        ))}
      </ul>
    </details>
  );
}

export function UserSecurity({
  organizationId,
  user,
  sections = "all",
  onChanged,
  onUnresolvedChange
}: UserSecurityProps) {
  const [overview, setOverview] = useState<GoogleWorkspaceUserSecurity | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [action, setAction] = useState<UserSecurityWriteTarget | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dialogUnresolved, setDialogUnresolved] = useState(false);
  /** A submitted change got no usable answer and cannot be reconciled. */
  const [unanswered, setUnanswered] = useState(false);
  const actionTrigger = useRef<HTMLElement | null>(null);
  const controller = useRef<AbortController | null>(null);
  const sequence = useRef(0);

  useUnresolvedReport(dialogUnresolved || unanswered, onUnresolvedChange);

  const load = useCallback(async () => {
    const request = ++sequence.current;
    controller.current?.abort();
    const nextController = new AbortController();
    controller.current = nextController;
    setOverview(null);
    setError(null);
    setLoading(true);
    try {
      const result = await getGoogleWorkspaceUserSecurity(organizationId, user.id, nextController.signal);
      if (request !== sequence.current || nextController.signal.aborted) return;
      setOverview(result);
    } catch (caught) {
      if (request !== sequence.current || nextController.signal.aborted) return;
      setError(userSecurityErrorMessage(caught));
    } finally {
      if (request === sequence.current) setLoading(false);
    }
  }, [organizationId, user.id]);

  useEffect(() => {
    sequence.current += 1;
    controller.current?.abort();
    controller.current = null;
    setOverview(null);
    setError(null);
    setLoading(false);
    setAction(null);
    setNotice(null);
    setUnanswered(false);
    return () => controller.current?.abort();
  }, [organizationId, user.id]);

  const openAction = useCallback((trigger: HTMLElement, next: UserSecurityWriteTarget) => {
    actionTrigger.current = trigger;
    setNotice(null);
    setAction(next);
  }, []);

  const completeAction = useCallback((message: string) => {
    setAction(null);
    // Together with the rest: a later update would look like a second settled change.
    setDialogUnresolved(false);
    setNotice(message);
    void load();
    onChanged?.();
  }, [load, onChanged]);

  // One change at a time: an unresolved one stays selected until its outcome is known.
  const locked = action !== null;

  const tokenColumns = useMemo<readonly DataTableColumn<GoogleWorkspaceOAuthToken>[]>(() => [
    {
      id: "app",
      header: "App",
      cell: (token) => (
        <div className="user-security__app">
          <strong>{token.display_text ?? "Unnamed app"}</strong>
          <code>{token.client_id}</code>
        </div>
      )
    },
    {
      id: "type",
      header: "Type",
      cell: (token) => (
        <span>
          {token.native_app ? "Installed app" : "Web app"}
          {token.anonymous ? " · unregistered" : ""}
        </span>
      )
    },
    { id: "scopes", header: "Access", cell: (token) => <ScopeList token={token} /> },
    {
      id: "actions",
      header: "Actions",
      cell: (token) => {
        const label = token.display_text ?? token.client_id;
        return (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            aria-label={`Revoke ${label}`}
            disabled={locked}
            onClick={(event) =>
              openAction(event.currentTarget, {
                operation: "oauth_app_revoke",
                itemKey: token.client_id,
                label
              })
            }
          >
            <Unplug aria-hidden="true" /> Revoke
          </Button>
        );
      }
    }
  ], [locked, openAction]);

  const aspColumns = useMemo<readonly DataTableColumn<GoogleWorkspaceAppPassword>[]>(() => [
    { id: "name", header: "Name", cell: (asp) => asp.name ?? "Unnamed" },
    { id: "created", header: "Created", cell: (asp) => formatTimestamp(asp.creation_time, "Unknown") },
    { id: "used", header: "Last used", cell: (asp) => formatTimestamp(asp.last_time_used, "Never") },
    {
      id: "actions",
      header: "Actions",
      cell: (asp) => {
        const label = asp.name ?? `App password ${asp.code_id}`;
        return (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            aria-label={`Delete app password ${label}`}
            disabled={locked}
            onClick={(event) =>
              openAction(event.currentTarget, {
                operation: "app_password_delete",
                itemKey: String(asp.code_id),
                label
              })
            }
          >
            <Trash2 aria-hidden="true" /> Delete
          </Button>
        );
      }
    }
  ], [locked, openAction]);

  const copy = SECTION_COPY[sections];
  // Two single-section panels can be on one page, so the heading ID has to differ.
  const headingId = sections === "all" ? "user-security-heading" : `user-security-${sections}-heading`;
  const codeCount = overview?.backup_codes.available_count ?? null;

  return (
    <section
      className="user-detail-section user-admin-role-assignments user-security"
      aria-labelledby={headingId}
    >
      <div className="user-detail-section-heading user-admin-role-assignments__heading">
        <Fingerprint aria-hidden="true" />
        <div>
          <h4 id={headingId}>{copy.title}</h4>
          <p>{copy.intro}</p>
        </div>
        <Button type="button" variant="secondary" size="sm" disabled={loading} onClick={() => void load()}>
          <RefreshCw className={loading ? "spin" : ""} aria-hidden="true" />
          {`${overview || error ? "Refresh" : "Load"} ${copy.noun}`}
        </Button>
      </div>

      {notice ? (
        <Alert variant="success" title="Change applied">
          <span role="status">{notice}</span>
        </Alert>
      ) : null}
      {unanswered && onUnresolvedChange ? (
        <UnconfirmedChangeNotice onGiveUp={() => setUnanswered(false)} />
      ) : null}
      {loading ? (
        <div aria-busy="true">
          <span className="sr-only">Loading {sections === "all" ? "security settings" : copy.noun}.</span>
          <Skeleton lines={4} />
        </div>
      ) : null}
      {error ? (
        <ErrorState title={`${copy.title} unavailable`} actionLabel="Try again" onAction={() => void load()}>
          {error}
        </ErrorState>
      ) : null}
      {!loading && !error && !overview ? (
        <div className="user-admin-role-assignments__idle">
          <Fingerprint aria-hidden="true" />
          <p>{copy.idle}</p>
        </div>
      ) : null}

      {overview ? (
        <div className="user-admin-role-assignments__results user-security__results">
          {sections === "all" ? (
            <div className="user-security__block">
              <h5>2-Step Verification</h5>
              <TwoStepVerification state={overview.two_step_verification} />
            </div>
          ) : null}

          {sections !== "app_passwords" ? (
            <div className="user-security__block">
              {sections === "all" ? <h5>Connected apps</h5> : null}
              {overview.oauth_tokens.status === "ok" ? (
                <>
                  <DataTable<GoogleWorkspaceOAuthToken>
                    ariaLabel="Connected apps"
                    columns={tokenColumns}
                    rows={overview.oauth_tokens.items}
                    rowKey={(token) => token.client_id}
                    emptyTitle="No connected apps"
                    emptyDescription="Google reports no third-party app with OAuth access for this user."
                  />
                  {overview.oauth_tokens.truncated ? (
                    <p className="user-admin-role-assignments__uncertainty">
                      <AlertCircle aria-hidden="true" />
                      Only the first {overview.oauth_tokens.items.length} connected apps are shown.
                    </p>
                  ) : null}
                </>
              ) : (
                <SectionUnavailable title="Connected apps" section={overview.oauth_tokens} />
              )}
            </div>
          ) : null}

          {sections !== "apps" ? (
            <div className="user-security__block">
              {sections === "all" ? <h5>App passwords</h5> : null}
              {overview.app_passwords.status === "ok" ? (
                <>
                  <DataTable<GoogleWorkspaceAppPassword>
                    ariaLabel="App passwords"
                    columns={aspColumns}
                    rows={overview.app_passwords.items}
                    rowKey={(asp) => String(asp.code_id)}
                    emptyTitle="No app passwords"
                    emptyDescription="Google reports no app-specific password for this user."
                  />
                  {overview.app_passwords.truncated ? (
                    <p className="user-admin-role-assignments__uncertainty">
                      <AlertCircle aria-hidden="true" />
                      Only the first {overview.app_passwords.items.length} app passwords are shown.
                    </p>
                  ) : null}
                </>
              ) : (
                <SectionUnavailable title="App passwords" section={overview.app_passwords} />
              )}
            </div>
          ) : null}

          {sections === "all" ? (
            <div className="user-security__block">
              <h5>Backup codes</h5>
              {overview.backup_codes.status === "ok" && codeCount !== null ? (
                <p role="status">
                  {codeCount === 0
                    ? "No backup codes available."
                    : `${codeCount} backup ${codeCount === 1 ? "code" : "codes"} available.`}{" "}
                  Code values are never shown.
                </p>
              ) : (
                <SectionUnavailable title="Backup codes" section={overview.backup_codes} />
              )}
            </div>
          ) : null}
        </div>
      ) : null}
      <UserSecurityWriteDialog
        organizationId={organizationId}
        userId={user.id}
        primaryEmail={user.primary_email}
        target={action}
        restoreFocusRef={actionTrigger}
        onClose={() => setAction(null)}
        onCompleted={completeAction}
        onUnresolvedChange={setDialogUnresolved}
        onUnanswered={() => setUnanswered(true)}
      />
    </section>
  );
}
