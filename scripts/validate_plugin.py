#!/usr/bin/env python3
"""Validate the intentionally small Stacktrace host integration surface."""

from __future__ import annotations

import json
import re
import stat
import sys
from pathlib import Path
from typing import Any, NoReturn

ROOT = Path(__file__).resolve().parents[1]


def fail(message: str) -> NoReturn:
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(1)


def load_json(relative: str) -> Any:
    path = ROOT / relative
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail(f"missing {relative}")
    except json.JSONDecodeError as error:
        fail(f"invalid JSON in {relative}: {error}")


def main() -> int:
    manifest = load_json(".claude-plugin/plugin.json")
    if not isinstance(manifest, dict) or manifest.get("name") != "stacktrace":
        fail("plugin manifest must name stacktrace")
    marketplace = load_json(".claude-plugin/marketplace.json")
    hooks = load_json("hooks/hooks.json")
    monitors = load_json("monitors/monitors.json")
    codex = load_json(".codex-plugin/plugin.json")
    if codex != {"name": "stacktrace", "version": manifest.get("version"), "description": "Hook-visible MCP policy admission through the installed Stacktrace CLI.", "hooks": "./hooks/codex.json"}:
        fail("Codex must select its own hooks and mirror the shared release version")
    codex_hooks = load_json("hooks/codex.json")
    # Every host's SessionStart runs the one session start script for 15 seconds (ADR-0013).
    expected_codex = {
        "SessionStart": [{"hooks": [{"type": "command", "command": 'sh "${PLUGIN_ROOT}/scripts/session_start.sh" --agent-kind codex', "timeout": 15}]}],
        # A decision can wait on the policy engine's model round (stacktrace
        # ENGINE_TIMEOUT, 25 s); a shorter hook timeout lets the call through.
        "PreToolUse": [{"hooks": [{"type": "command", "command": 'sh "${PLUGIN_ROOT}/scripts/policy_hook.sh" admit --agent-kind codex', "timeout": 40}], "matcher": "^(mcp__.*|Bash|apply_patch)$"}],
        # Sends an MCP or shell result for injection marking, and never decides (stacktrace ADR-0281).
        "PostToolUse": [{"hooks": [{"type": "command", "command": 'sh "${PLUGIN_ROOT}/scripts/policy_hook.sh" admit --agent-kind codex', "timeout": 5}], "matcher": "^(mcp__.*|Bash)$"}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": 'sh "${PLUGIN_ROOT}/scripts/policy_hook.sh" admit --agent-kind codex', "timeout": 40}]}],
        # A finished turn, for custom rules on the agent's reply (stacktrace ADR-0232).
        "Stop": [{"hooks": [{"type": "command", "command": 'sh "${PLUGIN_ROOT}/scripts/policy_hook.sh" admit --agent-kind codex', "timeout": 40}]}],
    }
    if codex_hooks != {"hooks": expected_codex}:
        fail("Codex hooks must delegate registration to the session start script and MCP admission to the failure wrapper")
    cursor = load_json(".cursor-plugin/plugin.json")
    # Cursor auto-discovers every skills/*/SKILL.md when the field is absent; an
    # explicit empty list keeps Claude-only skills out of the Cursor surface.
    if cursor != {"name": "stacktrace", "version": manifest.get("version"), "description": "Stacktrace policy checks for Cursor prompts, shell commands, file writes, deletes, reads and MCP calls, through the installed Stacktrace CLI.", "hooks": "./hooks/cursor.json", "skills": []}:
        fail("Cursor must select its own hooks, disable skill auto-discovery, and mirror the shared release version")
    # Cursor runs plugin hooks from the plugin root, and fails open without failClosed.
    # sessionStart gets a longer timeout so registration survives daemon recovery (ADR-0009).
    expected_cursor = {
        "sessionStart": [{"command": "sh ./scripts/session_start.sh --agent-kind cursor", "timeout": 15}],
        # Built-in calls reach the CLI with their input, for a detection block (ADR-0016).
        # Never `MCP:`: beforeMCPExecution names the server, which preToolUse does not.
        "preToolUse": [{"command": "sh ./scripts/policy_hook.sh admit --agent-kind cursor", "timeout": 5, "matcher": "^(Shell|Write|Delete|Read)$"}],
        "beforeMCPExecution": [{"command": "sh ./scripts/policy_hook.sh admit --agent-kind cursor", "timeout": 5}],
        "beforeSubmitPrompt": [{"command": "sh ./scripts/policy_hook.sh admit --agent-kind cursor", "timeout": 5}],
    }
    if load_json("hooks/cursor.json") != {"version": 1, "hooks": expected_cursor}:
        fail("Cursor hooks must delegate registration to the session start script, and built-in call, MCP and prompt admission to the failure wrapper")

    # Devin installs the `devin` folder (ADR-0012). Its manifest has no hooks
    # field: Devin reads `hooks.json` at the plugin root. The folder carries its
    # own copies of the two scripts, so it works when Devin stages it alone.
    if load_json("devin/.devin-plugin/plugin.json") != {"name": "stacktrace", "version": manifest.get("version"), "description": "Hook-visible MCP policy admission through the installed Stacktrace CLI."}:
        fail("Devin must name the plugin and mirror the shared release version")
    expected_devin = {
        "SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": 'sh "${PLUGIN_ROOT}/scripts/session_start.sh" --agent-kind devin', "timeout": 15}]}],
        "PreToolUse": [{"matcher": "^(mcp__.+|mcp_call_tool|exec|write_to_process|read|write|edit|apply_patch|notebook_read|notebook_edit|grep|glob|find_file_by_name|code_search|webfetch|web_search)$", "hooks": [{"type": "command", "command": 'sh "${PLUGIN_ROOT}/scripts/policy_hook.sh" admit --agent-kind devin', "timeout": 5}]}],
        "UserPromptSubmit": [{"matcher": "", "hooks": [{"type": "command", "command": 'sh "${PLUGIN_ROOT}/scripts/policy_hook.sh" admit --agent-kind devin', "timeout": 5}]}],
    }
    if load_json("devin/hooks.json") != expected_devin:
        fail("Devin hooks must delegate registration to the session start script, and MCP and prompt admission to the failure wrapper")
    for script in ("policy_hook.sh", "session_start.sh"):
        copy = ROOT / "devin" / "scripts" / script
        if not copy.is_file() or copy.read_bytes() != (ROOT / "scripts" / script).read_bytes():
            fail(f"devin/scripts/{script} must be an exact copy of scripts/{script}")
    # Devin loads an AGENTS.md, rules/ and skills/ in the plugin root into every
    # session, so nothing else may join the folder.
    devin_files = sorted(str(path.relative_to(ROOT / "devin")) for path in (ROOT / "devin").rglob("*") if path.is_file())
    if devin_files != [".devin-plugin/plugin.json", "hooks.json", "scripts/policy_hook.sh", "scripts/session_start.sh"]:
        fail(f"the Devin folder must hold only its manifest, hooks and two scripts, found {devin_files}")

    # Pi installs this repository as a Pi package (`pi install git:…@v<release>`).
    # Its manifest loads the one extension and nothing else, so the skills and
    # prompts here never reach Pi.
    if load_json("package.json") != {"name": "stacktrace", "version": manifest.get("version"), "private": True, "description": "Hook-visible policy admission through the installed Stacktrace CLI.", "keywords": ["pi-package"], "pi": {"extensions": ["./pi/stacktrace.ts"], "skills": [], "prompts": [], "themes": []}}:
        fail("The Pi package must load only pi/stacktrace.ts and mirror the shared release version")
    # The Pi extension and the OpenCode plugin keep their unreplaced marker, which
    # makes each run `scripts/policy_hook.sh` beside it.
    for host, folder in (("Pi", "pi"), ("OpenCode", "opencode")):
        files = sorted(str(path.relative_to(ROOT / folder)) for path in (ROOT / folder).rglob("*") if path.is_file())
        if files != ["stacktrace.ts"]:
            fail(f"the {folder} folder must hold only stacktrace.ts, found {files}")
        source = (ROOT / folder / "stacktrace.ts").read_text(encoding="utf-8")
        if source.count('"__STACKTRACE_HOOKS__"') != 1 or '"../scripts/policy_hook.sh"' not in source:
            fail(f"the {host} hook must keep its marker and reach scripts/policy_hook.sh beside it")

    version = manifest.get("version")
    semver_number = r"(?:0|[1-9][0-9]*)"
    if not isinstance(version, str) or not re.fullmatch(
        rf"{semver_number}\.{semver_number}\.{semver_number}", version
    ):
        fail("plugin manifest must carry a semver version; bump it on every release "
             "or installed copies never see the change")
    if manifest.get("experimental") != {"monitors": "./monitors/monitors.json"}:
        fail("plugin manifest must reference only the monitor declaration")

    plugins = marketplace.get("plugins") if isinstance(marketplace, dict) else None
    entry = (
        plugins[0]
        if isinstance(plugins, list) and len(plugins) == 1 and isinstance(plugins[0], dict)
        else {}
    )
    source = entry.get("source")
    sha = source.get("sha") if isinstance(source, dict) else None
    # The entry's display fields are validated for shape only, not pinned to a
    # commit's plugin.json: the marketplace sha stays fixed across ordinary
    # development commits, so comparing against the working tree would force
    # publishing unreleased metadata or fail CI on an unrelated edit.
    author = entry.get("author")
    display_fields_valid = (
        isinstance(entry.get("displayName"), str) and entry.get("displayName")
        and isinstance(entry.get("description"), str) and entry.get("description")
        and isinstance(author, dict) and isinstance(author.get("name"), str) and author.get("name")
        and isinstance(entry.get("homepage"), str) and entry.get("homepage")
        and isinstance(entry.get("repository"), str) and entry.get("repository")
        and isinstance(entry.get("keywords"), list) and entry.get("keywords")
        and all(isinstance(keyword, str) and keyword for keyword in entry.get("keywords"))
    )
    expected_keys = {
        "name", "source", "displayName", "description", "author",
        "homepage", "repository", "keywords",
    }
    if (
        not isinstance(marketplace, dict)
        or marketplace.get("name") != "stacktrace"
        or entry.get("name") != "stacktrace"
        or set(entry) != expected_keys
        or not isinstance(source, dict)
        or source.get("source") != "url"
        or source.get("url") != "https://github.com/stacktrace-ai/stacktrace-plugin.git"
        or "ref" in source
        or not isinstance(sha, str)
        or re.fullmatch(r"[0-9a-f]{40}", sha) is None
        or not display_fields_valid
    ):
        fail("marketplace must pin the official stacktrace plugin to an exact commit "
             "and carry well-formed display fields")
    # Cursor refuses a sha-pinned commit whose tree holds a url-source catalog,
    # which every release carries, so users pin a release tag instead (ADR-0011).
    if load_json(".cursor-plugin/marketplace.json") != {
        "name": "stacktrace",
        "owner": {"name": "Stacktrace AI"},
        "plugins": [{"name": "stacktrace", "source": "./"}],
    }:
        fail("Cursor marketplace must list only this repository's root plugin")

    if monitors != [
        {
            "name": "stacktrace-alerts",
            "command": 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/subscribe.sh"',
            "description": "Stacktrace findings for this Claude session, including Session cost",
        }
    ]:
        fail("plugin must declare exactly one direct Stacktrace session monitor")

    configured = hooks.get("hooks") if isinstance(hooks, dict) else None
    if not isinstance(configured, dict) or set(configured) != {"SessionStart", "PreToolUse", "PostToolUse", "PostToolUseFailure", "UserPromptExpansion", "UserPromptSubmit", "Stop"}:
        fail("hooks must contain SessionStart guidance, the four synchronous admission events and PostToolUse marking")
    expected_start = {"hooks": [{
        "type": "command",
        "command": 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/session_start.sh" --agent-kind claude-code 2>/dev/null || true',
        "timeout": 15,
        "onFailure": "continue",
    }]}
    if configured["SessionStart"] != [expected_start]:
        fail("SessionStart must teach notifications and delegate registration to the CLI")

    for event in ("PreToolUse", "PostToolUse", "PostToolUseFailure", "UserPromptExpansion", "UserPromptSubmit", "Stop"):
        expected_group = {
            "hooks": [{
                "type": "command",
                "command": 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/policy_hook.sh" admit 2>/dev/null || true',
                # A tool call, a prompt or a finished turn can wait on the
                # policy engine's model round (stacktrace ENGINE_TIMEOUT, 25 s);
                # a shorter hook timeout lets it through unjudged.
                "timeout": 40 if event in ("PreToolUse", "UserPromptSubmit", "Stop") else 5,
                "onFailure": "continue",
            }],
        }
        if event == "PreToolUse":
            # Read, Grep and Glob carry the paths stacktrace ADR-0193 reads.
            expected_group["matcher"] = (
                "^(mcp__.*|Skill|Agent|Task|Bash|PowerShell|Monitor|Read|Grep|Glob|Write|Edit|MultiEdit|NotebookEdit|WebFetch|WebSearch)$"
            )
        if event in ("PostToolUse", "PostToolUseFailure"):
            # The results that bring untrusted text, for injection marking
            # (stacktrace ADR-0223). A failed call's text can carry a mark
            # too. Neither blocks nor prints.
            expected_group["matcher"] = (
                "^(mcp__.*|Read|Grep|Glob|Bash|Monitor|PowerShell|WebFetch|WebSearch|Agent|Task|TaskOutput|SubagentHandback|ReadMcpResourceTool|ListMcpResourcesTool|LSP)$"
            )
        if configured[event] != [expected_group]:
            fail(f"{event} must use bounded synchronous admission that continues on failure")

    if not (ROOT / "scripts" / "policy_hook.sh").is_file():
        fail("scripts/policy_hook.sh must normalize failed CLI exits")

    expected_skills = {"findings", "status"}
    skills_root = ROOT / "skills"
    observed_skills = {
        path.name
        for path in skills_root.iterdir()
        if path.is_dir() and (path / "SKILL.md").is_file()
    }
    if observed_skills != expected_skills:
        fail(f"expected skills {sorted(expected_skills)}, found {sorted(observed_skills)}")

    guidance = ROOT / "scripts" / "session_start.sh"
    if not guidance.is_file() or not guidance.stat().st_mode & stat.S_IXUSR:
        fail("scripts/session_start.sh must exist and be executable")

    forbidden = [ROOT / ".mcp.json", ROOT / "settings.json", ROOT / "bin"]
    present = [path.name for path in forbidden if path.exists()]
    if present:
        fail(f"unexpected plugin-owned runtime surfaces: {', '.join(present)}")

    print("plugin scaffold ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
