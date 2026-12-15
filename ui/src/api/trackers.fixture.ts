/** The installed trackers as `GET /api/trackers` describes them, for the tests that draw the
 *  ticket-source form. Jira's fields and help are the server's own words. */

import type { TrackerOut } from "./types/requests";

export const GITHUB_TRACKER: TrackerOut = {
  kind: "github",
  name: "GitHub",
  code_host: true,
  ref_label: "Issues repository",
  ref_example: "acme/app",
  credentials: [],
  settings_key: null,
  fields: [],
  webhook: false,
  webhook_credential: null,
  max_assignees: null,
  labels_defined_on_use: false,
};

export const GITLAB_TRACKER: TrackerOut = {
  ...GITHUB_TRACKER,
  kind: "gitlab",
  name: "GitLab",
  ref_label: "GitLab project",
  ref_example: "group/app",
};

export const JIRA_TRACKER: TrackerOut = {
  kind: "jira",
  name: "Jira",
  code_host: false,
  ref_label: "Jira project key",
  ref_example: "ABC",
  credentials: ["JIRA_ACCESS_TOKEN", "JIRA_WEBHOOK_SECRET"],
  settings_key: "jira",
  fields: [
    {
      name: "base_url",
      label: "Base URL",
      kind: "url",
      required: true,
      help: "The address you open Jira at, with its path if it has one, such as https://jira.example.com or https://example.com/jira.",
      choices: [],
      default: null,
    },
    {
      name: "issue_type",
      label: "Issue type for new issues",
      kind: "text",
      required: false,
      help: "The issue type of an issue Factorial opens, such as Task or Story.",
      choices: [],
      default: "Task",
    },
    {
      name: "close_transition",
      label: "Close transition",
      kind: "text",
      required: false,
      help: "The transition that closes an issue; leave it empty to use one that leads to a done status.",
      choices: [],
      default: null,
    },
    {
      name: "ca_pem",
      label: "Certificate authority",
      kind: "pem",
      required: false,
      help: "The PEM certificate of the private authority that signed Jira's HTTPS certificate. Leave it empty when a public authority signed it, or one this deployment already trusts.",
      choices: [],
      default: null,
    },
  ],
  webhook: true,
  webhook_credential: "JIRA_WEBHOOK_SECRET",
  max_assignees: 1,
  labels_defined_on_use: true,
};

export const TRACKERS: TrackerOut[] = [GITHUB_TRACKER, GITLAB_TRACKER, JIRA_TRACKER];
