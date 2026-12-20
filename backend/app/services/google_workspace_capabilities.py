from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from app.connectors.google_workspace_credentials import (
    DIRECTORY_DOMAIN_READONLY_SCOPE,
    DIRECTORY_GROUP_MEMBER_SCOPE,
    DIRECTORY_GROUP_READONLY_SCOPE,
    DIRECTORY_GROUP_WRITE_SCOPE,
    DIRECTORY_ORGUNIT_READONLY_SCOPE,
    DIRECTORY_ORGUNIT_WRITE_SCOPE,
    DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,
    DIRECTORY_USER_READONLY_SCOPE,
    DIRECTORY_USER_WRITE_SCOPE,
    GMAIL_DELEGATE_READ_SCOPE,
    GMAIL_DELEGATE_WRITE_SCOPE,
)

ProbeKind = Literal[
    "delegated_admin_get",
    "groups_list",
    "root_orgunit_children_list",
    "domains_list",
    "roles_list",
    "unsupported",
]


@dataclass(frozen=True)
class WorkspaceCapability:
    id: str
    module_name: str
    required_apis: tuple[str, ...]
    read_scopes: tuple[str, ...]
    write_scopes: tuple[str, ...]
    required_for_activation: bool
    verification_supported: bool
    verification_method: str | None
    verification_api_method: str | None
    probe_contract_version: str | None
    probe_kind: ProbeKind
    required_admin_privileges: tuple[str, ...]
    verification_evidence: str
    verification_limitations: str
    max_google_requests: int
    documentation_url: str

    def as_public_dict(self) -> dict[str, object]:
        value = asdict(self)
        value.pop("probe_kind")
        for field in (
            "required_apis",
            "read_scopes",
            "write_scopes",
            "required_admin_privileges",
        ):
            value[field] = list(value[field])
        return value


CAPABILITIES: tuple[WorkspaceCapability, ...] = (
    WorkspaceCapability(
        id="directory.users.read",
        module_name="Users",
        required_apis=("Admin SDK API",),
        read_scopes=(DIRECTORY_USER_READONLY_SCOPE,),
        write_scopes=(DIRECTORY_USER_WRITE_SCOPE,),
        required_for_activation=True,
        verification_supported=True,
        verification_method="Read the configured delegated administrator by primary email.",
        verification_api_method="admin.directory_v1.users.get",
        probe_contract_version="users-read-v1",
        probe_kind="delegated_admin_get",
        required_admin_privileges=("Users: Read",),
        verification_evidence=(
            "The configured delegated administrator was read successfully and Google's returned "
            "immutable customer ID matched the active connector."
        ),
        verification_limitations=(
            "Proves one minimal users.get request only. It does not prove Directory listing, "
            "user writes, or any other API or scope."
        ),
        max_google_requests=1,
        documentation_url=(
            "https://developers.google.com/workspace/admin/directory/reference/rest/v1/users/get"
        ),
    ),
    WorkspaceCapability(
        id="directory.groups.read",
        module_name="Groups",
        required_apis=("Admin SDK API",),
        read_scopes=(DIRECTORY_GROUP_READONLY_SCOPE,),
        write_scopes=(DIRECTORY_GROUP_MEMBER_SCOPE, DIRECTORY_GROUP_WRITE_SCOPE),
        required_for_activation=False,
        verification_supported=True,
        verification_method="Read at most one group from the verified customer.",
        verification_api_method="admin.directory_v1.groups.list",
        probe_contract_version="groups-read-v1",
        probe_kind="groups_list",
        required_admin_privileges=("Groups: Read",),
        verification_evidence=(
            "Google accepted one customer-scoped groups.list request, including an empty result."
        ),
        verification_limitations=(
            "Does not prove group details, direct-member reads, membership writes, or Groups "
            "Settings API access."
        ),
        max_google_requests=1,
        documentation_url=(
            "https://developers.google.com/workspace/admin/directory/reference/rest/v1/groups/list"
        ),
    ),
    WorkspaceCapability(
        id="directory.orgunits.read",
        module_name="Organizational units",
        required_apis=("Admin SDK API",),
        read_scopes=(DIRECTORY_ORGUNIT_READONLY_SCOPE,),
        write_scopes=(DIRECTORY_ORGUNIT_WRITE_SCOPE,),
        required_for_activation=False,
        verification_supported=True,
        verification_method="List immediate organizational units beneath the customer root.",
        verification_api_method="admin.directory_v1.orgunits.list",
        probe_contract_version="orgunits-read-v2",
        probe_kind="root_orgunit_children_list",
        required_admin_privileges=("Organizational Units: Read",),
        verification_evidence=(
            "Google accepted one customer-scoped list of immediate root OU children, including "
            "an empty result."
        ),
        verification_limitations=(
            "Does not retrieve the root resource, descendants below immediate children, user "
            "assignments, or any OU write access."
        ),
        max_google_requests=1,
        documentation_url=(
            "https://developers.google.com/workspace/admin/directory/reference/rest/v1/orgunits/get"
        ),
    ),
    WorkspaceCapability(
        id="directory.domains.read",
        module_name="Domains",
        required_apis=("Admin SDK API",),
        read_scopes=(DIRECTORY_DOMAIN_READONLY_SCOPE,),
        write_scopes=(),
        required_for_activation=False,
        verification_supported=True,
        verification_method="List domains for the verified customer.",
        verification_api_method="admin.directory_v1.domains.list",
        probe_contract_version="domains-read-v1",
        probe_kind="domains_list",
        required_admin_privileges=("Domains: Read",),
        verification_evidence=(
            "Google accepted one domains.list request for the immutable customer ID."
        ),
        verification_limitations=(
            "Does not prove domain-alias reads, domain mutations, DNS ownership, or a complete "
            "Domain-Wide Delegation grant inventory."
        ),
        max_google_requests=1,
        documentation_url=(
            "https://developers.google.com/workspace/admin/directory/reference/rest/v1/domains/list"
        ),
    ),
    WorkspaceCapability(
        id="directory.roles.read",
        module_name="Administrator roles",
        required_apis=("Admin SDK API",),
        read_scopes=(DIRECTORY_ROLE_MANAGEMENT_READONLY_SCOPE,),
        write_scopes=(),
        required_for_activation=False,
        verification_supported=True,
        verification_method="Read at most one administrator role from the verified customer.",
        verification_api_method="admin.directory_v1.roles.list",
        probe_contract_version="roles-read-v1",
        probe_kind="roles_list",
        required_admin_privileges=("Admin roles: Read",),
        verification_evidence=(
            "Google accepted one customer-scoped roles.list request, including an empty result."
        ),
        verification_limitations=(
            "Does not prove role-assignment listing, principal resolution, effective permissions, "
            "or role-management writes."
        ),
        max_google_requests=1,
        documentation_url=(
            "https://developers.google.com/workspace/admin/directory/reference/rest/v1/roles/list"
        ),
    ),
    WorkspaceCapability(
        id="gmail.delegation.read",
        module_name="Gmail delegations",
        required_apis=("Gmail API",),
        read_scopes=(GMAIL_DELEGATE_READ_SCOPE,),
        write_scopes=(GMAIL_DELEGATE_WRITE_SCOPE,),
        required_for_activation=False,
        verification_supported=False,
        verification_method=None,
        verification_api_method=None,
        probe_contract_version=None,
        probe_kind="unsupported",
        required_admin_privileges=("Gmail mailbox access for an explicitly selected owner",),
        verification_evidence="No generic tenant-wide Gmail diagnostic is performed.",
        verification_limitations=(
            "Delegate reads require impersonating an explicitly selected mailbox owner. WGASuite "
            "will not probe a mailbox merely to test connectivity."
        ),
        max_google_requests=0,
        documentation_url=(
            "https://developers.google.com/workspace/gmail/api/reference/rest/v1/"
            "users.settings.delegates/list"
        ),
    ),
)

CAPABILITY_BY_ID = {capability.id: capability for capability in CAPABILITIES}


def workspace_capability_manifest() -> dict[str, object]:
    required = sorted(
        {
            scope
            for capability in CAPABILITIES
            if capability.required_for_activation
            for scope in capability.read_scopes
        }
    )
    optional = sorted(
        {scope for capability in CAPABILITIES for scope in capability.write_scopes}
    )
    return {
        "capabilities": [capability.as_public_dict() for capability in CAPABILITIES],
        "required_read_scopes": required,
        "optional_write_scopes": optional,
        "google_cloud_console_url": "https://console.cloud.google.com/iam-admin/serviceaccounts",
        "domain_wide_delegation_url": "https://admin.google.com/ac/owl/domainwidedelegation",
        "documentation_url": "https://developers.google.com/workspace/guides/create-credentials",
    }
