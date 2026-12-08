"""`RepoConfigSource` — resolving a repo's `.factorial/` at a sha. No network, no database.

The fake repo is **seeded from `docs/samples/factorial-simple/` on disk**, so these tests prove the
resolver handles the canonical folder layout rather than a fixture invented to match the code. If
the sample changes shape, this file is supposed to notice.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from orchestrator.config import ConfigError
from orchestrator.factorial import RepoConfigSource
from orchestrator.factorial.source import (
    MAX_REFERENCE_BYTES,
    MAX_REFERENCE_FILES,
    reference_path_ok,
)
from orchestrator.forge.contents import DirEntry
from tests.repo_source_fakes import (
    HEAD_SHA,
    REPO,
    SAMPLE,
    SAMPLE_KEY,
    SAMPLE_PROCESS_PATH,
    SHA,
    FakeContents,
    FileMap,
    sample_files,
)


def make_source(files: FileMap | None = None) -> tuple[RepoConfigSource, FakeContents]:
    contents = FakeContents(sample_files() if files is None else files)
    return RepoConfigSource(contents), contents


def disk(rel: str) -> str:
    return (SAMPLE / rel).read_text(encoding="utf-8")


# --- process ------------------------------------------------------------------------------------


async def test_load_processes_parses_the_sample() -> None:
    source, _ = make_source()
    processes = await source.load_processes(REPO, SHA)
    assert set(processes) == {SAMPLE_KEY}
    process = processes[SAMPLE_KEY]
    assert process.name == SAMPLE_KEY
    assert process.step_names == ("plan", "spec_review_gate", "build", "test", "code_review_gate")


async def test_a_repo_still_on_the_root_file_has_no_lanes() -> None:
    """Only `processes/` is read: a root `process.yaml` is a layout the branch never carries."""
    files = {
        (repo, path.replace(f"processes/process-{SAMPLE_KEY}.yaml", "process.yaml"), sha): text
        for (repo, path, sha), text in sample_files().items()
    }
    source, _ = make_source(files)
    with pytest.raises(ConfigError) as exc:
        await source.load_processes(REPO, SHA)
    assert ".factorial/processes" in str(exc.value)


async def test_a_root_file_beside_processes_is_ignored() -> None:
    files = sample_files()
    files[(REPO, ".factorial/process.yaml", SHA)] = "not: a process\n"
    source, _ = make_source(files)
    assert set(await source.load_processes(REPO, SHA)) == {SAMPLE_KEY}


async def test_a_file_that_is_not_a_process_file_is_refused_not_skipped() -> None:
    """A lane an operator believes they added, silently absent because of a filename typo, is
    exactly what the strictness prevents."""
    files = sample_files()
    files[(REPO, ".factorial/processes/hotfix.yaml", SHA)] = files[(REPO, SAMPLE_PROCESS_PATH, SHA)]
    source, _ = make_source(files)
    with pytest.raises(ConfigError) as exc:
        await source.load_processes(REPO, SHA)
    assert "'hotfix.yaml' is not one" in str(exc.value)


async def test_missing_process_names_the_origin() -> None:
    """A repo with no folder is told where its process files go."""
    source, _ = make_source(files={})
    with pytest.raises(ConfigError) as exc:
        await source.load_processes(REPO, SHA)
    assert f"{REPO}@{SHA[:7]}:.factorial/processes" in str(exc.value)


# --- agents -------------------------------------------------------------------------------------


async def test_plan_agent_resolves_with_prompts_and_both_skill_scopes() -> None:
    source, _ = make_source()
    agent = await source.load_agent(REPO, ".factorial/agents/plan-agent/agent.yaml", SHA)

    assert (agent.name, agent.repo, agent.commit_sha) == ("plan-agent", REPO, SHA)
    assert agent.manifest.model == "claude-opus-5-5"
    # Contents, not paths — and never an empty string standing in for a missing file.
    assert agent.system_prompt == disk("agents/plan-agent/system-prompt.md")
    assert agent.instructions == disk("agents/plan-agent/instructions.md")
    assert agent.system_prompt.strip() and agent.instructions.strip()

    assert tuple((s.name, s.scope) for s in agent.skills) == (
        ("speckit-specify", "local"),
        ("speckit-clarify", "local"),
        ("speckit-tasks", "local"),
        ("project-constitution", "shared"),
        ("spec-page", "shared"),
    )
    by_name = {s.name: s.content for s in agent.skills}
    assert by_name["speckit-specify"] == disk("agents/plan-agent/skills/speckit-specify/SKILL.md")
    assert by_name["project-constitution"] == disk("skills/project-constitution/SKILL.md")


async def test_agent_with_no_local_skills_resolves() -> None:
    source, _ = make_source()
    agent = await source.load_agent(REPO, ".factorial/agents/build-agent/agent.yaml", SHA)
    assert tuple((s.name, s.scope) for s in agent.skills) == (("project-constitution", "shared"),)


@pytest.mark.parametrize(
    "repo_path",
    [
        ".factorial/agents/build-agent",
        ".factorial/agents/build-agent/",
        "/.factorial/agents/build-agent",
    ],
)
async def test_repo_path_pointing_at_the_folder_still_works(repo_path: str) -> None:
    """Operators write the folder as often as the file; guessing wrong is a confusing 404."""
    source, _ = make_source()
    agent = await source.load_agent(REPO, repo_path, SHA)
    assert agent.name == "build-agent"


async def test_missing_prompt_raises_naming_the_origin() -> None:
    files = sample_files()
    del files[(REPO, ".factorial/agents/plan-agent/system-prompt.md", SHA)]
    source, _ = make_source(files)

    with pytest.raises(ConfigError) as exc:
        await source.load_agent(REPO, ".factorial/agents/plan-agent/agent.yaml", SHA)
    message = str(exc.value)
    assert "prompts.system" in message
    assert f"{REPO}@{SHA[:7]}:.factorial/agents/plan-agent/system-prompt.md" in message
    # The manifest is named too, so an operator knows which agent is broken.
    assert exc.value.origin == f"{REPO}@{SHA[:7]}:.factorial/agents/plan-agent/agent.yaml"


async def test_missing_skill_raises_naming_the_origin() -> None:
    files = sample_files()
    del files[(REPO, ".factorial/skills/project-constitution/SKILL.md", SHA)]
    source, _ = make_source(files)

    with pytest.raises(ConfigError) as exc:
        await source.load_agent(REPO, ".factorial/agents/build-agent/agent.yaml", SHA)
    assert "shared skill 'project-constitution'" in str(exc.value)
    assert ".factorial/skills/project-constitution/SKILL.md" in str(exc.value)


async def test_folder_name_must_match_the_manifest_name() -> None:
    """That equality is what makes `agent: plan-agent` in `process.yaml` resolvable."""
    files = sample_files()
    manifest = files.pop((REPO, ".factorial/agents/plan-agent/agent.yaml", SHA))
    files[(REPO, ".factorial/agents/planner/agent.yaml", SHA)] = manifest
    source, _ = make_source(files)

    with pytest.raises(ConfigError) as exc:
        await source.load_agent(REPO, ".factorial/agents/planner/agent.yaml", SHA)
    assert "'plan-agent'" in str(exc.value) and "'planner'" in str(exc.value)


async def test_skill_declared_in_both_scopes_is_an_error() -> None:
    files = sample_files()
    key = (REPO, ".factorial/agents/build-agent/agent.yaml", SHA)
    files[key] = files[key].replace(
        "skills:\n  shared:", "skills:\n  local:\n    - project-constitution\n  shared:"
    )
    source, _ = make_source(files)

    with pytest.raises(ConfigError) as exc:
        await source.load_agent(REPO, ".factorial/agents/build-agent/agent.yaml", SHA)
    assert "skills.local" in str(exc.value) and "skills.shared" in str(exc.value)


# --- refs and call counts -----------------------------------------------------------------------


async def test_resolve_ref_none_uses_the_config_branch() -> None:
    source, contents = make_source()
    assert await source.resolve_ref(REPO, None) == HEAD_SHA
    assert contents.default_branch_calls == []
    assert contents.resolve_ref_calls == [(REPO, "heads/factorial")]


async def test_resolve_ref_with_an_explicit_ref_skips_the_default_branch() -> None:
    source, contents = make_source()
    assert await source.resolve_ref(REPO, SHA) == SHA
    assert contents.default_branch_calls == []


async def test_agent_files_are_fetched_concurrently() -> None:
    """Eight reads of pure latency if they were serialized; the manifest read must precede them."""
    source, contents = make_source()
    await source.load_agent(REPO, ".factorial/agents/plan-agent/agent.yaml", SHA)
    # 2 prompts + 3 local skills + 2 shared skills + .mcp.json
    assert contents.max_inflight == 8


async def test_a_shared_skill_used_by_two_agents_is_read_once() -> None:
    source, contents = make_source()
    await source.load_agent(REPO, ".factorial/agents/plan-agent/agent.yaml", SHA)
    await source.load_agent(REPO, ".factorial/agents/build-agent/agent.yaml", SHA)

    shared = (REPO, ".factorial/skills/project-constitution/SKILL.md", SHA)
    assert contents.reads.count(shared) == 2  # both agents ask
    assert contents.fetches.count(shared) == 1  # one round trip, because the sha is immutable


# --- which folder --------------------------------------------------------------------------


async def test_an_adlc_folder_is_not_read() -> None:
    source, _ = make_source(sample_files(config_dir=".adlc"))
    assert await source.resolve_dir(REPO, SHA) == ".factorial"
    with pytest.raises(ConfigError):
        await source.load_processes(REPO, SHA)


async def test_shared_skills_follow_the_manifest_root_not_the_source_default() -> None:
    """An agent pinned at an older sha still lives under `.factorial/`, and so do its shared skills.

    Reading the manifest from one root and its shared skills from another resolves a skill
    against a folder that pin never had.
    """
    contents = FakeContents(sample_files(config_dir=".adlc"))
    source = RepoConfigSource(contents, config_dir=".factorial")
    agent = await source.load_agent(REPO, ".adlc/agents/plan-agent/agent.yaml", SHA)
    assert [s.name for s in agent.skills if s.scope == "shared"] == [
        "project-constitution",
        "spec-page",
    ]
    assert [m.name for m in agent.mcp_servers] == ["product-docs"]


# --- shared component names -----------------------------------------------------------------


async def test_mcp_server_names_reads_the_keys_of_mcp_json() -> None:
    source, _ = make_source()
    assert await source.mcp_server_names(REPO, SHA) == ("product-docs",)


async def test_an_mcp_example_counts_as_a_file_the_repo_holds_for_its_name() -> None:
    """Read only to keep the catalog off a file the repo already has, so an example the catalog
    once wrote must count, or a later commit would write over the operator's copy of it. One
    that does not parse counts as holding every name."""
    files = {
        (REPO, ".factorial/.mcp.json", SHA): '{"mcpServers": {"product-docs": {}}}',
        (REPO, ".factorial/.mcp.json.example", SHA): '{"mcpServers": {"search": {}}}',
    }
    source, _ = make_source(files=files)
    assert await source.mcp_server_names(REPO, SHA) == ("product-docs", "search")
    files[(REPO, ".factorial/.mcp.json.example", SHA)] = "{not json"
    source, _ = make_source(files=files)
    assert await source.mcp_server_names(REPO, SHA) == ("*", "product-docs")


async def test_mcp_server_names_with_no_mcp_json_is_empty() -> None:
    source, _ = make_source(files={})
    assert await source.mcp_server_names(REPO, SHA) == ()


# --- skill references -------------------------------------------------------------------------

REFS = ".factorial/skills/project-constitution/references"
PLAN = ".factorial/agents/plan-agent/agent.yaml"


async def test_a_skill_s_references_travel_with_it_at_the_pin() -> None:
    files = sample_files()
    files[(REPO, f"{REFS}/naming.md", SHA)] = "# names\n"
    files[(REPO, f"{REFS}/deep/table.csv", SHA)] = "a,b\n"
    source, contents = make_source(files)
    contents.raw[(REPO, f"{REFS}/logo.png", SHA)] = b"\x89PNG\r\n\x1a\n\xff"
    agent = await source.load_agent(REPO, PLAN, SHA)
    skill = next(s for s in agent.skills if s.name == "project-constitution")
    assert dict(skill.references) == {
        "naming.md": b"# names\n",
        "deep/table.csv": b"a,b\n",
        "logo.png": b"\x89PNG\r\n\x1a\n\xff",
    }
    assert all(not s.references for s in agent.skills if s.name != "project-constitution")


class _WithLinks(FakeContents):
    """`references/` holding `shared.md`, a link to a file elsewhere in the repo, and
    `escape`, a link out of it."""

    async def list_dir(self, repo: str, path: str, sha: str) -> Sequence[DirEntry]:
        if path == REFS:
            return (
                DirEntry(name="escape", path=f"{REFS}/escape", type="symlink", sha="e" * 40),
                DirEntry(name="shared.md", path=f"{REFS}/shared.md", type="symlink", sha="f" * 40),
            )
        return await super().list_dir(repo, path, sha)


async def test_a_symlink_in_references_is_copied_as_its_target_inside_the_repo() -> None:
    files = sample_files()
    files[(REPO, "docs/shared.md", SHA)] = "# shared\n"
    contents = _WithLinks(files)
    contents.blobs = {
        "e" * 40: b"../../../../../../etc/passwd",
        "f" * 40: b"../../../../docs/shared.md",
    }
    agent = await RepoConfigSource(contents).load_agent(REPO, PLAN, SHA)
    skill = next(s for s in agent.skills if s.name == "project-constitution")
    assert dict(skill.references) == {"shared.md": b"# shared\n"}


async def test_more_references_than_the_cap_are_left_out() -> None:
    files = sample_files()
    for index in range(MAX_REFERENCE_FILES + 1):
        files[(REPO, f"{REFS}/{index}.md", SHA)] = "x"
    source, _ = make_source(files)
    agent = await source.load_agent(REPO, PLAN, SHA)
    assert all(not skill.references for skill in agent.skills)


async def test_references_past_the_size_cap_are_left_out() -> None:
    files = sample_files()
    files[(REPO, f"{REFS}/big.md", SHA)] = "x" * (MAX_REFERENCE_BYTES + 1)
    source, _ = make_source(files)
    agent = await source.load_agent(REPO, PLAN, SHA)
    assert all(not skill.references for skill in agent.skills)


@pytest.mark.parametrize("rel", ["../SKILL.md", "a/../../x", "/etc/passwd", "a//b", "./a", "a\\b"])
def test_a_reference_path_that_leaves_its_folder_is_refused(rel: str) -> None:
    assert not reference_path_ok(rel)


def test_an_ordinary_reference_path_is_kept() -> None:
    assert reference_path_ok("notes/naming.md")
