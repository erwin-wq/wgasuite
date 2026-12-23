import type { LucideIcon } from "lucide-react";
import {
  Building2,
  Cable,
  Database,
  FolderTree,
  Globe2,
  KeyRound,
  LayoutDashboard,
  MailCheck,
  PanelsTopLeft,
  SearchCheck,
  ShieldCheck,
  UserRoundMinus,
  UserRoundSearch,
  UserRoundX,
  UsersRound
} from "lucide-react";

export type AppRouteId =
  | "overview"
  | "users"
  | "userLookup"
  | "deletedUsers"
  | "offboarding"
  | "groups"
  | "domains"
  | "adminRoles"
  | "licenses"
  | "orgUnits"
  | "delegations"
  | "connections"
  | "workspaceTenants"
  | "tenantOnboarding"
  | "customers"
  | "organizations"
  | "platform";

export type NavigationGroup = "workspace" | "directory" | "gmail" | "settings" | "administration";
// "tenant-admin" mirrors the backend's customer-administrator requirement (platform_admin or an
// active customer_admin membership); "tenant-operator" also admits customer users and support.
export type RouteAccess =
  | "authenticated"
  | "tenant"
  | "tenant-operator"
  | "tenant-admin"
  | "administration"
  | "platform";

export interface AppRouteDefinition {
  id: AppRouteId;
  path: string;
  title: string;
  shortTitle: string;
  description: string;
  breadcrumb: readonly string[];
  group: NavigationGroup;
  icon: LucideIcon;
  access: RouteAccess;
}

export const appRoutes = {
  overview: {
    id: "overview",
    path: "/overview",
    title: "Workspace overview",
    shortTitle: "Overview",
    description: "Manage your connected Google Workspace from one place.",
    breadcrumb: ["Workspace", "Overview"],
    group: "workspace",
    icon: LayoutDashboard,
    access: "authenticated"
  },
  users: {
    id: "users",
    path: "/directory/users",
    title: "User directory",
    shortTitle: "Users",
    description: "Browse the live Google Workspace user directory.",
    breadcrumb: ["Directory", "Users"],
    group: "directory",
    icon: UserRoundSearch,
    access: "tenant-operator"
  },
  userLookup: {
    id: "userLookup",
    path: "/directory/users/lookup",
    title: "Exact user lookup",
    shortTitle: "User lookup",
    description: "Find one user or alias without putting account data in the URL.",
    breadcrumb: ["Directory", "Users", "Lookup"],
    group: "directory",
    icon: SearchCheck,
    access: "tenant-operator"
  },
  deletedUsers: {
    id: "deletedUsers",
    path: "/directory/users/deleted",
    title: "Deleted users",
    shortTitle: "Deleted users",
    description: "Review recently deleted users and their estimated restore window.",
    breadcrumb: ["Directory", "Users", "Deleted"],
    group: "directory",
    icon: UserRoundX,
    access: "tenant-admin"
  },
  offboarding: {
    id: "offboarding",
    path: "/directory/users/offboarding",
    title: "Offboard a user",
    shortTitle: "Offboarding",
    description: "See what is still attached to one departing user and handle it step by step.",
    breadcrumb: ["Directory", "Users", "Offboarding"],
    group: "directory",
    icon: UserRoundMinus,
    access: "tenant-admin"
  },
  groups: {
    id: "groups",
    path: "/directory/groups",
    title: "Groups",
    shortTitle: "Groups",
    description: "Find Workspace groups and manage direct membership.",
    breadcrumb: ["Directory", "Groups"],
    group: "directory",
    icon: UsersRound,
    access: "tenant-operator"
  },
  domains: {
    id: "domains",
    path: "/directory/domains",
    title: "Domains",
    shortTitle: "Domains",
    description: "Review tenant domains and domain aliases from Google Directory.",
    breadcrumb: ["Directory", "Domains"],
    group: "directory",
    icon: Globe2,
    access: "tenant-operator"
  },
  adminRoles: {
    id: "adminRoles",
    path: "/directory/admin-roles",
    title: "Admin roles & assignments",
    shortTitle: "Admin roles",
    description: "Review Directory administrator roles and direct assignments.",
    breadcrumb: ["Directory", "Admin roles"],
    group: "directory",
    icon: ShieldCheck,
    access: "tenant-operator"
  },
  licenses: {
    id: "licenses",
    path: "/directory/licenses",
    title: "Licenses",
    shortTitle: "Licenses",
    description: "Review read-only license assignment counts per product and SKU.",
    breadcrumb: ["Directory", "Licenses"],
    group: "directory",
    icon: KeyRound,
    access: "tenant-operator"
  },
  orgUnits: {
    id: "orgUnits",
    path: "/directory/org-units",
    title: "Organizational units",
    shortTitle: "Organizational units",
    description: "Review and administer the tenant organizational-unit hierarchy.",
    breadcrumb: ["Directory", "Organizational units"],
    group: "directory",
    icon: FolderTree,
    access: "tenant-operator"
  },
  delegations: {
    id: "delegations",
    path: "/gmail/delegations",
    title: "Gmail delegations",
    shortTitle: "Delegations",
    description: "Look up a mailbox and manage delegates through the guarded workflow.",
    breadcrumb: ["Gmail", "Delegations"],
    group: "gmail",
    icon: MailCheck,
    access: "tenant-operator"
  },
  connections: {
    id: "connections",
    path: "/settings/connections",
    title: "Connections",
    shortTitle: "Connections",
    description: "Review connector health and manage authorized Google Workspace credentials.",
    breadcrumb: ["Settings", "Connections"],
    group: "settings",
    icon: Cable,
    access: "tenant"
  },
  workspaceTenants: {
    id: "workspaceTenants",
    path: "/administration/workspace-tenants",
    title: "Workspace tenants",
    shortTitle: "Workspace tenants",
    description: "Review tenant lifecycle, connection health, and verified identity evidence.",
    breadcrumb: ["Administration", "Workspace tenants"],
    group: "administration",
    icon: PanelsTopLeft,
    access: "authenticated"
  },
  tenantOnboarding: {
    id: "tenantOnboarding",
    path: "/administration/workspace-tenants/connect",
    title: "Connect a Workspace tenant",
    shortTitle: "Connect tenant",
    description: "Configure, verify, and activate a Google Workspace tenant securely.",
    breadcrumb: ["Administration", "Workspace tenants", "Connect tenant"],
    group: "administration",
    icon: Cable,
    access: "authenticated"
  },
  customers: {
    id: "customers",
    path: "/administration/customers",
    title: "Customers",
    shortTitle: "Customers",
    description: "Manage the customer contexts available to this platform.",
    breadcrumb: ["Administration", "Customers"],
    group: "administration",
    icon: Building2,
    access: "administration"
  },
  organizations: {
    id: "organizations",
    path: "/administration/organizations",
    title: "Organizations",
    shortTitle: "Organizations",
    description: "Manage organizations within the active customer context.",
    breadcrumb: ["Administration", "Organizations"],
    group: "administration",
    icon: Building2,
    access: "administration"
  },
  platform: {
    id: "platform",
    path: "/platform",
    title: "Platform administration",
    shortTitle: "Platform",
    description: "Read-only support and troubleshooting for authorized platform roles.",
    breadcrumb: ["Platform"],
    group: "administration",
    icon: Database,
    access: "platform"
  }
} satisfies Record<AppRouteId, AppRouteDefinition>;

export const routeList = Object.values(appRoutes);

export function findRoute(pathname: string): AppRouteDefinition | null {
  return routeList.find((route) => route.path === pathname) ?? null;
}

export const navigationGroupLabels: Record<NavigationGroup, string> = {
  workspace: "Workspace",
  directory: "Directory",
  gmail: "Gmail",
  settings: "Settings",
  administration: "Administration"
};
