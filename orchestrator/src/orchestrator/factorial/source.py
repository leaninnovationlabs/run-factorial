"""A repo's `.factorial/` folder, read at a pinned commit sha (design.md §2.8, data-model.md).

Config lives in `project.github_repo`, never on the orchestrator's disk. The reader is
`github.contents.RepoContents`, or the GitLab equivalent when the ticket source is GitLab.
Everything an agent transitively needs — manifest, both prompts,
every `SKILL.md` — is fetched at the same sha as the manifest; a pin covering only the YAML
would pin nothing.

Reading and parsing only. Choosing a sha and writing the pin back belong to `factorial.registry`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import posixpath
from collections.abc import Sequence
from typing import Final, Protocol

from orchestrator.config import (
    AgentManifest,
    ConfigError,
    McpRefs,
    McpServerManifest,
    ProcessConfig,
    parse_agent,
    parse_mcp_json,
    parse_mcp_server,
    parse_named_process,
)
from orchestrator.config.loader import (
    AGENT_FILE,
    AGENTS_DIR,
    MCP_ANY,
    MCP_DIR,
    MCP_JSON_EXAMPLE,
    MCP_JSON_FILE,
    MCP_SUFFIX,
    PROCESS_FILE,
    PROCESS_PREFIX,
    PROCESS_SUFFIX,
    PROCESSES_DIR,
    SKILL_FILE,
    SKILLS_DIR,
    is_legacy_mcp_path,
    process_file_name,
)
from orchestrator.factorial.types import ResolvedAgent, ResolvedMcpServer, ResolvedSkill
from orchestrator.github import (
    Comparison,
    ContentsNotFound,
    DirEntry,
    MergeProvenance,
    TreeEntry,
)

logger = logging.getLogger(__name__)


class ConfigContents(Protocol):
    """What `RepoConfigSource` reads through. `RepoContents` and `GitLabContents` both qualify."""

    async def resolve_ref(self, repo: str, ref: str) -> str: ...

    async def read_text(self, repo: str, path: str, sha: str) -> str: ...

    async def read_bytes(self, repo: str, path: str, sha: str) -> bytes: ...

    async def read_blob(self, repo: str, sha: str) -> bytes: ...

    async def list_dir(self, repo: str, path: str, sha: str) -> Sequence[DirEntry]: ...

    async def list_tree(self, repo: str, root: str, sha: str) -> Sequence[TreeEntry]: ...

    async def merge_provenance(self, repo: str, sha: str, base: str) -> MergeProvenance: ...

    async def commit_parents(self, repo: str, sha: str) -> tuple[str, ...]: ...

    async def compare(self, repo: str, base: str, head: str) -> Comparison: ...

__all__ = [
    "CONFIG_BRANCH",
    "CONFIG_DIRS",
    "DEFAULT_CONFIG_DIR",
    "MAX_REFERENCE_BYTES",
    "MAX_REFERENCE_FILES",
    "RepoConfigSource",
]

#: Per skill, the `references/` files copied beside its SKILL.md into every run. Far above a
#: real skill's notes; refused beyond, since each run writes them all.
MAX_REFERENCE_FILES: Final = 500
MAX_REFERENCE_BYTES: Final = 16 * 1024 * 1024
REFERENCES_DIR: Final = "references"

#: The branch a project's config is read from when no ref is named (issue #248). Only the builder's
#: commits and human-merged pull requests reach it, so the default branch never moves config.
CONFIG_BRANCH: Final = "factorial"

#: The config folder names `resolve_dir` reads. A pinned snapshot keeps parsing whatever folder
#: it came from: it is stored JSONB, not read from the repo again.
CONFIG_DIRS: tuple[str, ...] = (".factorial",)
DEFAULT_CONFIG_DIR = CONFIG_DIRS[0]


class RepoConfigSource:
    """Read-only view of one repo's `.factorial/` at whatever sha the caller hands in.

    Stateless and shareable: it holds no sha of its own, and `RepoContents` memoizes on
    `(repo, path, sha)`, so two agents sharing a skill read that file once per process.
    """

    def __init__(self, contents: ConfigContents, *, config_dir: str = DEFAULT_CONFIG_DIR) -> None:
        self._contents = contents
        self._config_dir = config_dir.strip("/")

    @property
    def config_dir(self) -> str:
        return self._config_dir

    def process_path(self, key: str, *, root: str | None = None) -> str:
        """Where lane `key`'s file lives under the new layout.

        `root` is the folder a given sha actually has — pass `resolve_dir`'s answer when the path
        must resolve at a historical commit, exactly as `agent_manifest_path` does.
        """
        return f"{root or self._config_dir}/{PROCESSES_DIR}/{process_file_name(key)}"

    def agent_manifest_path(self, name: str, *, root: str | None = None) -> str:
        """The conventional `repo_path` for an agent registry row; folder name == agent name.

        `root` is the folder the sha being pinned actually has — pass `resolve_dir`'s answer
        when writing the row, or the stored path names a folder the commit does not contain.
        """
        return f"{root or self._config_dir}/{AGENTS_DIR}/{name}/{AGENT_FILE}"

    async def agent_names(self, repo: str, sha: str) -> tuple[str, ...]:
        """Agent folder names under `agents/` at `sha`. No folder means none, not an error.

        Folder names only: an agent counts as present here even if its manifest is a stub that
        does not parse. Whether a present agent is *usable* is `factorial.probe`'s question, kept
        separate on purpose — this one decides what to write, that one decides what to warn about.

        This and its two siblings below read `self._config_dir`, the folder the config commit
        writes, because they answer "what would that commit overwrite".
        """
        try:
            entries = await self._contents.list_dir(repo, f"{self._config_dir}/{AGENTS_DIR}", sha)
        except ContentsNotFound:
            return ()
        return tuple(sorted(entry.name for entry in entries if entry.type == "dir"))

    async def shared_skill_names(self, repo: str, sha: str) -> tuple[str, ...]:
        """Shared skill folder names under `skills/` at `sha`. No folder means none.

        Folder names only, as `agent_names` does: a name here means the operator owns that skill,
        which is the only question the config builder asks before deciding not to write over it.
        """
        try:
            entries = await self._contents.list_dir(repo, f"{self._config_dir}/{SKILLS_DIR}", sha)
        except ContentsNotFound:
            return ()
        return tuple(sorted(entry.name for entry in entries if entry.type == "dir"))

    async def mcp_server_names(self, repo: str, sha: str) -> tuple[str, ...]:
        """Server names `.mcp.json` or `.mcp.json.example` already holds at `sha`, so the
        catalog never proposes the example over the repo's own.

        An example that does not parse names `MCP_ANY`: what it holds is unknown, so every
        server counts as present rather than as absent. A broken `.mcp.json` names none, since
        the catalog never writes that file and the loader reports it.
        """
        names: set[str] = set()
        for file in (MCP_JSON_FILE, MCP_JSON_EXAMPLE):
            try:
                text = await self._contents.read_text(repo, f"{self._config_dir}/{file}", sha)
                servers = json.loads(text).get("mcpServers")
                names.update(str(name) for name in servers)
            except ContentsNotFound:
                continue
            except (ValueError, AttributeError, TypeError):  # not text, or not the shape
                if file == MCP_JSON_EXAMPLE:
                    names.add(MCP_ANY)
        return tuple(sorted(names))

    async def legacy_mcp_paths(self, repo: str, sha: str) -> tuple[str, ...]:
        """Files at `sha` in a legacy `mcp/` folder, which new config no longer reads."""
        root = await self.resolve_dir(repo, sha)
        return tuple(
            entry.path
            for entry in await self._contents.list_tree(repo, root, sha)
            if is_legacy_mcp_path(entry.path[len(root) + 1 :])
        )

    # --- listing ----------------------------------------------------------------------------

    async def list_files(self, repo: str, sha: str) -> tuple[TreeEntry, ...]:
        """Every file under the config folder at `sha`, with its blob sha."""
        root = await self.resolve_dir(repo, sha)
        return tuple(await self._contents.list_tree(repo, root, sha))

    async def read_file(self, repo: str, path: str, sha: str) -> str:
        """One config file's text at `sha`. The caller proves `path` is a listed member first."""
        return await self._contents.read_text(repo, path, sha)

    # --- refs -------------------------------------------------------------------------------

    async def resolve_dir(self, repo: str, sha: str) -> str:
        """The config folder: `.factorial`, or an operator's `config_dir` override. With one
        folder there is nothing to probe; an absent one makes the caller's own read raise a
        ConfigError naming the file to create."""
        del repo, sha
        return self._config_dir

    async def resolve_ref(self, repo: str, ref: str | None) -> str:
        """A branch/tag/sha -> a concrete sha. `None` means the `factorial` config branch, by its
        full ref so a tag of that name cannot stand in for it."""
        if ref is not None:
            return await self._contents.resolve_ref(repo, ref)
        try:
            return await self._contents.resolve_ref(repo, f"heads/{CONFIG_BRANCH}")
        except ContentsNotFound as exc:
            raise ContentsNotFound(
                f"{repo} has no `{CONFIG_BRANCH}` branch, which config is read from. Create it "
                "from the project's Process config page. Factorial refuses a branch created by "
                "hand, because it accepts only a branch it seeded"
            ) from exc

    async def merge_provenance(self, repo: str, sha: str) -> MergeProvenance:
        """The pull request into the config branch that produced `sha`, whatever ref was asked
        for: config reaches the orchestrator only through that branch (the sync guard)."""
        return await self._contents.merge_provenance(repo, sha, CONFIG_BRANCH)

    async def commit_parents(self, repo: str, sha: str) -> tuple[str, ...]:
        return await self._contents.commit_parents(repo, sha)

    async def compare(self, repo: str, base: str, head: str) -> Comparison:
        return await self._contents.compare(repo, base, head)

    # --- process ----------------------------------------------------------------------------

    async def process_names(self, repo: str, sha: str) -> tuple[str, ...]:
        """Lane keys under `processes/` at `sha`, from `process-<key>.yaml` file stems.

        File stems rather than folders: the stem minus its prefix IS
        the lane key. Anything else in the folder is refused rather than skipped — a lane an
        operator believes they added must never be silently absent (`loader.load_processes`).

        Empty means the commit has no process, which `load_processes` refuses.
        """
        root = await self.resolve_dir(repo, sha)
        try:
            entries = await self._contents.list_dir(repo, f"{root}/{PROCESSES_DIR}", sha)
        except ContentsNotFound:
            return ()
        keys: list[str] = []
        for entry in entries:
            if (
                entry.type == "file"
                and entry.name.startswith(PROCESS_PREFIX)
                and entry.name.endswith(PROCESS_SUFFIX)
            ):
                keys.append(entry.name.removeprefix(PROCESS_PREFIX).removesuffix(PROCESS_SUFFIX))
                continue
            raise ConfigError(
                _origin(repo, f"{root}/{PROCESSES_DIR}/{entry.name}", sha),
                f"{PROCESSES_DIR}/ holds one process per file, named "
                f"{PROCESS_PREFIX}<name>{PROCESS_SUFFIX}; {entry.name!r} is not one",
            )
        return tuple(sorted(keys))

    async def load_processes(self, repo: str, sha: str) -> dict[str, ProcessConfig]:
        """Every lane at `sha`, by key, from `processes/`. A commit with none is refused: an
        empty dict would retire every lane at sync."""
        root = await self.resolve_dir(repo, sha)
        keys = await self.process_names(repo, sha)
        if not keys:
            folder = f"{root}/{PROCESSES_DIR}"
            legacy = await self.legacy_layout(repo, sha)
            raise ConfigError(
                _origin(repo, folder, sha),
                legacy
                or f"No process file found. Add {folder}/{PROCESS_PREFIX}<name>{PROCESS_SUFFIX}.",
            )

        texts = await asyncio.gather(
            *(
                self._read(
                    repo,
                    self.process_path(key, root=root),
                    sha,
                    origin=_origin(repo, self.process_path(key, root=root), sha),
                    label="process config",
                )
                for key in keys
            )
        )
        return {
            key: parse_named_process(
                text, key=key, origin=_origin(repo, self.process_path(key, root=root), sha)
            )
            for key, text in zip(keys, texts, strict=True)
        }

    async def legacy_layout(self, repo: str, sha: str) -> str | None:
        """Why a commit with no `processes/` file has none, when it still holds a layout that is
        no longer read: `.adlc/`, or a `process.yaml` at the repo root or the config root. A
        `factorial` branch seeded by byte-copy can carry either."""
        root = await self.resolve_dir(repo, sha)
        found: str | None = None
        for path in (f"{root}/{PROCESS_FILE}", PROCESS_FILE, f".adlc/{PROCESS_FILE}"):
            try:
                await self._contents.read_text(repo, path, sha)
            except ContentsNotFound:
                continue
            found = path
            break
        if found is None and await self._contents.list_dir(repo, ".adlc", sha):
            found = ".adlc/"
        if found is None:
            return None
        target = f"{root}/{PROCESSES_DIR}/{PROCESS_PREFIX}<name>{PROCESS_SUFFIX}"
        source = found if found != ".adlc/" else f".adlc/{PROCESS_FILE}"
        rest = ""
        if found.startswith(".adlc"):
            rest = f" Move the rest of .adlc/ into {root}/ the same way."
        return (
            f"No process file found under {root}/{PROCESSES_DIR}/. {repo} still holds {found}, "
            f"a layout Factorial no longer reads. Move it:\n  git mv {source} {target}\n"
            f"Here <name> is the file's own `name:` field.{rest}"
        )

    async def read_process_text(self, repo: str, path: str, sha: str) -> str:
        """The raw text of one process file at `sha` — for editors that must preserve comments.

        Takes the path, from `process_path`, so a caller can read a historical commit.
        """
        return await self._read(
            repo, path, sha, origin=_origin(repo, path, sha), label="process config"
        )

    # --- agents -----------------------------------------------------------------------------

    async def load_agent(self, repo: str, manifest_path: str, sha: str) -> ResolvedAgent:
        """Parse the manifest at `manifest_path`, plus its prompts, skills and MCP servers, all at
        `sha`.

        Both MCP layouts resolve here, because this is also the read of a pinned snapshot: an
        agent pinned before `.mcp.json` keeps its `mcp: {local, shared}` and `mcp/*.yaml`. New
        config is held to the list form by the loader and the sync warnings, not by this read.
        """
        path = _manifest_path(manifest_path)
        origin = _origin(repo, path, sha)
        folder = posixpath.dirname(path)

        manifest = parse_agent(
            await self._read(repo, path, sha, origin=origin, label="agent manifest"),
            origin=origin,
        )
        # The folder name is the name `process.yaml` steps reference (`loader.load_config_folder`
        # enforces the same equality on disk); without it `agent: plan-agent` resolves nowhere.
        if manifest.name != posixpath.basename(folder):
            raise ConfigError(
                origin,
                f"manifest name {manifest.name!r} does not match its folder "
                f"{posixpath.basename(folder)!r}",
            )

        # The shared root comes from the manifest's own path, not from this source's configured
        # directory. An agent pinned at an older sha still lives under the folder that commit
        # had, and its shared skills live beside it; resolving the two against different roots
        # looks for a file that pin never contained.
        root = posixpath.dirname(posixpath.dirname(folder))
        skill_paths = self._skill_paths(manifest, folder=folder, root=root)
        if isinstance(manifest.mcp, McpRefs):
            mcp_paths = self._mcp_paths(manifest.mcp, folder=folder, root=root)
        elif manifest.mcp:
            mcp_paths = (("", "repo", f"{root}/{MCP_JSON_FILE}"),)
        else:
            mcp_paths = ()
        # 3-6 independent reads, serially 3-6 round trips of pure latency. Each read converts
        # its own 404 into a labelled ConfigError, so a failure still names the file.
        system, instructions, *texts = await asyncio.gather(
            self._read(
                repo,
                f"{folder}/{manifest.prompts.system}",
                sha,
                origin=origin,
                label="prompts.system",
            ),
            self._read(
                repo,
                f"{folder}/{manifest.prompts.instructions}",
                sha,
                origin=origin,
                label="prompts.instructions",
            ),
            *(
                self._read(repo, path_, sha, origin=origin, label=f"{scope} skill {name!r}")
                for name, scope, path_ in skill_paths
            ),
            *(
                self._read(
                    repo,
                    path_,
                    sha,
                    origin=origin,
                    label=f"{scope} mcp {name!r}" if name else "the agent's mcp: list",
                )
                for name, scope, path_ in mcp_paths
            ),
        )
        skill_texts = texts[: len(skill_paths)]
        mcp_texts = texts[len(skill_paths) :]
        references = await asyncio.gather(
            *(
                self._references(repo, posixpath.dirname(path_), sha, origin=origin)
                for _, _, path_ in skill_paths
            )
        )
        if isinstance(manifest.mcp, McpRefs):
            mcp_servers = tuple(
                ResolvedMcpServer(
                    name=name,
                    manifest=parse_mcp_server(text, name=name, origin=_origin(repo, path_, sha)),
                    scope=scope,
                )
                for (name, scope, path_), text in zip(mcp_paths, mcp_texts, strict=True)
            )
        else:
            mcp_servers = self._mcp_json_servers(
                repo,
                manifest.mcp,
                mcp_texts,
                path=f"{root}/{MCP_JSON_FILE}",
                sha=sha,
                origin=origin,
            )

        return ResolvedAgent(
            name=manifest.name,
            repo=repo,
            commit_sha=sha,
            manifest=manifest,
            system_prompt=system,
            instructions=instructions,
            skills=tuple(
                ResolvedSkill(name=name, content=text, scope=scope, references=refs)
                for (name, scope, _), text, refs in zip(
                    skill_paths, skill_texts, references, strict=True
                )
            ),
            mcp_servers=mcp_servers,
        )

    def _mcp_json_servers(
        self,
        repo: str,
        names: tuple[str, ...],
        texts: Sequence[str],
        *,
        path: str,
        sha: str,
        origin: str,
    ) -> tuple[ResolvedMcpServer, ...]:
        if not names:
            return ()
        servers: dict[str, McpServerManifest] = parse_mcp_json(
            texts[0], origin=_origin(repo, path, sha), only=names
        )
        missing = [name for name in names if name not in servers]
        if missing:
            raise ConfigError(
                origin,
                f"mcp names {', '.join(repr(name) for name in missing)}, which "
                f"{_origin(repo, path, sha)} does not define",
            )
        return tuple(
            ResolvedMcpServer(name=name, manifest=servers[name], scope="repo") for name in names
        )

    async def _references(
        self, repo: str, skill_dir: str, sha: str, *, origin: str
    ) -> dict[str, bytes]:
        """A skill's `references/` files at `sha`, as bytes, by path under that folder.

        Every file is copied whatever its type, and a symlink is copied as the file it names
        when that stays inside the repo. Extra reading never blocks a ticket: what cannot be
        copied (a submodule, a link out of the repo or to a folder, a folder past the caps) is
        left out with a warning.
        """
        folder = f"{skill_dir}/{REFERENCES_DIR}"
        where = _origin(repo, folder, sha)
        try:
            entries = await self._reference_entries(repo, folder, sha, where)
        except ContentsNotFound:
            return {}
        except (ConfigError, NotADirectoryError, OSError) as exc:
            logger.warning("%s: %s left out: %s", origin, where, exc)
            return {}
        found: dict[str, bytes] = {}
        total = 0
        for rel, entry in entries:
            try:
                data = await self._reference_bytes(repo, f"{folder}/{rel}", entry, sha)
            except (ValueError, ContentsNotFound, OSError) as exc:
                logger.warning("%s: %s/%s skipped: %s", origin, where, rel, exc)
                continue
            total += len(data)
            if total > MAX_REFERENCE_BYTES:
                logger.warning(
                    "%s: %s left out: more than %d bytes", origin, where, MAX_REFERENCE_BYTES
                )
                return {}
            found[rel] = data
        return found

    async def _reference_entries(
        self, repo: str, folder: str, sha: str, where: str
    ) -> list[tuple[str, DirEntry]]:
        found: list[tuple[str, DirEntry]] = []
        pending = [folder]
        while pending:
            current = pending.pop()
            for entry in await self._contents.list_dir(repo, current, sha):
                rel = f"{current}/{entry.name}"[len(folder) + 1 :]
                if not reference_path_ok(rel):
                    raise ConfigError(where, f"holds a path Factorial refuses: {rel!r}.")
                if entry.type == "dir":
                    pending.append(f"{current}/{entry.name}")
                else:
                    found.append((rel, entry))
                if len(found) > MAX_REFERENCE_FILES:
                    raise ConfigError(where, f"holds more than {MAX_REFERENCE_FILES} files.")
        return found

    async def _reference_bytes(self, repo: str, path: str, entry: DirEntry, sha: str) -> bytes:
        """One reference's bytes. A symlink is read as its target, which must be a file in the
        repo: what the agent gets is a copy, so a link can never point it outside its folder."""
        if entry.type == "file":
            return await self._contents.read_bytes(repo, path, sha)
        if entry.type != "symlink" or not entry.sha:
            raise ValueError(f"a {entry.type} has no content to copy")
        target = (await self._contents.read_blob(repo, entry.sha)).decode()
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        if target.startswith("/") or resolved.startswith("../") or resolved == "..":
            raise ValueError(f"links outside the repo, to {target!r}")
        return await self._contents.read_bytes(repo, resolved, sha)

    # --- internals --------------------------------------------------------------------------

    def _skill_paths(
        self, manifest: AgentManifest, *, folder: str, root: str
    ) -> tuple[tuple[str, str, str], ...]:
        """`(name, scope, path)` for every declared skill, local first. The manifest model
        already refused a name declared in both scopes."""
        return (
            *(
                (name, "local", f"{folder}/{SKILLS_DIR}/{name}/{SKILL_FILE}")
                for name in manifest.skills.local
            ),
            *(
                (name, "shared", f"{root}/{SKILLS_DIR}/{name}/{SKILL_FILE}")
                for name in manifest.skills.shared
            ),
        )

    def _mcp_paths(
        self, refs: McpRefs, *, folder: str, root: str
    ) -> tuple[tuple[str, str, str], ...]:
        """`(name, scope, path)` for every server a legacy pin declares, local first. The
        manifest model already refused a name declared in both scopes."""
        return (
            *((name, "local", f"{folder}/{MCP_DIR}/{name}{MCP_SUFFIX}") for name in refs.local),
            *((name, "shared", f"{root}/{MCP_DIR}/{name}{MCP_SUFFIX}") for name in refs.shared),
        )

    async def _read(self, repo: str, path: str, sha: str, *, origin: str, label: str) -> str:
        """Fetch a file that must exist. A missing prompt must never become an empty string —
        an agent running with no system prompt is what pinning exists to prevent."""
        try:
            return await self._contents.read_text(repo, path, sha)
        except ContentsNotFound as exc:
            raise ConfigError(
                origin, f"{label} points at missing file {_origin(repo, path, sha)}"
            ) from exc


def reference_path_ok(rel: str) -> bool:
    """A path under `references/` that stays there: relative, no empty, `.` or `..` segment."""
    if not rel or rel.startswith("/") or "\\" in rel:
        return False
    return all(part not in ("", ".", "..") for part in rel.split("/"))


def _manifest_path(manifest_path: str) -> str:
    """Normalize a registry row's `repo_path`.

    Operators write the agent folder about as often as the file, so a path not ending in
    `agent.yaml` is treated as the folder rather than 404ing on a path that looks right.
    """
    path = manifest_path.strip().strip("/")
    if posixpath.basename(path) != AGENT_FILE:
        path = f"{path}/{AGENT_FILE}"
    return path


def _origin(repo: str, path: str, sha: str) -> str:
    """`owner/name@<sha7>:<path>` — the convention every layer uses in errors (loader.py)."""
    return f"{repo}@{sha[:7]}:{path}"
