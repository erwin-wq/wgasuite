"""Static guard: every guarded-mutation route opts into ``Cache-Control: no-store``.

``app.main`` adds no-store to every error response, but successful responses only carry it
when the endpoint calls ``no_store(response)``. Previews, reauthentication, execution,
reconciliation and resolution responses carry confirmation tokens, reauthentication grants,
correlation IDs or tenant state, so they must never be cached. Driving every route with
valid fixtures is impractical; the behaviour is covered per family by API tests, and this
guard catches a new or edited route that forgets the opt-in.
"""

from __future__ import annotations

import ast
import inspect
import sys
from functools import cache

from fastapi.routing import APIRoute

from app.api.v1.group_changes import group_changes_router
from app.api.v1.group_delete import group_delete_router
from app.api.v1.license_changes import license_changes_router
from app.api.v1.orgunit_delete import orgunit_delete_router
from app.api.v1.router import api_router
from app.api.v1.user_change_resolution import user_change_resolution_router
from app.api.v1.user_lifecycle import user_lifecycle_router
from app.api.v1.user_security_writes import user_security_writes_router

SENSITIVE_SUFFIXES = frozenset(
    {"preview", "execute", "reauthenticate", "reconcile", "resolve", "resolve-unknown"}
)
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Tenant removal hands out the manifest digest (plan) and approval state before execution.
EXTRA_SENSITIVE_PATHS = frozenset(
    {
        "/workspace-tenants/{tenant_id}/removal-plans",
        "/workspace-tenants/removal-plans/{plan_id}/approvals",
    }
)


def _write_routes() -> list[APIRoute]:
    return [
        route
        for route in [
            *api_router.routes,
            *user_lifecycle_router.routes,
            *user_change_resolution_router.routes,
            *license_changes_router.routes,
            *group_changes_router.routes,
            *group_delete_router.routes,
            *orgunit_delete_router.routes,
            *user_security_writes_router.routes,
        ]
        if isinstance(route, APIRoute) and route.methods & WRITE_METHODS
    ]


def _sensitive_routes() -> list[APIRoute]:
    routes = _write_routes()
    paths = {route.path for route in routes}
    sensitive = []
    for route in routes:
        parent, _, last = route.path.rpartition("/")
        if (
            last in SENSITIVE_SUFFIXES
            or "/unresolved-changes/" in route.path
            or route.path in EXTRA_SENSITIVE_PATHS
            # The execute route of a previewed workflow (``.../add`` next to ``.../add/preview``
            # or ``.../password/reset`` next to ``.../password/preview``).
            or f"{route.path}/preview" in paths
            or f"{parent}/preview" in paths
        ):
            sensitive.append(route)
    return sensitive


@cache
def _module_functions(module_name: str) -> dict[str, ast.FunctionDef]:
    tree = ast.parse(inspect.getsource(sys.modules[module_name]))
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}


def _calls(function: ast.FunctionDef) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]


def _calls_no_store_on_response(function: ast.FunctionDef) -> bool:
    return any(
        call.func.id == "no_store"  # type: ignore[attr-defined]
        and len(call.args) == 1
        and isinstance(call.args[0], ast.Name)
        and call.args[0].id == "response"
        for call in _calls(function)
    )


def _opts_into_no_store(module_name: str, endpoint_name: str) -> bool:
    functions = _module_functions(module_name)
    endpoint = functions[endpoint_name]
    if _calls_no_store_on_response(endpoint):
        return True
    # Thin endpoints may hand their Response to a shared helper in the same module.
    for call in _calls(endpoint):
        helper = functions.get(call.func.id)  # type: ignore[attr-defined]
        passes_response = any(
            keyword.arg == "response"
            and isinstance(keyword.value, ast.Name)
            and keyword.value.id == "response"
            for keyword in call.keywords
        )
        if helper is not None and passes_response and _calls_no_store_on_response(helper):
            return True
    return False


def test_sensitive_route_discovery_covers_known_families() -> None:
    paths = {route.path for route in _sensitive_routes()}
    prefix = "/organizations/{organization_id}/google-workspace"
    for expected in (
        f"{prefix}/groups/members/add/preview",
        f"{prefix}/groups/members/remove/preview",
        f"{prefix}/groups/members/add",
        f"{prefix}/groups/members/role/reconcile",
        f"{prefix}/groups/aliases/resolve-unknown",
        f"{prefix}/users/password/reset",
        f"{prefix}/users/delete/reauthenticate",
        f"{prefix}/users/unresolved-changes/resolve",
        f"{prefix}/users/changes/resolve-unknown",
        f"{prefix}/users/update/reconcile",
        f"{prefix}/users/licenses/changes/reauthenticate",
        f"{prefix}/users/licenses/changes/preview",
        f"{prefix}/users/licenses/changes/execute",
        f"{prefix}/users/licenses/changes/reconcile",
        f"{prefix}/users/licenses/changes/resolve-unknown",
        f"{prefix}/groups/create/reauthenticate",
        f"{prefix}/groups/create/preview",
        f"{prefix}/groups/create/execute",
        f"{prefix}/groups/update/preview",
        f"{prefix}/groups/update/execute",
        f"{prefix}/groups/changes/reconcile",
        f"{prefix}/groups/changes/resolve-unknown",
        f"{prefix}/groups/delete/check",
        f"{prefix}/groups/delete/reauthenticate",
        f"{prefix}/groups/delete/preview",
        f"{prefix}/groups/delete/execute",
        f"{prefix}/orgunits/delete/reauthenticate",
        f"{prefix}/orgunits/delete/preview",
        f"{prefix}/orgunits/delete/execute",
        f"{prefix}/orgunits/delete/reconcile",
        f"{prefix}/orgunits/delete/resolve-unknown",
        f"{prefix}/users/security/reauthenticate",
        f"{prefix}/users/security/preview",
        f"{prefix}/users/security/execute",
        f"{prefix}/users/security/reconcile",
        f"{prefix}/users/security/resolve-unknown",
        "/workspace-tenants/removal-plans/{plan_id}/execute",
    ):
        assert expected in paths
    # Read-only listings and lookups are not swept in by the preview-sibling rule.
    assert f"{prefix}/groups/members/list" not in paths
    assert f"{prefix}/users/aliases/inventory" not in paths


def test_every_sensitive_route_takes_a_response_and_sets_no_store() -> None:
    missing = []
    for route in _sensitive_routes():
        endpoint = route.endpoint
        if "response" not in inspect.signature(endpoint).parameters or not _opts_into_no_store(
            endpoint.__module__, endpoint.__name__
        ):
            missing.append(f"{sorted(route.methods)} {route.path} ({endpoint.__name__})")
    assert missing == []
