/**
 * A project's repository on its host. `md` writes the name, where there is room for it; `sm` is
 * the host's mark beside a name that already says which project, as a ticket card's issue link
 * is, with the repository in its name and its tooltip.
 */

import { type ForgeHost, forgeName, repoHref } from "../../forge";
import { Code, type Glyph, Icon, Tooltip } from "../ui";

const MARKS: Record<string, Glyph> = { github: "forge-github", gitlab: "forge-gitlab" };

export function RepoLink({
  repo,
  forge,
  size = "md",
}: {
  repo: string;
  forge: ForgeHost;
  size?: "sm" | "md";
}) {
  const href = repoHref(repo, forge);
  const host = forgeName(forge);
  if (size === "sm") {
    const name = `${repo} on ${host}`;
    return (
      <Tooltip content={name}>
        <a
          href={href}
          target="_blank"
          rel="noreferrer"
          aria-label={name}
          className="inline-flex size-6 shrink-0 items-center justify-center rounded-md text-icon-subtle hover:bg-neutral-subtle-hovered hover:text-icon"
        >
          <Icon glyph={MARKS[forge?.kind ?? "github"] ?? "link-external"} />
        </a>
      </Tooltip>
    );
  }
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 hover:underline"
    >
      <Code>{repo}</Code>
      <Icon
        glyph="link-external"
        size="small"
        label={`Opens ${host}`}
        className="text-icon-subtle"
      />
    </a>
  );
}
