"""Tests for PackWrx dependency evaluation and Python hook execution."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from packwrx.engine.dependencies import evaluate_dependencies
from packwrx.engine.hooks import InstallContext, load_hooks
from packwrx.schema.manifest import DependencyRule, PackWrxManifest


def test_dependency_checks_command_and_env(monkeypatch) -> None:
    monkeypatch.setenv("PACKWRX_TEST_TOKEN", "present")
    rules = [
        DependencyRule(id="py", name="Python", platform="all", kind="command", target=Path(sys.executable).name, required=True),
        DependencyRule(id="env", name="Test Env", platform="all", kind="env", target="PACKWRX_TEST_TOKEN", required=True),
        DependencyRule(id="missing", name="Missing Cmd", platform="all", kind="command", target="definitely_missing_cmd_xyz_123", required=False),
        DependencyRule(id="other-os", name="Other OS", platform="linux" if os.name == "nt" else "windows", kind="command", target="never_checked", required=True),
    ]
    statuses = evaluate_dependencies(rules)
    assert statuses[0].satisfied is True
    assert statuses[1].satisfied is True
    assert statuses[2].satisfied is False
    assert statuses[3].skipped_for_platform is True


def test_custom_hooks_subclass_execution(tmp_path: Path) -> None:
    hook_file = tmp_path / "hooks" / "custom_hooks.py"
    hook_file.parent.mkdir(parents=True)
    hook_file.write_text(
        "from packwrx.engine.hooks import PackWrxHooks\n"
        "class MyHooks(PackWrxHooks):\n"
        "    def before_install(self, ctx):\n"
        "        ctx.log('before-hook')\n"
        "    def after_install(self, ctx):\n"
        "        (ctx.install_dir / 'hook.ok').write_text(str(ctx.custom_values.get('mode', '')), encoding='utf-8')\n",
        encoding="utf-8",
    )
    manifest = PackWrxManifest.model_validate(
        {
            "app": {"id": "com.example.hooktest", "name": "HookTest"},
            "payload": {"main_executable": "app.exe"},
            "hooks": {"script": "hooks/custom_hooks.py"},
        }
    )
    hooks, _ = load_hooks(manifest, tmp_path)
    logs: list[str] = []
    inst_dir = tmp_path / "installed"
    inst_dir.mkdir()
    ctx = InstallContext(
        manifest=manifest,
        bundle_dir=tmp_path,
        install_dir=inst_dir,
        custom_values={"mode": "turbo"},
        log_callback=logs.append,
    )
    hooks.before_install(ctx)
    hooks.after_install(ctx)
    assert "before-hook" in logs
    assert (inst_dir / "hook.ok").read_text(encoding="utf-8") == "turbo"
