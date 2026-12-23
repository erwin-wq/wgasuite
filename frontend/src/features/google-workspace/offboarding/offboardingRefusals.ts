import type { ConnectorConfig, GoogleWorkspaceUser } from "../../../types";
import type { OffboardingStepId } from "./offboardingContract";

/** Who is working on the page and through which connection; known without a Google read. */
export interface OffboardingContext {
  connectorConfig: Pick<ConnectorConfig, "admin_subject_email" | "service_account_email"> | null;
  /** WGASuite address of the signed-in administrator. */
  actorEmail: string | null;
  isPlatformAdmin: boolean;
}

export const UNKNOWN_CONTEXT: OffboardingContext = {
  connectorConfig: null,
  actorEmail: null,
  isPlatformAdmin: false
};

/** Unknown administrator flags count as an administrator, as in the guarded workflows. */
export function isProtectedAdministrator(user: GoogleWorkspaceUser): boolean {
  return user.is_super_admin !== false || user.is_delegated_admin !== false;
}

/**
 * Why the guarded workflow behind a step will refuse this user, or null when nothing known here
 * stands in the way. The server decides; it also knows refusals that cannot be seen here.
 */
export function refusalReason(
  id: Exclude<OffboardingStepId, "delegates" | "groups">,
  user: GoogleWorkspaceUser,
  { connectorConfig, actorEmail, isPlatformAdmin }: OffboardingContext
): string | null {
  const addresses = [user.primary_email, ...user.aliases, ...user.non_editable_aliases].map((value) =>
    value.toLowerCase()
  );
  const isAccountOf = (email: string | null | undefined) =>
    Boolean(email) && addresses.includes(String(email).toLowerCase());
  const isSecurity = id === "apps" || id === "app_passwords";

  if (isAccountOf(connectorConfig?.admin_subject_email)) {
    return "WGASuite connects to Google through this administrator account, so it is protected. Connect another administrator first.";
  }
  if (isAccountOf(actorEmail)) {
    return "This is your own account, and WGASuite does not let you change it here. Ask another administrator.";
  }
  if (isAccountOf(connectorConfig?.service_account_email)) {
    return "This is the service identity of the connection to Google, so it is protected.";
  }
  if (isProtectedAdministrator(user) && !(isSecurity && isPlatformAdmin)) {
    return `This is an administrator account, or its administrator status could not be verified. Remove the administrator role in the Google Admin console first${
      isSecurity ? ", or ask a WGASuite platform administrator to do this step" : ""
    }.`;
  }
  if (user.archived) return "Archived users cannot be changed here. Use the Google Admin console.";
  if (user.deletion_time) return "Deleted users cannot be changed here.";
  if (id !== "suspend" && user.is_guest_user !== false) {
    return "This is a guest account, or its guest status could not be verified, so it cannot be changed here. Use the Google Admin console.";
  }
  return null;
}
