"""Command modules load on first use, so a command pays only for what it runs."""

from __future__ import annotations

import subprocess
import sys
import textwrap


def _run(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv: this interpreter and an inline script
        [sys.executable, "-c", script], check=False, capture_output=True, text=True, timeout=30
    )


def test_command_modules_and_heavy_dependencies_load_lazily() -> None:
    script = textwrap.dedent(
        """
        import sys
        import roonctl.cli as cli
        from roonctl.cli import LAZY_COMMANDS, LAZY_MODULES

        def loaded():
            return {name for name in sys.modules if name.startswith("roonctl")}

        at_import = loaded()
        for unexpected in (
            "roonctl.cli.admin",
            "roonctl.cli.control",
            "roonctl.cli.live",
            "roonctl.cli.media",
            "roonctl.cli.playall",
            "roonctl.cli.read",
            "roonctl.cli.skillcmd",
            "roonctl.client",
            "roonctl.discovery",
            "roonctl.moo",
            "roonctl.tokens",
            "roonctl.resolve",
        ):
            assert unexpected not in at_import, unexpected
        assert "roonctl.config" in at_import  # every command reads configuration

        assert cli.app.commands.get("zones") is not None
        after_zones = loaded()
        assert "roonctl.cli.read" in after_zones
        assert "roonctl.cli.control" not in after_zones
        assert "roonctl.cli.playall" not in after_zones
        assert "roonctl.cli.live" not in after_zones
        assert "roonctl.discovery" not in after_zones

        names = list(cli.app.commands)
        after_all = loaded()
        for module in LAZY_MODULES:
            assert f"roonctl.cli.{module}" in after_all, module
        from roonctl.spec import COMMANDS

        top_level = {path.split()[0] for path in COMMANDS}
        assert set(names) == top_level
        assert set(LAZY_COMMANDS) == top_level
        print("ok")
        """
    )
    result = _run(script)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_command_order_does_not_depend_on_which_command_ran_first() -> None:
    first_script = textwrap.dedent(
        """
        import roonctl.cli as cli

        assert cli.app.commands.get("skill") is not None
        assert cli.app.commands.get("watch") is not None
        print(",".join(list(cli.app.commands)))
        """
    )
    second_script = textwrap.dedent(
        """
        import roonctl.cli as cli

        print(",".join(list(cli.app.commands)))
        """
    )
    first = _run(first_script)
    assert first.returncode == 0, first.stderr
    other = _run(second_script)
    assert other.returncode == 0, other.stderr
    assert first.stdout == other.stdout
    order = first.stdout.strip().split(",")
    assert order[0] == "discover"
    assert order.index("pause") < order.index("zones")
    direct_script = textwrap.dedent(
        """
        import roonctl.cli as cli
        import roonctl.cli.control

        print(",".join(list(cli.app.commands)))
        """
    )
    direct = _run(direct_script)
    assert direct.returncode == 0, direct.stderr
    assert direct.stdout == first.stdout
