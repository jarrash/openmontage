"""Stand-ins for tools whose module can't be imported.

When a third-party package is missing, the tool classes that need it never come
into existence, so the registry can't ask them for their name or capability.
This module reads those facts from source instead, letting preflight report the
tool as unavailable rather than dropping it (or every other tool) silently.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional

from tools.base_tool import (
    BaseTool,
    ResourceProfile,
    ToolResult,
    ToolRuntime,
    ToolStability,
    ToolStatus,
    ToolTier,
)

_ROOT = Path(__file__).resolve().parent.parent

INSTALL_COMMAND = "python -m pip install -r requirements.txt"

# Descriptive contract fields worth carrying over to a stand-in.
_FIELDS = frozenset({
    "name", "version", "tier", "stability", "runtime", "capability", "provider",
    "capabilities", "supports", "best_for", "not_good_for", "dependencies",
    "install_instructions", "resource_profile", "fallback", "fallback_tools",
    "agent_skills",
})
_ENUMS = {
    "ToolTier": ToolTier, "ToolRuntime": ToolRuntime, "ToolStability": ToolStability,
}


class UnavailableTool(BaseTool):
    """Reports a tool that exists in the source tree but can't be loaded."""

    def __init__(
        self, contract: dict[str, Any], missing_module: str, source: Path, module: str
    ) -> None:
        for field, value in contract.items():
            setattr(self, field, value)
        self.missing_module = missing_module
        self._source = source
        self._module = module
        dependency = f"python:{missing_module}"
        self.dependencies = [
            dependency, *(d for d in self.dependencies if d != dependency)
        ]
        self.install_instructions = " ".join(
            filter(None, [missing_package_hint(missing_module), self.install_instructions])
        )

    def get_status(self) -> ToolStatus:
        return ToolStatus.UNAVAILABLE

    def get_info(self) -> dict[str, Any]:
        info = super().get_info()
        info["module_path"] = self._module
        info["usage_location"] = str(self._source)
        info["setup_offer"] = {
            "kind": "python_package",
            "fix_complexity": "1-minute package install",
            "python_package": self.missing_module.partition(".")[0],
        }
        return info

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        return ToolResult(
            success=False, error=f"{self.name} is unavailable. {self.install_instructions}"
        )


def missing_package_hint(module: str) -> str:
    return f"Python module {module!r} is not installed. Run `{INSTALL_COMMAND}`."


def missing_third_party_module(
    exc: ModuleNotFoundError, package_name: str
) -> Optional[str]:
    """Name the uninstalled third-party module, or None if ``exc`` is a real bug.

    A missing module of our own, or of the standard library, can't be fixed by
    installing something, so the caller must let those propagate.
    """
    if not exc.name:
        return None
    top = exc.name.partition(".")[0]
    if top == package_name.partition(".")[0] or top in sys.stdlib_module_names:
        return None
    if (_ROOT / top).is_dir() or (_ROOT / f"{top}.py").is_file():
        return None
    return exc.name


def _static_value(node: ast.AST) -> Any:
    """Evaluate the literal forms contract fields use; ValueError otherwise."""
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in _ENUMS
    ):
        try:
            return _ENUMS[node.value.id][node.attr]
        except KeyError as exc:
            raise ValueError(str(exc)) from exc
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "ResourceProfile"
        and not node.args
    ):
        return ResourceProfile(
            **{kw.arg: ast.literal_eval(kw.value) for kw in node.keywords if kw.arg}
        )
    return ast.literal_eval(node)


def _own_contract(cls: ast.ClassDef) -> dict[str, Any]:
    contract: dict[str, Any] = {}
    for statement in cls.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target, value = statement.targets[0], statement.value
        elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
            target, value = statement.target, statement.value
        else:
            continue
        if isinstance(target, ast.Name) and target.id in _FIELDS:
            try:
                contract[target.id] = _static_value(value)
            except (ValueError, TypeError):
                continue  # computed at import time; keep the BaseTool default
    return contract


class ToolSourceIndex:
    """Class definitions of a package tree, resolvable without importing it."""

    def __init__(self, package_paths: Iterable[str]) -> None:
        self._by_file: dict[Path, dict[str, ast.ClassDef]] = {}
        self._by_name: dict[str, ast.ClassDef] = {}
        for package_path in package_paths:
            for path in sorted(Path(package_path).rglob("*.py")):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
                self._by_file[path.resolve()] = classes
                for name, node in classes.items():
                    self._by_name.setdefault(name, node)

    def contracts(self, source: Path) -> list[dict[str, Any]]:
        """Contracts of the named tools defined in ``source``."""
        local = self._by_file.get(source.resolve(), {})
        found = []
        for cls in local.values():
            contract = self._resolve(cls, local, frozenset())
            if contract and contract.get("name"):
                found.append(contract)
        return found

    def _resolve(
        self, cls: ast.ClassDef, local: dict[str, ast.ClassDef], seen: frozenset[str]
    ) -> Optional[dict[str, Any]]:
        """Merge fields down the inheritance chain; None if not a BaseTool."""
        inherited: dict[str, Any] = {}
        is_tool = False
        for base in reversed(cls.bases):
            name = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
            if name == "BaseTool":
                is_tool = True
                continue
            parent = local.get(name) or self._by_name.get(name)
            if parent is None or name in seen:
                continue
            fields = self._resolve(parent, local, seen | {cls.name, name})
            if fields is not None:
                is_tool = True
                inherited.update(fields)
        return {**inherited, **_own_contract(cls)} if is_tool else None
