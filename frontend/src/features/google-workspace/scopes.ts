export const DIRECTORY_USER_READONLY_SCOPE =
  "https://www.googleapis.com/auth/admin.directory.user.readonly";

export const DIRECTORY_USER_WRITE_SCOPE =
  "https://www.googleapis.com/auth/admin.directory.user";

export const DIRECTORY_ORGUNIT_READONLY_SCOPE =
  "https://www.googleapis.com/auth/admin.directory.orgunit.readonly";

export const DIRECTORY_DOMAIN_READONLY_SCOPE =
  "https://www.googleapis.com/auth/admin.directory.domain.readonly";

export const DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE =
  "https://www.googleapis.com/auth/admin.directory.rolemanagement.readonly";

// Enterprise License Manager has no read-only scope; WGASuite only issues license reads with it.
export const LICENSING_SCOPE = "https://www.googleapis.com/auth/apps.licensing";

// DIR-003.7: read-only ChromeOS device scope, used only to prove an OU has no devices before delete.
export const CHROMEOS_DEVICE_READONLY_SCOPE =
  "https://www.googleapis.com/auth/admin.directory.device.chromeos.readonly";
