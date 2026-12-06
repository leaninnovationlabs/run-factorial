import { describe, expect, it } from "vitest";
import {
  commitHref,
  forgeHost,
  inForgeTerms,
  newTicketHref,
  pullHref,
  pullName,
  repoHref,
  ticketHref,
  trackerHost,
  treeHref,
} from "./forge";

const GITLAB = forgeHost({ kind: "gitlab" }, { gitlab: { base_url: "https://gitlab.example" } });

describe("forgeHost", () => {
  it("reads the Git source's host before any ticket source, and a source's own kind after", () => {
    const gitlab = { forge: "gitlab", gitlab: { base_url: "https://gitlab.example" } };
    expect(forgeHost(null, gitlab).kind).toBe("gitlab");
    expect(forgeHost(null, gitlab).origin).toBe("https://gitlab.example");
    // An older GitHub source can carry the hint the GitLab form once left behind.
    expect(forgeHost({ kind: "github" }, gitlab).kind).toBe("github");
  });

  it("stays on GitHub when the project has no GitLab source", () => {
    expect(forgeHost(null, {}).kind).toBe("github");
    expect(forgeHost(null, {}).origin).toBe("https://github.com");
    expect(forgeHost({ kind: "github" }, { gitlab: { base_url: "https://gitlab.com" } }).kind).toBe(
      "github",
    );
  });

  it("uses the project's GitLab origin, and gitlab.com when none is stored", () => {
    expect(GITLAB.origin).toBe("https://gitlab.example");
    expect(forgeHost({ kind: "gitlab" }, {}).origin).toBe("https://gitlab.com");
  });

  it("prefers the API display payload over the ticket-source fallback", () => {
    const display = {
      kind: "github",
      origin: "https://github.example",
      name: "GitHub",
      pull_noun: "PR",
      pull_path: "/pull/{number}",
      tree_path: "/tree/{branch}",
      commit_path: "/commit/{sha}",
    };
    expect(forgeHost({ kind: "gitlab" }, {}, display).origin).toBe("https://github.example");
    expect(pullHref("acme/app", "12", forgeHost({ kind: "gitlab" }, {}, display))).toBe(
      "https://github.example/acme/app/pull/12",
    );
  });
});

describe("forge URLs", () => {
  it("builds the GitHub paths the dashboard already linked", () => {
    const github = forgeHost(null, {});
    expect(pullHref("acme/app", "7", github)).toBe("https://github.com/acme/app/pull/7");
    expect(repoHref("acme/app", github)).toBe("https://github.com/acme/app");
  });

  it("builds the GitLab paths for the same objects", () => {
    expect(pullHref("group/app", "7", GITLAB)).toBe(
      "https://gitlab.example/group/app/-/merge_requests/7",
    );
    expect(treeHref("group/app", "spec/12-x", GITLAB)).toBe(
      "https://gitlab.example/group/app/-/tree/spec/12-x",
    );
    expect(commitHref("group/app", "abc", GITLAB)).toBe(
      "https://gitlab.example/group/app/-/commit/abc",
    );
    expect(repoHref("group/app", GITLAB)).toBe("https://gitlab.example/group/app");
  });
});

describe("pullName", () => {
  it("names the request each forge reviews, in words", () => {
    expect(pullName()).toBe("pull request");
    expect(pullName(GITLAB)).toBe("merge request");
  });
});

describe("inForgeTerms", () => {
  it("says a pull request the way the forge does, and keeps the capital", () => {
    const said = "Pull request closed. Its pull requests close.";
    expect(inForgeTerms(said)).toBe(said);
    expect(inForgeTerms(said, GITLAB)).toBe("Merge request closed. Its merge requests close.");
  });

  it("links a GitHub Enterprise Server project to its own server", () => {
    const ghes = forgeHost(
      { kind: "github" },
      {},
      { kind: "github", origin: "https://ghe.example.com", pull_path: "/pull/{number}" },
    );
    expect(repoHref("acme/app", ghes)).toBe("https://ghe.example.com/acme/app");
    expect(pullHref("acme/app", "7", ghes)).toBe("https://ghe.example.com/acme/app/pull/7");
    const fallback = forgeHost(
      { kind: "github" },
      { github: { base_url: "https://ghe.example.com/" } },
    );
    expect(commitHref("acme/app", "abc", fallback)).toBe(
      "https://ghe.example.com/acme/app/commit/abc",
    );
  });

  it("reads an empty API origin as the public host", () => {
    const display = { kind: "github", origin: "", pull_path: "/pull/{number}" };
    expect(repoHref("acme/app", forgeHost(null, {}, display))).toBe("https://github.com/acme/app");
  });
});

describe("tracker links", () => {
  const chime = {
    kind: "chime",
    name: "Chime",
    ticket_noun: "ticket",
    ticket_url: "https://chime.example/browse/{key}",
    new_ticket_url: null,
  };

  it("builds a ticket link from the tracker, whatever the code host", () => {
    expect(ticketHref("CH-4", chime)).toBe("https://chime.example/browse/CH-4");
    expect(ticketHref("CH-4", null)).toBeNull();
    expect(newTicketHref(chime)).toBeNull();
  });

  it("uses the payload when the API sends one", () => {
    const project = { tracker: chime, ticket_source: { kind: "github" }, github_repo: "acme/app" };
    expect(trackerHost(project)).toBe(chime);
  });

  it("keeps GitHub issue links for a payload that predates the tracker", () => {
    const tracker = trackerHost({
      ticket_source: { kind: "github" },
      settings: {},
      github_repo: "acme/app",
    });
    expect(ticketHref("12", tracker)).toBe("https://github.com/acme/app/issues/12");
    expect(newTicketHref(tracker)).toBe("https://github.com/acme/app/issues/new");
    expect(ticketHref("12", trackerHost({ github_repo: "acme/app" }))).toBe(
      "https://github.com/acme/app/issues/12",
    );
  });

  it("keeps GitLab issue links, on the project's own server", () => {
    const tracker = trackerHost({
      ticket_source: { kind: "gitlab" },
      settings: { gitlab: { base_url: "https://gitlab.example" } },
      github_repo: "group/app",
    });
    expect(ticketHref("12", tracker)).toBe("https://gitlab.example/group/app/-/issues/12");
  });

  it("follows a separate issues repository in an older payload", () => {
    const tracker = trackerHost({
      ticket_source: { kind: "github", external_ref: "acme/issues" },
      github_repo: "acme/app",
    });
    expect(ticketHref("3", tracker)).toBe("https://github.com/acme/issues/issues/3");
  });

  it("links nowhere for another tracker's project the payload does not describe", () => {
    expect(trackerHost({ ticket_source: { kind: "chime" }, github_repo: "acme/app" })).toBeNull();
    expect(trackerHost({ tracker: null, ticket_source: { kind: "chime" } })).toBeNull();
  });

  it("a tracker the server describes is used whatever its kind", () => {
    const jira = {
      kind: "jira",
      name: "Jira",
      ticket_noun: "issue",
      ticket_url: "https://jira.acme.example/browse/{key}",
      new_ticket_url: null,
    };
    const tracker = trackerHost({
      tracker: jira,
      ticket_source: { kind: "jira", external_ref: "ABC" },
      github_repo: "acme/app",
    });
    expect(tracker).toBe(jira);
    expect(ticketHref("ABC-12", tracker)).toBe("https://jira.acme.example/browse/ABC-12");
  });
});

describe("forgeHost with an API display", () => {
  it("lets a custom origin win over the built-in templates", () => {
    const display = {
      kind: "gitlab",
      origin: "https://git.corp.example",
      pull_path: "/-/merge_requests/{number}",
    };
    const host = forgeHost({ kind: "github" }, {}, display);
    expect(host.origin).toBe("https://git.corp.example");
    expect(pullHref("g/app", "5", host)).toBe("https://git.corp.example/g/app/-/merge_requests/5");
  });
});
