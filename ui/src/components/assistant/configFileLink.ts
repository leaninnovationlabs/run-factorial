/**
 * A config file's path in an assistant reply, `.factorial/agents/build/agent.yaml` or the same
 * with `:12`, made the process page's address that opens the editor on it (`?file=`, `&line=`).
 * The shape is the server's (`assistant/prompt.py`'s `_CONFIG_FILE`): nothing outside the
 * folder, and no `..`, so a reply cannot point the editor anywhere else. `configFileCases.json`
 * holds cases both sides run.
 */

import { configurationHref } from "../project/place";

const PATH = /^[A-Za-z0-9_-][A-Za-z0-9._-]*(?:\/[A-Za-z0-9_-][A-Za-z0-9._-]*)*$/;
const LINK = /^\.factorial\/(.+?)(?::(\d+))?$/;

/** A path under the config folder (`?file=`'s value) the editor may open, or null. */
export function configRelativePath(file: string | null): string | null {
  return file && !file.includes("..") && PATH.test(file) ? file : null;
}

export function configFileLink(text: string, projectId: number | null): string | null {
  if (projectId === null) return null;
  const match = LINK.exec(text);
  const file = configRelativePath(match?.[1] ?? null);
  if (!file) return null;
  const line = match?.[2] ? `&line=${Number(match[2])}` : "";
  return `${configurationHref(projectId, "process")}?file=${encodeURIComponent(file)}${line}`;
}
