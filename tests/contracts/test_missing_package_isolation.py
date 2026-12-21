"""A missing third-party package must only disable the tools that need it."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

from tools.base_tool import ToolRuntime, ToolStatus, ToolTier
from tools.tool_registry import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
MISSING = "openmontage_absent_pkg"

GOOD = """
from tools.base_tool import BaseTool, ToolResult

class Good(BaseTool):
    name = "good"
    capability = "speech"
    provider = "local"

    def execute(self, inputs):
        return ToolResult(success=True)
"""

SHARED_BASE = """
from tools.base_tool import BaseTool, ToolRuntime, ToolTier

class SpeechBase(BaseTool):
    capability = "speech"
    tier = ToolTier.VOICE
    runtime = ToolRuntime.API
    dependencies = ["env:SPEECH_KEY"]
"""


@pytest.fixture
def make_package(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    created = []

    def make(**modules: str) -> str:
        name = f"fake_tools_{uuid.uuid4().hex}"
        created.append(name)
        package = tmp_path / name
        package.mkdir()
        (package / "__init__.py").write_text("")
        for module, source in modules.items():
            source = textwrap.dedent(source).replace("PKG", name)
            (package / f"{module}.py").write_text(source)
        importlib.invalidate_caches()
        return name

    yield make
    for loaded in list(sys.modules):
        if loaded.partition(".")[0] in created:
            del sys.modules[loaded]


def broken_tool(import_line: str) -> str:
    return f"""
{import_line}
from PKG.shared import SpeechBase

class Broken(SpeechBase):
    name = "broken"
    provider = "acme"
    fallback_tools = ["good"]
    install_instructions = "Set SPEECH_KEY."

    def execute(self, inputs):
        raise AssertionError("must not run")
"""


def discover(package: str) -> ToolRegistry:
    registry = ToolRegistry()
    registry.discover(package)
    registry._discovered_packages.add("tools")  # keep reports to the fake package
    return registry


def test_only_the_affected_tool_becomes_unavailable(make_package):
    registry = discover(
        make_package(shared=SHARED_BASE, broken=broken_tool(f"import {MISSING}"), good=GOOD)
    )

    broken = registry.get("broken")
    assert broken.get_status() == ToolStatus.UNAVAILABLE
    # Read from source, including what the shared base class declares.
    assert (broken.capability, broken.provider) == ("speech", "acme")
    assert (broken.tier, broken.runtime) == (ToolTier.VOICE, ToolRuntime.API)
    assert registry.get("good").get_status() == ToolStatus.AVAILABLE
    assert registry.capability_coverage(["broken"]) == {
        "speech": {"available": 1, "total": 2}
    }
    assert registry.find_fallback("broken").name == "good"


def test_unavailable_tool_fails_with_the_fix_instead_of_running(make_package):
    registry = discover(
        make_package(shared=SHARED_BASE, broken=broken_tool(f"import {MISSING}"))
    )

    result = registry.get("broken").execute({})

    assert not result.success
    assert MISSING in result.error
    assert "pip install -r requirements.txt" in result.error
    assert registry.uncovered_capabilities(["broken"]) == ["speech"]


def test_preflight_names_tool_package_and_command(make_package):
    registry = discover(
        make_package(shared=SHARED_BASE, broken=broken_tool(f"import {MISSING}"))
    )

    summary = registry.provider_menu_summary()

    [warning] = summary["runtime_warnings"]
    assert "broken" in warning and MISSING in warning
    assert "pip install -r requirements.txt" in warning
    [offer] = summary["setup_offers"]
    assert offer["tool"] == "broken"
    assert offer["kind"] == "python_package"
    assert offer["python_package"] == MISSING
    assert "Set SPEECH_KEY." in offer["install_instructions"]
    json.dumps(registry.support_envelope())


def test_missing_package_in_a_private_helper_marks_its_tool(make_package):
    registry = discover(
        make_package(
            _helper=f"from {MISSING}.client import connect",
            shared=SHARED_BASE,
            broken=broken_tool("from PKG._helper import connect"),
        )
    )

    assert registry.get("broken").get_status() == ToolStatus.UNAVAILABLE
    [warning] = registry.provider_menu_summary()["runtime_warnings"]
    assert "broken" in warning


def test_missing_package_without_a_tool_is_still_reported(make_package):
    registry = discover(make_package(_helper=f"import {MISSING}", good=GOOD))

    assert registry.list_all() == ["good"]
    [warning] = registry.provider_menu_summary()["runtime_warnings"]
    assert MISSING in warning and "_helper" in warning


@pytest.mark.parametrize(
    ("source", "error"),
    [
        ("import PKG.not_there", ModuleNotFoundError),
        ("import tools.not_there", ModuleNotFoundError),
        ("import lib.not_there", ModuleNotFoundError),
        ("import xml.not_there", ModuleNotFoundError),
        ("from json import not_there", ImportError),
        ("raise RuntimeError('bug')", RuntimeError),
    ],
)
def test_real_bugs_still_fail_loudly(make_package, source, error):
    with pytest.raises(error):
        ToolRegistry().discover(make_package(bad=source))


def test_rediscovery_after_install_restores_the_real_tool(make_package, tmp_path):
    package = make_package(
        shared=SHARED_BASE,
        broken=broken_tool(f"import {MISSING}").replace(
            'raise AssertionError("must not run")', "return None"
        ),
    )
    registry = discover(package)
    installed = tmp_path / f"{MISSING}.py"
    installed.write_text("")
    importlib.invalidate_caches()
    try:
        registry.discover(package)
        assert type(registry.get("broken")).__name__ == "Broken"
        assert registry.provider_menu_summary()["runtime_warnings"] == []
    finally:
        sys.modules.pop(MISSING, None)


# websockets is the package whose absence used to break the whole registry;
# requests is imported by the most tools, several through shared bases.
@pytest.mark.parametrize("package", ["websockets", "requests"])
def test_real_tool_tree_survives_a_missing_package(package):
    script = textwrap.dedent(
        """
        import importlib.abc, json, sys
        blocked = sys.argv[1]

        class Block(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path=None, target=None):
                if name.partition(".")[0] == blocked:
                    raise ModuleNotFoundError(f"No module named {name!r}", name=name)

        sys.meta_path.insert(0, Block())
        from lib.unavailable_tool import UnavailableTool
        from tools.tool_registry import registry
        registry.discover()
        print(json.dumps({
            "all": sorted(registry.list_all()),
            "affected": sorted(
                n for n in registry.list_all()
                if isinstance(registry.get(n), UnavailableTool)
            ),
            "missing": registry.missing_packages(),
        }))
        """
    )
    run = subprocess.run(
        [sys.executable, "-c", script, package],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True, text=True, timeout=120,
    )
    assert run.returncode == 0, run.stderr
    report = json.loads(run.stdout.splitlines()[-1])

    full = ToolRegistry()
    full.discover()
    assert report["all"] == sorted(full.list_all())  # nothing vanishes
    assert "realtime_audio" in report["affected"]
    if package == "websockets":
        assert report["affected"] == ["realtime_audio"]
    assert list(report["missing"]) == [package]
