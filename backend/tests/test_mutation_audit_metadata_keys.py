"""Static guard: every mutation audit metadata key in the router must pass the validator.

``mutation_audit_metadata`` raises ``ValueError`` at runtime for a sensitive-looking key (for
example anything containing "password" or "token"). A mutation route that only hits that path
after a Google write returns HTTP 500 although Google accepted the change, so the keys are
checked statically for every call site, including metadata assembled in local variables.
"""

from __future__ import annotations

import ast
from pathlib import Path

from app.services.audit import is_sensitive_metadata_key

ROUTER = Path(__file__).resolve().parents[1] / "app" / "api" / "v1" / "router.py"


def _assigned_values(function: ast.AST) -> dict[str, list[ast.AST]]:
    values: dict[str, list[ast.AST]] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values.setdefault(target.id, []).append(node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if isinstance(node.target, ast.Name):
                values.setdefault(node.target.id, []).append(node.value)
    return values


def _subscript_keys(function: ast.AST, name: str) -> set[str]:
    keys: set[str] = set()
    for node in ast.walk(function):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if (
                isinstance(target, ast.Subscript)
                and isinstance(target.value, ast.Name)
                and target.value.id == name
                and isinstance(target.slice, ast.Constant)
                and isinstance(target.slice.value, str)
            ):
                keys.add(target.slice.value)
    return keys


def _value_nodes(expression: ast.AST) -> list[ast.AST]:
    """Nodes that can contribute mapping keys to the value of ``expression``.

    Attribute and subscript bases (``result.status``) and method calls on other objects only
    contribute values, never keys, so they are not followed.
    """

    found: list[ast.AST] = []
    pending = [expression]
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            continue
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                found.append(node.func)
            continue
        found.append(node)
        pending.extend(ast.iter_child_nodes(node))
    return found


def _metadata_keys(
    expression: ast.AST,
    function: ast.AST,
    module_functions: dict[str, ast.FunctionDef],
    seen: set[int] | None = None,
) -> set[str]:
    seen = seen if seen is not None else set()
    if id(expression) in seen:
        return set()
    seen.add(id(expression))
    assignments = _assigned_values(function)
    keys: set[str] = set()
    for node in _value_nodes(expression):
        if isinstance(node, ast.Dict):
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    keys.add(key.value)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            for value in assignments.get(node.id, []):
                keys |= _metadata_keys(value, function, module_functions, seen)
            keys |= _subscript_keys(function, node.id)
            helper = module_functions.get(node.id)
            if helper is not None and id(helper) not in seen:
                seen.add(id(helper))
                for returned in ast.walk(helper):
                    if isinstance(returned, ast.Return) and returned.value is not None:
                        keys |= _metadata_keys(returned.value, helper, module_functions, seen)
    return keys


def _collect_router_metadata_keys() -> tuple[int, dict[str, set[str]]]:
    tree = ast.parse(ROUTER.read_text())
    module_functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    call_sites = 0
    keys_by_function: dict[str, set[str]] = {}
    for function in module_functions.values():
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "mutation_audit_metadata"
            ):
                call_sites += 1
                for argument in node.args:
                    keys_by_function.setdefault(function.name, set()).update(
                        _metadata_keys(argument, function, module_functions)
                    )
    return call_sites, keys_by_function


def test_router_mutation_audit_metadata_keys_are_accepted_by_validator() -> None:
    call_sites, keys_by_function = _collect_router_metadata_keys()

    assert call_sites >= 75, "the static scan no longer finds the router call sites"
    rejected = {
        function: sorted(key for key in keys if is_sensitive_metadata_key(key))
        for function, keys in keys_by_function.items()
    }
    rejected = {function: keys for function, keys in rejected.items() if keys}
    assert rejected == {}
    assert "operation" in keys_by_function["_execute_user_password_operation"]


def test_static_scan_detects_sensitive_keys_in_local_metadata_variables() -> None:
    source = '''
def route():
    detail = {"correlation_id": 1}
    metadata = {"password_operation": "x", **(detail or {})}
    metadata["safe"] = True
    record(metadata=mutation_audit_metadata(metadata))
'''
    tree = ast.parse(source)
    function = tree.body[0]
    call = next(
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "mutation_audit_metadata"
    )
    keys = _metadata_keys(call.args[0], function, {})
    assert keys == {"correlation_id", "password_operation", "safe"}
    assert any(is_sensitive_metadata_key(key) for key in keys)
