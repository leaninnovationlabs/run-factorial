/**
 * The four things a `.factorial/` folder is made of, as the explorer creates them: which of them
 * a folder offers, where each one's files go, and the names each may take.
 *
 * The layout is the loader's (`orchestrator/config/loader.py`) and the name rules are the
 * models' (`orchestrator/config/models/`); change them together. A construct is nothing more
 * than new files: the server holds each to the created-file rule and checks the folder again at
 * the commit, so a refusal here only says so sooner.
 */

import type { Glyph } from "../../ui";
import { LANE_KEY } from "../laneName";
import { SAFE_NAME, UNSAFE_NAME } from "./createdFiles";
import { configLaneOf, lanePath } from "./tree";

export type ConstructKind = "agent" | "skill" | "mcp" | "process";

export interface Construct {
  kind: ConstructKind;
  /** The owner of a skill that belongs to one agent. */
  agent?: string;
}

/** Every MCP server lives in this one file, under `mcpServers` (`loader.py`'s `MCP_JSON_FILE`). */
export const MCP_JSON = ".mcp.json";

/** Kind to file name inside that shell to body, as `GET /process-templates` serves them. */
export type Shells = Record<string, Record<string, string>>;

const NOUN: Record<ConstructKind, string> = {
  agent: "agent",
  mcp: "MCP server",
  process: "process",
  skill: "skill",
};

/** `mcp__<server>__<tool>`: the name becomes a tool prefix (`config/models/mcp.py`'s `_MCP_NAME`). */
const MCP_NAME = /^[a-z0-9][a-z0-9-]*$/;
const MARKER = "__NAME__";
const MANIFEST = "agent.yaml";

/** What the construct is called in a menu that already says "Add new". */
export function constructName(construct: Construct): string {
  const noun = NOUN[construct.kind];
  return noun.charAt(0).toUpperCase() + noun.slice(1);
}

const ICON: Record<ConstructKind, Glyph> = {
  agent: "agent",
  mcp: "plug",
  process: "lane",
  skill: "file-markdown",
};

export function constructIcon(construct: Construct): Glyph {
  return ICON[construct.kind];
}

/** What the prompt asks for: the construct, and whose it is when it belongs to one agent. */
export function constructLabel(construct: Construct): string {
  return `New ${NOUN[construct.kind]}${construct.agent ? ` for ${construct.agent}` : ""}`;
}

/** What a folder offers, in the order the menu lists it. */
export function constructsFor(folder: string, configDir: string): Construct[] {
  if (folder === configDir) {
    return [{ kind: "agent" }, { kind: "mcp" }, { kind: "process" }, { kind: "skill" }];
  }
  if (!folder.startsWith(`${configDir}/`)) return [];
  const segments = folder.slice(configDir.length + 1).split("/");
  const [top, agent, sub] = segments;
  if (top === "agents") {
    if (agent === undefined) return [{ kind: "agent" }];
    if (sub === undefined || sub === "skills") return [{ kind: "skill", agent }];
    return [];
  }
  if (top === "skills") return [{ kind: "skill" }];
  if (segments.length > 1) return [];
  return top === "processes" ? [{ kind: "process" }] : [];
}

/** The folder a construct's own folder or file is made in. */
export function constructFolder(construct: Construct, configDir: string): string {
  const { kind, agent } = construct;
  if (kind === "agent") return `${configDir}/agents`;
  if (kind === "process") return `${configDir}/processes`;
  if (kind === "mcp") return configDir;
  return `${agent ? `${configDir}/agents/${agent}` : configDir}/skills`;
}

/** Where a construct lands: a folder of its own, or one file. */
function target(construct: Construct, configDir: string, name: string): string {
  const folder = constructFolder(construct, configDir);
  if (construct.kind === "process") return lanePath(configDir, name);
  return construct.kind === "mcp" ? `${folder}/${MCP_JSON}` : `${folder}/${name}`;
}

/** `existing` with the shell's entry for `name` added under `mcpServers`; null when `existing`
 *  is not a JSON object, or already names `name`. */
export function withMcpEntry(existing: string, shellBody: string, name: string): string | null {
  let current: unknown;
  let added: unknown;
  try {
    current = JSON.parse(existing);
    added = JSON.parse(shellBody.replaceAll(MARKER, name));
  } catch {
    return null;
  }
  if (!isObject(current) || !isObject(added) || !isObject(added.mcpServers)) return null;
  const servers = current.mcpServers ?? {};
  if (!isObject(servers) || name in servers) return null;
  const next = { ...current, mcpServers: { ...servers, [name]: added.mcpServers[name] } };
  return `${JSON.stringify(next, null, 2)}\n`;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Full path to body, the name filled in throughout; the first is the file to open. Empty when
 *  the server sent no shell for the kind. */
export function constructFiles(
  shells: Shells,
  construct: Construct,
  configDir: string,
  name: string,
): Record<string, string> {
  const shell = shells[construct.kind];
  if (!shell) return {};
  const at = target(construct, configDir, name);
  const fill = (body: string) => body.replaceAll(MARKER, name);
  if (construct.kind === "mcp" || construct.kind === "process") {
    const [body] = Object.values(shell);
    return body === undefined ? {} : { [at]: fill(body) };
  }
  const names = Object.keys(shell).sort(
    (a, b) => Number(b === MANIFEST) - Number(a === MANIFEST) || a.localeCompare(b),
  );
  return Object.fromEntries(names.map((file) => [`${at}/${file}`, fill(shell[file] ?? "")]));
}

/** The construct and name whose shell would hold `path`, the inverse of `target`; null for a
 *  path no construct makes. Whether the shell has that file is `constructFiles`' to say. */
export function constructOf(
  path: string,
  configDir: string,
): { construct: Construct; name: string } | null {
  const lane = configLaneOf(configDir, path);
  if (lane !== null) return { construct: { kind: "process" }, name: lane };
  if (!path.startsWith(`${configDir}/`)) return null;
  const parts = path.slice(configDir.length + 1).split("/");
  const owned = parts[0] === "agents" && parts.length > 3 ? parts[1] : undefined;
  const rest = owned === undefined ? parts : parts.slice(2);
  const [top, name, file] = rest;
  const construct = (kind: ConstructKind): Construct =>
    owned === undefined ? { kind } : { kind, agent: owned };
  if (!name) return null;
  if (top === "agents" && owned === undefined && rest.length === 3) {
    return { construct: { kind: "agent" }, name };
  }
  if (top === "skills" && rest.length === 3 && file === "SKILL.md") {
    return { construct: construct("skill"), name };
  }
  return null;
}

function ruleProblem(kind: ConstructKind, name: string): string | null {
  if (kind === "mcp") {
    return MCP_NAME.test(name)
      ? null
      : "Use lowercase letters, digits and dashes. The name becomes the tool prefix.";
  }
  if (kind === "process") {
    if (name === "default") return "The name default is reserved.";
    return LANE_KEY.test(name)
      ? null
      : "Use lowercase letters, digits and dashes, starting and ending with a letter or digit.";
  }
  return SAFE_NAME.test(name) ? null : UNSAFE_NAME;
}

/**
 * Why `name` cannot be this construct's, or null when it can. `taken` is every file path the
 * explorer knows; `proposed` the paths the catalog offers for the config on screen.
 */
export function constructNameProblem(
  construct: Construct,
  name: string,
  configDir: string,
  taken: string[],
  proposed: string[],
): string | null {
  const rule = ruleProblem(construct.kind, name);
  if (rule) return rule;
  // One file holds every server, so the path says nothing about the name: adding to the file
  // checks it.
  if (construct.kind === "mcp") return null;
  const at = target(construct, configDir, name);
  const within = (path: string) => path === at || path.startsWith(`${at}/`);
  // Before `taken`, which lists the catalog's offers too: a template is ticked, not created.
  if (proposed.some(within)) return `${name} has a template. Tick its files in the explorer.`;
  if (taken.some(within)) {
    const noun = NOUN[construct.kind];
    return `${/^[aeiouM]/.test(noun) ? "An" : "A"} ${noun} with that name is already here.`;
  }
  return null;
}

/** A manifest with no line that is neither blank nor a comment: the stub a commit writes for an
 *  agent it has no template for. */
export function isEmptyManifest(text: string): boolean {
  return text.split("\n").every((line) => {
    const trimmed = line.trim();
    return trimmed === "" || trimmed.startsWith("#");
  });
}
