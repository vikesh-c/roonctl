"""Where each AI agent keeps skills: one table, one row per platform.

Paths are templates. ``~`` is the home folder and ``{VAR|fallback}`` is the environment
variable VAR when it is set, else the fallback (which may nest another ``{...}``); an
unset, empty or relative value counts as unset. The env vars an agent honours are
therefore visible in its path. Rows were checked against each agent's own documentation
on ``FETCHED``; ``confidence`` is ``medium`` where that documentation was thin or the
product has been withdrawn. ``load_proven`` means that agent's own CLI listed the
installed skill on the release machine; every other row is path-only from its docs.

``kind: skill`` is an Agent Skills SKILL.md (frontmatter with name and description);
``file`` is the same body as plain Markdown for an agent with no skills support.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

FETCHED = "2026-12-04"
_SLOT = re.compile(r"\{([A-Z][A-Z0-9_]*)\|([^{}]*)\}")
_SHARED = "~/.agents/skills/roonctl/SKILL.md"

# Resolved once so the Windows row selection can be tested on any runner.
IS_WINDOWS = os.name == "nt"


@dataclass(frozen=True)
class Platform:
    id: str
    label: str
    path: str
    docs: tuple[str, ...]
    detect_dirs: tuple[str, ...] = ()
    detect_bins: tuple[str, ...] = ()
    kind: str = "skill"
    confidence: str = "high"
    note: str = ""
    after: str = ""
    archived: bool = False  # withdrawn product: `all` skips it; naming it still works
    load_proven: bool = False  # the agent's own loader listed this skill on the release machine
    fetched: str = FETCHED
    windows_path: str = ""  # empty: the Unix path above already works on Windows
    windows_detect_dirs: tuple[str, ...] = ()

    @property
    def env_vars(self) -> tuple[str, ...]:
        slots = re.findall(r"\{([A-Z][A-Z0-9_]*)\|", self.path + self.windows_path)
        return tuple(dict.fromkeys(slots))


PLATFORMS: tuple[Platform, ...] = (
    Platform(
        "hermes",
        "Hermes Agent",
        "{HERMES_HOME|~/.hermes}/skills/roonctl/SKILL.md",
        ("https://hermes-agent.nousresearch.com/docs/user-guide/features/skills",),
        ("{HERMES_HOME|~/.hermes}",),
        ("hermes",),
        note="a profile has its own HERMES_HOME, so each profile gets its own copy",
        load_proven=True,
    ),
    Platform(
        "claude",
        "Claude Code",
        "{CLAUDE_CONFIG_DIR|~/.claude}/skills/roonctl/SKILL.md",
        ("https://code.claude.com/docs/en/skills",),
        ("{CLAUDE_CONFIG_DIR|~/.claude}",),
        ("claude",),
    ),
    Platform(
        "cursor",
        "Cursor",
        "~/.cursor/skills/roonctl/SKILL.md",
        ("https://cursor.com/docs/context/skills",),
        ("~/.cursor",),
        ("cursor",),
        note="also reads ~/.agents/skills",
    ),
    Platform(
        "codex",
        "OpenAI Codex CLI",
        _SHARED,
        ("https://developers.openai.com/codex/skills",),
        ("{CODEX_HOME|~/.codex}",),
        ("codex",),
        note="reads user skills from ~/.agents/skills; CODEX_HOME moves ~/.codex only",
        load_proven=True,
    ),
    Platform(
        "agents",
        "Shared ~/.agents/skills",
        _SHARED,
        ("https://agentskills.io/client-implementation/adding-skills-support",),
        ("~/.agents",),
        note="the cross-client folder Codex, Cursor, Gemini CLI, Copilot, Cline, Kilo, Windsurf, Goose, Zed, "
        "Warp, pi, oh-my-pi, opencode, Grok and OpenClaw read; a convention, not part of the spec",
        load_proven=True,
    ),
    Platform(
        "antigravity",
        "Google Antigravity",
        "~/.gemini/config/skills/roonctl/SKILL.md",
        ("https://antigravity.google/docs/skills.md",),
        ("~/.gemini/config", "~/.gemini/antigravity-cli", "~/.gemini/antigravity"),
        ("agy",),
        note="does not read ~/.agents/skills; ~/.gemini alone is not a signal because Gemini CLI makes it",
    ),
    Platform(
        "openclaw",
        "OpenClaw",
        "{OPENCLAW_STATE_DIR|{OPENCLAW_HOME|~}/.openclaw}/skills/roonctl/SKILL.md",
        ("https://docs.openclaw.ai/tools/skills",),
        ("{OPENCLAW_STATE_DIR|{OPENCLAW_HOME|~}/.openclaw}",),
        ("openclaw",),
        load_proven=True,
    ),
    Platform(
        "grok-build",
        "Grok Build",
        "{GROK_HOME|~/.grok}/skills/roonctl/SKILL.md",
        ("https://docs.x.ai/build/features/skills-plugins-marketplaces",),
        ("{GROK_HOME|~/.grok}",),
        ("grok",),
        note="GROK_HOME moves the ~/.grok home; the docs name ~/.grok only",
        load_proven=True,
    ),
    Platform(
        "oh-my-pi",
        "oh-my-pi",
        "{PI_CODING_AGENT_DIR|~/.omp/agent}/skills/roonctl/SKILL.md",
        ("https://raw.githubusercontent.com/can1357/oh-my-pi/main/docs/skills.md",),
        ("~/.omp",),
        ("omp",),
        note="the omp CLI is @oh-my-pi/pi-coding-agent; the unscoped oh-my-pi package is a Pi extension",
        load_proven=True,
    ),
    Platform(
        "pi",
        "pi",
        "{PI_CODING_AGENT_DIR|~/.pi/agent}/skills/roonctl/SKILL.md",
        ("https://pi.dev",),
        ("~/.pi",),
        load_proven=True,
    ),
    Platform(
        "opencode",
        "opencode",
        "{XDG_CONFIG_HOME|~/.config}/opencode/skills/roonctl/SKILL.md",
        ("https://opencode.ai/docs/skills/",),
        ("{XDG_CONFIG_HOME|~/.config}/opencode", "~/.local/share/opencode"),
        ("opencode",),
        note="OPENCODE_CONFIG_DIR only adds a folder opencode also reads, so it does not move this install",
        load_proven=True,
    ),
    Platform(
        "gemini-cli",
        "Gemini CLI",
        "{GEMINI_CLI_HOME|~}/.gemini/skills/roonctl/SKILL.md",
        ("https://geminicli.com/docs/cli/skills/",),
        ("{GEMINI_CLI_HOME|~}/.gemini",),
        ("gemini",),
        load_proven=True,
    ),
    Platform(
        "github-copilot",
        "GitHub Copilot",
        "{COPILOT_HOME|~/.copilot}/skills/roonctl/SKILL.md",
        ("https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-skills",),
        ("{COPILOT_HOME|~/.copilot}",),
        ("copilot",),
    ),
    Platform(
        "windsurf",
        "Windsurf (Devin Desktop)",
        "~/.config/devin/skills/roonctl/SKILL.md",
        ("https://docs.devin.ai/cli/extensibility/skills/overview",),
        ("~/.config/devin", "~/.codeium/windsurf"),
        ("devin", "windsurf"),
        confidence="medium",
        note="rebranded to Devin Desktop; Windows keeps the global skill under %APPDATA%\\devin",
        # Devin's docs: "On Windows, use %APPDATA%\devin\skills\<name>\SKILL.md".
        windows_path="{APPDATA|~/.config}/devin/skills/roonctl/SKILL.md",
        windows_detect_dirs=("{APPDATA|~/.config}/devin", "~/.codeium/windsurf"),
    ),
    Platform(
        "cline",
        "Cline",
        "{CLINE_DIR|~/.cline}/skills/roonctl/SKILL.md",
        ("https://docs.cline.bot/customization/skills",),
        ("{CLINE_DIR|~/.cline}",),
        ("cline",),
    ),
    Platform(
        "roo-code",
        "Roo Code (archived)",
        "~/.roo/skills/roonctl/SKILL.md",
        ("https://docs.roocode.com/features/skills",),
        ("~/.roo",),
        confidence="medium",
        archived=True,
        note="the product was shut down on 2026-05-15 and the repository archived",
    ),
    Platform(
        "kilo-code",
        "Kilo Code",
        "~/.kilo/skills/roonctl/SKILL.md",
        ("https://kilo.ai/docs/customize/skills",),
        ("~/.kilo", "~/.kilocode", "~/.config/kilo"),
        ("kilo", "kilocode"),
    ),
    Platform(
        "continue",
        "Continue",
        "{CONTINUE_GLOBAL_DIR|~/.continue}/skills/roonctl/SKILL.md",
        ("https://github.com/continuedev/continue/blob/main/core/config/markdown/loadMarkdownSkills.ts",),
        ("{CONTINUE_GLOBAL_DIR|~/.continue}",),
        confidence="medium",
        note="skills loading is in the source but not in the documentation",
    ),
    Platform(
        "aider",
        "Aider",
        "~/.aider/roonctl-CONVENTIONS.md",
        ("https://aider.chat/docs/usage/conventions.html",),
        ("~/.aider",),
        ("aider",),
        kind="file",
        note="no skills support: a plain conventions file with the same body, never wired into your config",
        after="add it to Aider yourself: `read: [~/.aider/roonctl-CONVENTIONS.md]` in ~/.aider.conf.yml "
        "(a `read:` in a repo's .aider.conf.yml replaces the home one, so repeat it there), "
        "or run `aider --read ~/.aider/roonctl-CONVENTIONS.md`",
    ),
    Platform(
        "amp",
        "Amp",
        "~/.config/agents/skills/roonctl/SKILL.md",
        ("https://ampcode.com/docs/customize/skills",),
        ("~/.config/agents",),
    ),
    Platform(
        "goose",
        "Goose",
        _SHARED,
        (
            "https://raw.githubusercontent.com/aaif-goose/goose/main/documentation/docs/guides/context-engineering/using-skills.md",
        ),
        ("~/.config/goose",),
        note="goose skills list reads ~/.agents/skills here",
        load_proven=True,
    ),
    Platform(
        "zed",
        "Zed",
        _SHARED,
        ("https://raw.githubusercontent.com/zed-industries/zed/main/docs/src/ai/skills.md",),
        ("~/.config/zed",),
        ("zeditor", "zed"),
        note="flat layout only: a nested skill folder is not discovered",
        # Settings and AGENTS.md live under %APPDATA%\Zed on Windows (Zed docs);
        # skills themselves stay on the ~/.agents/skills convention.
        windows_detect_dirs=("{APPDATA|~/.config}/Zed",),
    ),
    Platform(
        "kiro",
        "Kiro",
        "~/.kiro/skills/roonctl/SKILL.md",
        ("https://kiro.dev/docs/skills/",),
        ("~/.kiro",),
        ("kiro-cli",),
    ),
    Platform(
        "qwen-code",
        "Qwen Code",
        "{QWEN_HOME|~/.qwen}/skills/roonctl/SKILL.md",
        ("https://raw.githubusercontent.com/QwenLM/qwen-code/main/docs/users/features/skills.md",),
        ("{QWEN_HOME|~/.qwen}",),
        ("qwen",),
    ),
    Platform(
        "crush",
        "Crush",
        "{CRUSH_SKILLS_DIR|{XDG_CONFIG_HOME|~/.config}/crush/skills}/roonctl/SKILL.md",
        ("https://github.com/charmbracelet/crush/blob/main/internal/config/load.go",),
        ("{XDG_CONFIG_HOME|~/.config}/crush", "~/.local/share/crush"),
        ("crush",),
        note="CRUSH_SKILLS_DIR replaces every default global skills folder",
    ),
    Platform(
        "factory-droid",
        "Factory Droid",
        "~/.factory/skills/roonctl/SKILL.md",
        ("https://docs.factory.ai/cli/configuration/skills",),
        ("~/.factory",),
        ("droid",),
    ),
    Platform(
        "junie",
        "JetBrains Junie",
        "{JUNIE_HOME|~/.junie}/skills/roonctl/SKILL.md",
        ("https://junie.jetbrains.com/docs/agent-skills.html",),
        ("{JUNIE_HOME|~/.junie}",),
        ("junie",),
    ),
    Platform(
        "augment",
        "Augment (Auggie)",
        "~/.augment/skills/roonctl/SKILL.md",
        ("https://docs.augmentcode.com/cli/skills",),
        ("~/.augment",),
        ("auggie",),
    ),
    Platform(
        "warp",
        "Warp",
        _SHARED,
        ("https://docs.warp.dev/agents/capabilities/skills/",),
        ("~/.warp", "~/.config/warp-terminal"),
        ("warp-terminal",),
    ),
    Platform(
        "trae",
        "Trae",
        "~/.trae/skills/roonctl/SKILL.md",
        ("https://docs.trae.ai/ide/skills",),
        ("~/.trae",),
        note="the .trae/skills folder wins over ~/.agents/skills when both hold the same name",
    ),
    Platform(
        "qoder",
        "Qoder",
        "~/.qoder/skills/roonctl/SKILL.md",
        ("https://docs.qoder.com/extensions/skills",),
        ("~/.qoder",),
        note="Qoder CLI shares the IDE's user-level skill folder",
    ),
    Platform(
        "letta-code",
        "Letta Code",
        "~/.letta/skills/roonctl/SKILL.md",
        ("https://docs.letta.com/configuration/skills",),
        ("~/.letta",),
        note="computer-scoped skills; also reads ~/.agents/skills",
    ),
    Platform(
        "mistral-vibe",
        "Mistral Vibe",
        "~/.vibe/skills/roonctl/SKILL.md",
        ("https://docs.mistral.ai/vibe/code/cli/skills",),
        ("~/.vibe",),
        note="also reads ~/.agents/skills",
    ),
)
BY_ID = {p.id: p for p in PLATFORMS}
IDS = tuple(BY_ID)


def expand(template: str) -> Path:
    """Resolve ``{VAR|fallback}`` slots innermost first, then ``~``. A variable that is
    empty, or is not an absolute path once ``~`` is expanded, counts as unset, so an
    install never lands relative to the working directory. A value is spliced in last,
    so ``{...}`` inside it is never read as another slot."""
    values: list[str] = []

    def pick(match: re.Match[str]) -> str:
        value = os.path.expanduser(os.environ.get(match.group(1), "").strip())
        if not os.path.isabs(value):
            return match.group(2)
        values.append(value)
        return f"\0{len(values) - 1}\0"

    while (resolved := _SLOT.sub(pick, template)) != template:
        template = resolved
    return Path(os.path.expanduser(re.sub(r"\0(\d+)\0", lambda m: values[int(m.group(1))], template)))


def path_template(platform: Platform) -> str:
    """The install path for this OS: the Windows override when one is documented."""
    return platform.windows_path if IS_WINDOWS and platform.windows_path else platform.path


def detect_dirs_for(platform: Platform) -> tuple[str, ...]:
    """Folders that prove this agent is installed on this OS."""
    if IS_WINDOWS and platform.windows_detect_dirs:
        return platform.detect_dirs + platform.windows_detect_dirs
    return platform.detect_dirs


def path_of(platform: Platform) -> Path:
    return expand(path_template(platform))


def detected(platform: Platform) -> bool:
    return any(expand(d).is_dir() for d in detect_dirs_for(platform)) or any(
        shutil.which(b) for b in platform.detect_bins
    )
