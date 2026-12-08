/**
 * The Git source as a form: the repository host, the connection Factorial reaches it through (the
 * Factorial GitHub App, an App or token of the project's own, or a GitLab URL and token), and the
 * repository. Create project and the Git source page draw the same fields from here, so a project
 * is connected the same way whichever page does it.
 *
 * The Factorial GitHub App takes no credential: the person signs in to GitHub, and that sign-in
 * lists the repositories they may choose. What the API is sent is the names chosen here.
 *
 * Secrets are write-only: each field starts blank, a blank one keeps what is stored, and a new
 * project has nothing stored, so it must give the credential itself (`requireConnection`).
 */

import { type ReactNode, useEffect, useRef, useState } from "react";
import { useCan, useMultiOrg, useOrganizationDetail } from "../../api/organizationQueries";
import { useGitHubApp, usePutGitHubConnection } from "../../api/projectQueries";
import { useGitHubConnection, useGitHubPermissions } from "../../api/queries";
import type { GitHubConnectionIn, GitHubMode, RepositorySearchIn } from "../../api/types/config";
import type { TicketSource } from "../../api/types/projects";
import type { ForgeHost } from "../../forge";
import {
  Button,
  CopyButton,
  ErrorMessage,
  Panel,
  RadioGroup,
  type RadioOption,
  SectionMessage,
  Select,
  TextArea,
  TextField,
} from "../ui";
import { type GitHubReturn, OUTCOME_WORDS } from "./githubReturn";
import { PermissionList } from "./PermissionList";
import { listed, RepositoryPicker, RepositorySelect } from "./RepositoryList";
import { FIELD_WIDTH } from "./RowMessage";

// GitLab has no endpoint for this, and its scopes are fixed by what the GitLab client calls.
const GITLAB_SCOPES = [
  { scope: "api", access: "" },
  { scope: "read_repository", access: "" },
  { scope: "write_repository", access: "" },
];

export type HostKind = "github" | "gitlab";

//: The Git source chooses the host; the ticket source follows it.
export const REPOSITORY_HOSTS = [
  { value: "github", label: "GitHub" },
  { value: "gitlab", label: "GitLab" },
];

const HOST_CARDS: RadioOption[] = [
  { value: "github", label: "GitHub", description: "github.com or GitHub Enterprise Server." },
  { value: "gitlab", label: "GitLab", description: "GitLab.com or a self-managed GitLab." },
];

const MODE_DESCRIPTIONS: Record<GitHubMode, string> = {
  factorial: "Install Factorial's App and sign in. Nothing to paste.",
  app: "An App you registered. Each run gets a one-hour token for this repository only.",
  token: "A token you paste. Every run of the project gets it.",
};

/** A choice as cards, under a visible name: a tile group's own legend is for screen readers. */
function ChoiceCards({
  label,
  name,
  options,
  value,
  onChange,
  help,
  isRequired = false,
}: {
  label: string;
  name: string;
  isRequired?: boolean;
  options: RadioOption[];
  value: string;
  onChange: (value: string) => void;
  help?: string;
}) {
  return (
    <div className="space-y-2">
      <p className="text-body-sm font-semibold text-subtle">
        {label}
        {isRequired && (
          <span aria-hidden="true" className="text-danger">
            {" "}
            *
          </span>
        )}
      </p>
      <RadioGroup
        appearance="tile"
        isRequired={isRequired}
        label={label}
        name={name}
        options={options}
        value={value}
        onChange={onChange}
      />
      {help && <p className="text-body-sm text-subtle">{help}</p>}
    </div>
  );
}

export const HOST_NAMES: Record<HostKind, string> = { github: "GitHub", gitlab: "GitLab" };

const GITHUB_COM = "https://github.com";
/** A typed credential lists with only what is typed beside it, never the stored CA. */
const CA_AGAIN = "Paste the CA certificate too: a new credential does not use the stored one.";

/** The origin a GitHub server URL names: github.com when blank, and `fallback` while what is
 *  typed is not a URL yet, so the links built from it never break. */
export function githubOrigin(serverUrl: string, fallback: string = GITHUB_COM): string {
  if (serverUrl.trim() === "") return GITHUB_COM;
  return urlOrigin(serverUrl) ?? fallback;
}

// The API's own patterns: owner/name on GitHub, any depth of nested groups on GitLab.
const REPO_PATTERN = /^[^/\s]+\/[^/\s]+$/;
const GITLAB_REPO_PATTERN = /^[^/\s]+(?:\/[^/\s]+)+$/;

/** The repository's path from what people paste — its URL, a clone URL, an SSH remote — as the
 *  API's own normalization reads it, so the field can ask for a URL and still check it here.
 *  On GitLab the URL may be on any host, as `forge/repos.py::without_host` takes it; on GitHub
 *  only the project's own server's is stripped, since another host's path names someone else's
 *  repository. */
export function repoName(
  value: string,
  forge: ForgeHost["kind"] = "github",
  origin: string = GITHUB_COM,
): string {
  let text = value.trim();
  if (forge === "gitlab") {
    if (/^https?:\/\//.test(text)) {
      try {
        text = new URL(text).pathname;
      } catch {
        return text;
      }
    } else if (/^[^@\s]+@[^:\s]+:/.test(text)) {
      text = text.slice(text.indexOf(":") + 1);
    }
    return text.replace(/^\/+|\/+$/g, "").replace(/\.git$/, "");
  }
  const host = new URL(origin).host;
  for (const prefix of [`https://${host}/`, `http://${host}/`, `git@${host}:`]) {
    if (text.startsWith(prefix)) text = text.slice(prefix.length);
  }
  return text.replace(/\/+$/, "").replace(/\.git$/, "");
}

/** The `https://host` a pasted repository URL is on, or null for a path or an SSH remote. */
export function urlOrigin(value: string): string | null {
  const text = value.trim();
  if (!/^https?:\/\//.test(text)) return null;
  try {
    const { origin, host } = new URL(text);
    return host ? origin : null;
  } catch {
    return null;
  }
}

export const repoProblemOf = (
  value: string,
  forge: ForgeHost["kind"],
  origin: string = GITHUB_COM,
) => {
  if (forge === "gitlab") {
    return GITLAB_REPO_PATTERN.test(repoName(value, forge))
      ? null
      : "Use the project's GitLab URL, or group/project with any nested groups.";
  }
  const name = repoName(value, forge, origin);
  if (/^[a-z]+:\/\//i.test(name) || /^[^@\s/]+@/.test(name)) {
    return `Use a URL on ${new URL(origin).host} or owner/name. For another server, set its URL under Additional configuration.`;
  }
  return REPO_PATTERN.test(name) ? null : "Use a GitHub URL or owner/name.";
};

/** The project PAT a GitLab project presents in place of a minted token. */
export const GITLAB_TOKEN = "GITLAB_TOKEN";
export const GITLAB_WEBHOOK_SECRET = "GITLAB_WEBHOOK_SECRET";
export const GITLAB_SECRET_LABELS: Record<string, string> = {
  [GITLAB_TOKEN]: "access token",
  [GITLAB_WEBHOOK_SECRET]: "webhook secret",
  GITLAB_CA_BUNDLE: "CA certificate",
};

/** The GitLab half of the Git source: the stored values until the operator types over them. A
 *  secret is never read back, so each starts blank and is sent only when typed. */
function useGitLabDraft(
  projectSettings: Record<string, unknown> | undefined,
  repoOrigin: string | null,
) {
  const stored = (projectSettings?.gitlab ?? {}) as Record<string, unknown>;
  // Only a single-organization deployment reads a CA file path from a project.
  const caPathAllowed = !useMultiOrg();
  const [url, setUrl] = useState(String(stored.base_url ?? ""));
  const [token, setToken] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");
  const [bot, setBot] = useState(String(stored.bot_login ?? ""));
  const [caPath, setCaPath] = useState(String(stored.ca_bundle ?? ""));
  const [ca, setCa] = useState("");
  // A pasted repository URL names its host, so a blank GitLab URL is taken from it.
  const baseUrl = (url.trim() || repoOrigin || "").replace(/\/$/, "");
  const settings = {
    base_url: baseUrl,
    bot_login: bot.trim(),
    ...(caPathAllowed ? { ca_bundle: caPath.trim() } : {}),
  };
  const settingsChanged = Object.entries(settings).some(
    ([key, value]) => value !== String(stored[key] ?? ""),
  );
  const secrets: [string, string][] = [
    [GITLAB_TOKEN, token],
    [GITLAB_WEBHOOK_SECRET, webhookSecret],
    ["GITLAB_CA_BUNDLE", ca],
  ];
  const typed = secrets.some(([, value]) => value.trim() !== "");
  return {
    caPathAllowed,
    settings,
    settingsChanged,
    secrets,
    changed: settingsChanged || typed,
    urlProblem: !/^https?:\/\//.test(baseUrl)
      ? "Enter the GitLab URL, including https://, or paste the repository's full URL."
      : repoOrigin && urlOrigin(baseUrl) !== repoOrigin
        ? `The repository URL is on ${repoOrigin}, not on this GitLab URL.`
        : null,
    clearSecrets: () => {
      setToken("");
      setWebhookSecret("");
      setCa("");
    },
    url,
    setUrl,
    token,
    setToken,
    webhookSecret,
    setWebhookSecret,
    bot,
    setBot,
    caPath,
    setCaPath,
    ca,
    setCa,
  };
}

const GITHUB_MODES: { value: GitHubMode; label: string }[] = [
  { value: "app", label: "GitHub App" },
  { value: "token", label: "Access token" },
];
const FACTORIAL_MODES: { value: GitHubMode; label: string }[] = [
  { value: "factorial", label: "Factorial GitHub App" },
  { value: "app", label: "Your own GitHub App" },
  { value: "token", label: "Access token" },
];

const TOKEN_CONSEQUENCES =
  "Every agent run of this project gets this token, and Factorial does not rotate it. Do not give it Workflows: an agent could then change the CI that runs with your repository's secrets, and Factorial cannot check this. Use an account that cannot approve pull requests here, so an agent cannot approve its own work. A GitHub App is safer: each run gets a one-hour token for this repository only.";

// GitHub's template URL for a fine-grained token: it opens the form with these filled in, and
// the person still picks the repositories and generates it.
export const newTokenUrl = (githubOrigin: string) =>
  `${githubOrigin}/settings/personal-access-tokens/new?name=Factorial&contents=write&issues=write&pull_requests=write&checks=read`;

// GitHub's registration form, filled in from URL parameters. GitHub takes no webhook secret
// this way, and adds Metadata by itself.
const APP_EVENTS = [
  "issues",
  "issue_comment",
  "pull_request",
  "pull_request_review",
  "pull_request_review_comment",
  "push",
  "check_suite",
];
export function newAppUrl(
  permissions: { scope: string; access: string }[],
  webhookUrl: string | undefined,
  githubOrigin: string,
  origin: string = window.location.origin,
): string {
  const params = new URLSearchParams({
    name: "Factorial",
    url: origin,
    public: "false",
  });
  for (const { scope, access } of permissions) {
    if (scope !== "metadata" && access) params.set(scope, access);
  }
  // The stored URL names the App saved now; one registered from here gets another ID.
  if (webhookUrl && !/\/webhooks\/github\/apps\/[^/]+$/.test(webhookUrl)) {
    params.set("webhook_active", "true");
    params.set("webhook_url", webhookUrl);
    for (const event of APP_EVENTS) params.append("events[]", event);
  } else {
    params.set("webhook_active", "false");
  }
  return `${githubOrigin}/settings/apps/new?${params}`;
}

/** What the GitHub connection holds in the form: the stored values until the operator types over
 *  them. A secret is never read back, so each starts blank and is sent only when typed. */
function useConnectionDraft(
  projectId: number,
  returned: GitHubReturn | undefined,
  source: TicketSource | null,
) {
  const storedQuery = useGitHubConnection(projectId);
  const stored = storedQuery.data;
  const reader = useOrganizationDetail();
  const canManage = useCan("projects:manage");
  const app = useGitHubApp(canManage);
  const [mode, setMode_] = useState<GitHubMode | null>(returned?.draft ? "factorial" : null);
  const [appId, setAppId_] = useState<string | null>(null);
  const [botTyped, setBotTyped] = useState<string | null>(null);
  const [privateKey, setPrivateKey] = useState("");
  const [webhookSecret, setWebhookSecret] = useState("");
  const [token, setToken] = useState("");
  const [serverUrl, setServerUrl] = useState<string | null>(null);
  const [ca, setCa] = useState("");
  const [caRemoved, setCaRemoved] = useState(false);
  const server = serverUrl ?? stored?.base_url ?? "";
  // The deployment's App is registered on github.com, so no other server can install it.
  const factorialOffered =
    isGitHubCom(server) && (app.data?.available === true || stored?.mode === "factorial");
  const unconnected = projectId === 0 || (stored !== undefined && stored.mode === null);
  // Its issues would be proved with the code repository, and Jira's cannot be.
  const onForge = source === null || source.kind === "github" || source.kind === "gitlab";
  const preferred =
    mode ?? stored?.mode ?? (unconnected && onForge && app.data?.available ? "factorial" : "app");
  const fallback = stored?.mode && stored.mode !== "factorial" ? stored.mode : "app";
  const current = {
    mode: preferred === "factorial" && !factorialOffered ? fallback : preferred,
    appId: appId ?? stored?.app_id ?? "",
    bot: botTyped ?? stored?.bot_login ?? "",
    serverUrl: server,
  };
  const serverEdited = current.serverUrl.trim() !== (stored?.base_url ?? "");
  // An App's login is read from GitHub; only a token project's can be named by hand.
  const botEdited =
    current.mode === "token" && botTyped !== null && botTyped.trim() !== (stored?.bot_login ?? "");
  const setMode = (value: GitHubMode) => {
    setMode_(value);
    setBotTyped(null);
  };
  const setAppId = (value: string) => {
    setAppId_(value);
    setBotTyped(null);
  };
  const typed = [privateKey, webhookSecret, token, ca].some((value) => value.trim() !== "");
  const changed =
    serverEdited ||
    caRemoved ||
    (stored?.mode
      ? current.mode !== stored.mode || current.appId.trim() !== stored.app_id || botEdited || typed
      : current.appId.trim() !== "" || botEdited || typed);
  const body = (): GitHubConnectionIn => {
    const out: GitHubConnectionIn = { mode: current.mode };
    if (current.mode === "factorial") {
      // The server is left only by saying so.
      return stored?.base_url ? { ...out, base_url: "" } : out;
    }
    if (current.mode === "app") {
      if (current.appId.trim()) out.app_id = current.appId.trim();
      if (privateKey.trim()) out.private_key = privateKey.trim();
    } else if (token.trim()) {
      out.token = token.trim();
    }
    if (webhookSecret.trim()) out.webhook_secret = webhookSecret.trim();
    if (botEdited && current.bot.trim()) out.bot_login = current.bot.trim();
    if (serverEdited) out.base_url = current.serverUrl.trim().replace(/\/+$/, "");
    if (ca.trim()) out.ca_bundle = ca.trim();
    else if (caRemoved) out.ca_bundle = "";
    return out;
  };
  const clearSecrets = () => {
    setPrivateKey("");
    setWebhookSecret("");
    setToken("");
    setCa("");
    setCaRemoved(false);
  };
  const storedSecret = current.mode === "app" ? stored?.private_key_set : stored?.token_set;
  const usesStored =
    stored !== undefined &&
    stored.mode === current.mode &&
    storedSecret === true &&
    !serverEdited &&
    !caRemoved &&
    ![privateKey, token, ca].some((value) => value.trim() !== "") &&
    (current.mode === "token" || current.appId.trim() === stored.app_id);
  /** The credential to list repositories with, or what the form lacks to ask. */
  const search = (): { request: RepositorySearchIn; problem: string | null } => {
    const kind = current.mode === "token" ? "token" : "app";
    if (usesStored) return { request: { kind, project_id: projectId }, problem: null };
    const request: RepositorySearchIn = {
      kind,
      ...(current.serverUrl.trim() && { base_url: current.serverUrl.trim() }),
      ...(ca.trim() && { ca_bundle: ca.trim() }),
      ...(kind === "app"
        ? { app_id: current.appId.trim(), private_key: privateKey.trim() }
        : { token: token.trim() }),
    };
    const given = kind === "app" ? current.appId.trim() && privateKey.trim() : token.trim();
    return {
      request,
      problem: !given
        ? kind === "app"
          ? "Enter the App ID and the private key first."
          : "Enter the access token first."
        : stored?.ca_bundle_set && !serverEdited && !caRemoved && !ca.trim()
          ? CA_AGAIN
          : null,
    };
  };
  return {
    projectId,
    stored,
    app: app.data,
    appQuery: app,
    /** Which connections there are is not known yet, and an unconnected project's default rests
     *  on it. */
    choosing:
      (projectId > 0 && storedQuery.isPending) ||
      (unconnected && (reader.isPending || (canManage && app.isPending))),
    modes: factorialOffered ? FACTORIAL_MODES : GITHUB_MODES,
    search,
    origin: githubOrigin(current.serverUrl, githubOrigin(stored?.base_url ?? "")),
    serverProblem: serverProblemOf(current.serverUrl),
    ...current,
    changed,
    body,
    clearSecrets,
    setMode,
    setAppId,
    setBot: setBotTyped,
    privateKey,
    setPrivateKey,
    webhookSecret,
    setWebhookSecret,
    token,
    setToken,
    setServerUrl,
    ca,
    setCa,
    caRemoved,
    setCaRemoved,
  };
}

/** Whether a server URL names github.com. Text that is not a URL yet names nothing. */
function isGitHubCom(serverUrl: string): boolean {
  return serverUrl.trim() === "" || urlOrigin(serverUrl) === GITHUB_COM;
}

function serverProblemOf(value: string): string | null {
  if (value.trim() === "") return null;
  const origin = urlOrigin(value);
  if (!origin) return "Enter the server's URL, including https://.";
  // The host is also the commit email's domain and the sandbox's egress rule: neither takes one.
  if (new URL(origin).port) {
    return "Leave out the port: GitHub Enterprise Server answers on the default port.";
  }
  return null;
}

/** Settings most projects leave alone, folded away until a server or CA certificate is set. */
function AdditionalConfiguration({ isSet, children }: { isSet: boolean; children: ReactNode }) {
  const [open, setOpen] = useState<boolean | null>(null);
  const isOpen = open ?? isSet;
  return (
    <Panel
      bare
      title="Additional configuration"
      headingLevel={3}
      isCollapsible
      isOpen={isOpen}
      onToggle={() => setOpen(!isOpen)}
      className="-mx-4"
    >
      <div className="space-y-4 px-4 pt-4 pb-2">{children}</div>
    </Panel>
  );
}

const webhookSecretHelp = (stored: boolean | undefined) =>
  `With a webhook, Factorial sees ticket changes the moment they happen, instead of waiting for its next periodic check.${stored ? " Leave blank to keep the stored secret." : ""}`;

/** Reads the App's current login, and its installations, with the stored key. Renaming an App on
 *  GitHub changes its login, and Factorial knows its own comments by the one stored. It sends none
 *  of the form's edits. */
function RefreshBot({ projectId }: { projectId: number }) {
  const refresh = usePutGitHubConnection(projectId);
  return (
    <div className="space-y-2">
      <Button
        type="button"
        isLoading={refresh.isPending}
        onClick={() => refresh.mutate({ mode: "app" })}
      >
        Refresh from GitHub
      </Button>
      <ErrorMessage error={refresh.error} title="Couldn't refresh the bot username" />
      <p role="status" className="text-body-sm text-subtle">
        {refresh.isSuccess ? `GitHub says ${refresh.data.bot_login}.` : ""}
      </p>
    </div>
  );
}

function GitHubCredentialFields({
  draft,
  canManage,
  required = false,
  missing,
}: {
  draft: ReturnType<typeof useConnectionDraft>;
  canManage: boolean;
  /** A new project's: it has no stored credential to keep. */
  required?: boolean;
  /** What that connection still lacks, said once a save was tried. */
  missing: { appId: string | null; secret: string | null };
}) {
  const token = draft.mode === "token";
  const stored = draft.stored;
  const permissions = useGitHubPermissions().data;
  return (
    <>
      {token ? (
        <p className="text-body-sm text-subtlest">{TOKEN_CONSEQUENCES}</p>
      ) : (
        <TextField
          label="App ID"
          autoComplete="off"
          className={FIELD_WIDTH.name}
          isRequired={required}
          readOnly={!canManage}
          value={draft.appId}
          onChange={(event) => draft.setAppId(event.target.value)}
          isMonospaced
          errorMessage={missing.appId ?? undefined}
          helperMessage={
            canManage ? (
              <>
                No App yet?{" "}
                <a
                  href={newAppUrl(permissions ?? [], stored?.webhook_url, draft.origin)}
                  target="_blank"
                  rel="noreferrer"
                  className="underline underline-offset-2"
                >
                  {draft.origin === GITHUB_COM
                    ? "Register one on GitHub"
                    : "Register one on your GitHub Enterprise server"}
                </a>
                , with these permissions filled in. Then install it on the repository.
              </>
            ) : undefined
          }
        />
      )}
      <div>
        {canManage &&
          (token ? (
            <TextField
              label="Access token"
              type="password"
              autoComplete="new-password"
              className={FIELD_WIDTH.repository}
              isRequired={required}
              value={draft.token}
              onChange={(event) => draft.setToken(event.target.value)}
              errorMessage={missing.secret ?? undefined}
              helperMessage={
                <>
                  A fine-grained token.{" "}
                  <a
                    href={newTokenUrl(draft.origin)}
                    target="_blank"
                    rel="noreferrer"
                    className="underline underline-offset-2"
                  >
                    Create one on GitHub
                  </a>
                  .{stored?.token_set && " Leave blank to keep the stored token."}
                </>
              }
            />
          ) : (
            <TextArea
              label="Private key"
              className={FIELD_WIDTH.prose}
              isRequired={required}
              value={draft.privateKey}
              onChange={(event) => draft.setPrivateKey(event.target.value)}
              placeholder="Paste the PEM, from -----BEGIN RSA PRIVATE KEY----- on"
              isMonospaced
              minimumRows={4}
              errorMessage={missing.secret ?? undefined}
              helperMessage={
                stored?.private_key_set ? "Leave blank to keep the stored key." : undefined
              }
            />
          ))}
        <StoredState
          label={token ? "Access token" : "Private key"}
          set={token ? stored?.token_set : stored?.private_key_set}
        />
      </div>
      <PermissionList
        heading={token ? "The token needs these permissions" : "The App needs these permissions"}
        permissions={permissions ?? []}
      />
    </>
  );
}

/** The webhook an own App or token is set up with on GitHub: where it delivers, and its secret. */
function GitHubWebhookFields({
  draft,
  canManage,
}: {
  draft: ReturnType<typeof useConnectionDraft>;
  canManage: boolean;
}) {
  const stored = draft.stored;
  return (
    <>
      {stored?.webhook_url && (
        <div className={FIELD_WIDTH.repository}>
          <div className="flex items-end gap-2">
            <div className="min-w-0 flex-1">
              <TextField label="Webhook URL" readOnly value={stored.webhook_url} isMonospaced />
            </div>
            <CopyButton value={stored.webhook_url} name="Webhook URL" spacing="default" />
          </div>
          <p className="mt-1 text-body-sm text-subtlest">
            Where GitHub delivers this project's webhooks.
          </p>
        </div>
      )}
      <div>
        {canManage && (
          <TextField
            label="Webhook secret"
            type="password"
            autoComplete="new-password"
            className={FIELD_WIDTH.repository}
            value={draft.webhookSecret}
            onChange={(event) => draft.setWebhookSecret(event.target.value)}
            helperMessage={webhookSecretHelp(stored?.webhook_secret_set)}
          />
        )}
        <StoredState label="Webhook secret" set={stored?.webhook_secret_set} />
      </div>
    </>
  );
}

/** What a GitHub connection holds beside its credential and webhook, which most projects leave
 *  alone. */
function GitHubConnectionExtras({
  draft,
  canManage,
}: {
  draft: ReturnType<typeof useConnectionDraft>;
  canManage: boolean;
}) {
  const token = draft.mode === "token";
  const stored = draft.stored;
  const installed = Object.entries(stored?.installations ?? {});
  return (
    <>
      {!token && installed.length > 0 && (
        <div data-installations>
          <h4 className="text-body-sm font-medium text-default">Installed on</h4>
          <ul className="text-body-sm text-subtle">
            {installed.map(([owner, id]) => (
              <li key={owner}>
                {owner} · installation {id}
              </li>
            ))}
          </ul>
        </div>
      )}
      <TextField
        label="Bot username"
        autoComplete="off"
        className={FIELD_WIDTH.name}
        readOnly={!canManage || !token}
        value={draft.bot}
        onChange={(event) => draft.setBot(event.target.value)}
        placeholder="factory-bot[bot]"
        helperMessage={
          token ? "Found from GitHub when left blank." : "Read from the GitHub App when saved."
        }
      />
      {canManage && !token && stored?.mode === "app" && stored.private_key_set && (
        <RefreshBot projectId={draft.projectId} />
      )}
    </>
  );
}

function GitHubServerFields({
  draft,
  canManage,
  children,
}: {
  draft: ReturnType<typeof useConnectionDraft>;
  canManage: boolean;
  /** The connection's extras, above the server's. */
  children?: ReactNode;
}) {
  const stored = draft.stored;
  return (
    <AdditionalConfiguration isSet={draft.serverUrl !== "" || !!stored?.ca_bundle_set}>
      {children}
      <TextField
        label="Server URL"
        className={FIELD_WIDTH.repository}
        readOnly={!canManage}
        value={draft.serverUrl}
        onChange={(event) => draft.setServerUrl(event.target.value)}
        placeholder={GITHUB_COM}
        isMonospaced
        errorMessage={draft.serverProblem ?? undefined}
        helperMessage="For GitHub Enterprise Server 3.10 and later. Leave blank for github.com. Changing it needs the token or private key again, and drops the stored CA certificate. A server on a private network needs a host runtime: cloud sandboxes cannot reach it."
      />
      {draft.mode !== "factorial" && (
        <div>
          {canManage && (
            <TextArea
              label="CA certificate"
              className={FIELD_WIDTH.prose}
              value={draft.ca}
              onChange={(event) => draft.setCa(event.target.value)}
              placeholder="Paste the PEM, from -----BEGIN CERTIFICATE----- on"
              isMonospaced
              minimumRows={4}
              helperMessage={`Optional. For a server behind a private CA.${stored?.ca_bundle_set ? " Leave blank to keep the stored certificate." : ""}`}
            />
          )}
          {draft.caRemoved ? (
            <p data-stored-state className="pt-1 text-body-sm text-subtle">
              CA certificate: Removed on save
            </p>
          ) : (
            <StoredState label="CA certificate" set={stored?.ca_bundle_set} />
          )}
          {canManage && stored?.ca_bundle_set && !draft.caRemoved && (
            <Button spacing="compact" className="mt-1" onClick={() => draft.setCaRemoved(true)}>
              Remove certificate
            </Button>
          )}
        </div>
      )}
    </AdditionalConfiguration>
  );
}

function GitLabConnectionFields({
  draft,
  canManage,
  required,
  tokenStored,
  tokenProblem,
}: {
  draft: ReturnType<typeof useGitLabDraft>;
  canManage: boolean;
  required: boolean;
  tokenStored: boolean;
  tokenProblem: string | null;
}) {
  return (
    <>
      {canManage && (
        <>
          <TextField
            label="Access token"
            type="password"
            autoComplete="new-password"
            className={FIELD_WIDTH.repository}
            isRequired={required}
            value={draft.token}
            onChange={(event) => draft.setToken(event.target.value)}
            helperMessage={`A group or project access token, held by a Maintainer.${tokenStored ? " Leave blank to keep the stored token." : ""}`}
            errorMessage={tokenProblem ?? undefined}
          />
          <PermissionList heading="The token needs these scopes" permissions={GITLAB_SCOPES} />
        </>
      )}
    </>
  );
}

function GitLabServerFields({
  draft,
  canManage,
  caStored,
  children,
}: {
  draft: ReturnType<typeof useGitLabDraft>;
  canManage: boolean;
  caStored: boolean;
  /** The connection's extras, above the server's. */
  children?: ReactNode;
}) {
  return (
    <AdditionalConfiguration isSet={draft.caPath !== "" || caStored}>
      {children}
      {draft.caPathAllowed && (
        <TextField
          label="CA bundle path"
          className={FIELD_WIDTH.repository}
          readOnly={!canManage}
          value={draft.caPath}
          onChange={(event) => draft.setCaPath(event.target.value)}
          placeholder="/etc/ssl/certs/org-ca.pem"
          isMonospaced
          helperMessage="Optional PEM file on this host. Any private CA."
        />
      )}
      {canManage && (
        <TextArea
          label="CA bundle PEM"
          className={FIELD_WIDTH.prose}
          value={draft.ca}
          onChange={(event) => draft.setCa(event.target.value)}
          placeholder="Paste the PEM, from -----BEGIN CERTIFICATE----- on"
          isMonospaced
          minimumRows={4}
          helperMessage="Optional. Paste extra CA certificates. Stored as GITLAB_CA_BUNDLE. Leave blank to keep the stored bundle."
        />
      )}
    </AdditionalConfiguration>
  );
}

/** Whether a write-only value is stored: the API says so and never returns the value. */
function StoredState({ label, set }: { label: string; set: boolean | undefined }) {
  if (set === undefined) return null;
  return (
    <p data-stored-state className="pt-1 text-body-sm text-subtle">
      {label}: {set ? "Stored" : "Not set"}
    </p>
  );
}

/** The sign-in behind the Factorial GitHub App, and the repository chosen from its list. */
function useFactorialDraft(
  github: ReturnType<typeof useConnectionDraft>,
  repo: string,
  source: TicketSource | null,
  codeRepository: string,
) {
  const app = github.app;
  const [now, setNow] = useState(Date.now);
  const expires = app?.login && app.expires_at ? Date.parse(app.expires_at) : null;
  useEffect(() => {
    if (expires === null) return;
    // A busy event loop can run a timer before Date.now() reaches its due time, and a wake that
    // still reads the sign-in as current would leave it shown as current for good.
    let timer = 0;
    const wake = () => {
      const left = expires - Date.now();
      if (left > 0) timer = window.setTimeout(wake, left);
      else setNow(Date.now());
    };
    timer = window.setTimeout(wake, Math.max(0, expires - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expires]);
  const elsewhere = issuesElsewhere({ github_repo: codeRepository, ticket_source: source });
  const names = app?.repositories.map((each) => each.full_name) ?? [];
  const path = repoName(repo, "github");
  const repository = listed(names, path) ?? path;
  /** What stops a save at `at`: asked again as it starts, since the sign-in runs out. */
  const problems = (at: number) => {
    const current = expires !== null && expires > at;
    return {
      signIn: !app?.available
        ? "Choose another connection, or wait until the Factorial GitHub App can be used."
        : current
          ? null
          : expires === null
            ? "Connect to GitHub before you save."
            : "Your GitHub sign-in expired. Connect to GitHub again before you save.",
      repository:
        current && !listed(names, repository) ? "Choose a repository from the list." : null,
    };
  };
  return {
    app,
    names,
    login: app?.login ?? null,
    expired: expires !== null && expires <= now,
    repository,
    /** A source of another kind is not this form's to move. */
    hasIssues: source === null || source.kind === "github" || source.kind === "gitlab",
    /** Where issues come from now, when a save would bring them to the code repository. */
    issuesElsewhere: elsewhere,
    problems: problems(now),
    check: () => {
      const at = Date.now();
      setNow(at);
      return Object.values(problems(at)).every((problem) => problem === null);
    },
  };
}

/** The whole Git source a form holds. The repository is the caller's, since the Git source page
 *  reads it to decide which checks to show; everything else lives here. */
export function useGitSource({
  projectId,
  initialHost,
  repo,
  settings,
  secretNames,
  ticketSource = null,
  codeRepository = "",
  returned,
  requireConnection = false,
}: {
  /** 0 for a project not created yet: there is no stored connection to read. */
  projectId: number;
  initialHost: HostKind;
  repo: string;
  settings: Record<string, unknown> | undefined;
  secretNames: readonly string[];
  /** What the project stores, for the Factorial GitHub App's two repositories. */
  ticketSource?: TicketSource | null;
  codeRepository?: string;
  /** What a trip to GitHub brought back to this page. */
  returned?: GitHubReturn;
  requireConnection?: boolean;
}) {
  const [host, setHost] = useState<HostKind>(initialHost);
  const github = useConnectionDraft(projectId, returned, ticketSource);
  const gitlabDraft = useGitLabDraft(settings, urlOrigin(repo));
  const proof = useFactorialDraft(github, repo, ticketSource, codeRepository);
  const [outcome, setOutcome] = useState(returned?.outcome ?? null);
  useEffect(() => {
    if (proof.login !== null) setOutcome(null);
  }, [proof.login]);
  const gitlab = host === "gitlab";
  const factorial = !gitlab && github.mode === "factorial";
  const appMode = github.mode === "app";
  // The Factorial GitHub App leaves no credential behind for another connection to keep.
  const mustGive =
    requireConnection || (github.stored?.mode === "factorial" && github.mode !== "factorial");
  const githubMissing =
    mustGive && !gitlab && !factorial
      ? {
          appId: appMode && github.appId.trim() === "" ? "Enter the App ID." : null,
          secret: appMode
            ? github.privateKey.trim() === ""
              ? "Paste the App's private key."
              : null
            : github.token.trim() === ""
              ? "Paste an access token."
              : null,
        }
      : { appId: null, secret: null };
  const repoProblem = factorial
    ? proof.problems.repository
    : repoProblemOf(repo, host, github.origin);
  const urlProblem = gitlab ? gitlabDraft.urlProblem : null;
  const gitlabTokenStored = secretNames.includes(GITLAB_TOKEN);
  const gitlabWebhookStored = secretNames.includes(GITLAB_WEBHOOK_SECRET);
  const gitlabCaStored = secretNames.includes("GITLAB_CA_BUNDLE");
  // Elsewhere a blank token keeps the stored one, or the deployment's on a single-organization
  // install, which the form cannot see.
  const tokenProblem =
    requireConnection && gitlab && gitlabDraft.token.trim() === ""
      ? "Paste a GitLab access token."
      : null;
  const repoPath = factorial ? proof.repository : repoName(repo, host, github.origin);
  const gitlabSearch = (): { request: RepositorySearchIn; problem: string | null } => {
    // Never the URL taken from the repository field: the picker holds that field and is keyed by
    // this request, so a keystroke there would remount it under the cursor.
    const base_url = gitlabDraft.url.trim().replace(/\/$/, "");
    const given = Object.fromEntries(gitlabDraft.secrets) as Record<string, string>;
    const token = given[GITLAB_TOKEN]?.trim() ?? "";
    const ca = given.GITLAB_CA_BUNDLE?.trim() ?? "";
    const stored = (settings?.gitlab ?? {}) as Record<string, unknown>;
    const moved = base_url !== String(stored.base_url ?? "").replace(/\/$/, "");
    if (gitlabTokenStored && initialHost === "gitlab" && !moved && !token && !ca) {
      return { request: { kind: "gitlab", project_id: projectId }, problem: null };
    }
    return {
      request: { kind: "gitlab", base_url, token, ...(ca && { ca_bundle: ca }) },
      problem: !/^https?:\/\//.test(base_url)
        ? "Enter the GitLab URL first."
        : token === ""
          ? "Enter the access token first."
          : gitlabCaStored && !moved && !ca
            ? CA_AGAIN
            : null,
    };
  };
  return {
    projectId,
    host,
    setHost,
    gitlab,
    factorial,
    proof,
    /** A sign-in seen since is the later news, even once it runs out. */
    outcomeWords:
      outcome && outcome !== "connected" && proof.login === null ? OUTCOME_WORDS[outcome] : null,
    name: HOST_NAMES[host],
    github,
    gitlabDraft,
    repoProblem,
    urlProblem,
    tokenProblem,
    gitlabTokenStored,
    gitlabSecretsStored: gitlabTokenStored || gitlabWebhookStored || gitlabCaStored,
    gitlabWebhookStored,
    gitlabCaStored,
    githubMissing,
    requireConnection,
    mustGive,
    /** Asked as a save starts. */
    check: (): boolean => {
      if (factorial) return proof.check() && github.serverProblem === null;
      return (
        (gitlab || !github.choosing) &&
        [
          repoProblem,
          urlProblem,
          tokenProblem,
          gitlab ? null : github.serverProblem,
          githubMissing.appId,
          githubMissing.secret,
        ].every((problem) => problem === null)
      );
    },
    repoPath,
    /** The repository whose issues become tickets, for a new project. */
    issuesPath: repoPath,
    /** Whether the connection differs from what is stored. An unconnected project's opens on the
     *  Factorial GitHub App, which is a choice only once the person signs in to it. */
    connectionChanged: gitlab
      ? gitlabDraft.changed
      : github.changed ||
        (factorial &&
          (proof.issuesElsewhere !== null ||
            (github.stored?.mode === null && proof.login !== null && !proof.expired))),
    /** Whether the form shows these repositories already. */
    drawnAs: (at: Repositories): boolean =>
      at.repo.toLowerCase() === proof.repository.toLowerCase() && at.issues === null,
    /** A trip that left this very form: the focus goes to what it brought. */
    cameBack: !!returned?.draft,
    /** The settings keys this form owns: the host, and GitLab's own. */
    settingsFor: (): Record<string, unknown> => ({
      forge: host,
      ...(gitlab && { gitlab: gitlabDraft.settings }),
    }),
    /** The GitHub connection to send, saved after the repository: the route looks up an
     *  installation for each repository the project reads. The Factorial GitHub App's names the
     *  repositories drawn here, which is the choice the API binds: never what the project says. */
    connection: (): GitHubConnectionIn | null => {
      if (gitlab) return null;
      if (factorial) {
        return {
          ...github.body(),
          repository: proof.repository,
          intake_repository: null,
        };
      }
      return github.changed ? github.body() : null;
    },
    search: gitlab ? gitlabSearch : github.search,
    /** The GitLab secrets typed, each to store as a project secret. */
    secrets: (): [string, string][] =>
      gitlab
        ? gitlabDraft.secrets
            .filter(([, value]) => value.trim() !== "")
            .map(([name, value]) => [name, value.trim()])
        : [],
    clearSecrets: () => {
      github.clearSecrets();
      gitlabDraft.clearSecrets();
    },
  };
}

export type GitSource = ReturnType<typeof useGitSource>;

/** The sign-in that stands in for a credential. */
function FactorialSignIn({
  source,
  attempted,
  onSignIn,
}: {
  source: GitSource;
  attempted: boolean;
  onSignIn: (install?: boolean) => void;
}) {
  const { proof } = source;
  const signedIn = proof.login !== null && !proof.expired;
  const app = source.github.appQuery;
  return (
    <div className="space-y-2" data-factorial-sign-in>
      <ErrorMessage
        error={app.error}
        title="Couldn't check the Factorial GitHub App"
        onRetry={() => app.refetch()}
      />
      {proof.app?.available && !signedIn && (
        <Button type="button" onClick={() => onSignIn(!proof.expired)}>
          Connect to GitHub
        </Button>
      )}
      <p role="status" className="text-body-sm text-subtle">
        {!proof.app
          ? ""
          : !proof.app.available
            ? "The Factorial GitHub App is not set up on this deployment."
            : signedIn
              ? `Signed in as ${proof.login}.`
              : proof.expired
                ? "Your GitHub sign-in expired. Connect to GitHub again."
                : "Sign in to choose from the repositories you administer. Factorial does not keep your GitHub sign-in."}
      </p>
      {attempted && proof.problems.signIn && (
        <p role="alert" className="text-body-sm text-danger">
          {proof.problems.signIn}
        </p>
      )}
    </div>
  );
}

function FactorialRepository({
  source,
  onRepo,
  canManage,
  attempted,
  repoNote,
  onSignIn,
}: {
  source: GitSource;
  onRepo: (repo: string) => void;
  canManage: boolean;
  attempted: boolean;
  repoNote?: ReactNode;
  onSignIn: (install?: boolean) => void;
}) {
  const { proof } = source;
  const open = canManage && proof.login !== null;
  const empty = open && proof.names.length === 0;
  return (
    <>
      <div className={FIELD_WIDTH.repository} data-repository>
        <RepositorySelect
          label="Repository"
          names={open ? proof.names : proof.repository ? [proof.repository] : []}
          value={proof.repository}
          onChange={onRepo}
          strict
          isRequired
          disabled={!open || empty}
          errorMessage={(attempted && proof.problems.repository) || undefined}
          helperMessage="Where the project's source code lives. The list holds the repositories you administer that the App is installed on."
        />
        {repoNote}
      </div>
      {open && (
        <div className="space-y-2">
          <p role="status" className="text-body-sm text-subtle">
            {empty
              ? `The App is installed on no repository that ${proof.login} administers. Install it on GitHub, which brings you back here. An organization owner may have to approve the install.`
              : proof.app?.truncated
                ? "GitHub listed more repositories than are shown here. If yours is missing, install the App on fewer repositories, then refresh the list."
                : ""}
          </p>
          {!empty && (
            <p className="text-body-sm text-subtle">
              Missing one? Add it to the App on GitHub, which brings you back here with the list
              refreshed.
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2" data-repository-actions>
            <Button
              type="button"
              appearance={empty ? "primary" : "default"}
              spacing={empty ? "default" : "compact"}
              onClick={() => onSignIn(true)}
            >
              {empty ? "Install the Factorial App" : "Add repositories on GitHub"}
            </Button>
            <Button
              type="button"
              spacing={empty ? "default" : "compact"}
              iconBefore="refresh"
              onClick={() => onSignIn()}
            >
              Refresh list
            </Button>
          </div>
        </div>
      )}
      {open && proof.issuesElsewhere && (
        <p className="text-body-sm text-subtle">
          {`Issues come from ${proof.issuesElsewhere} now. With the Factorial GitHub App they come from the repository above, so saving moves them there.`}
        </p>
      )}
    </>
  );
}

/** Where a project's issues come from when that is not its code repository. */
export function issuesElsewhere(project: {
  github_repo: string;
  ticket_source?: TicketSource | null;
}): string | null {
  const source = project.ticket_source;
  return source?.kind === "github" &&
    source.external_ref.toLowerCase() !== project.github_repo.toLowerCase()
    ? source.external_ref
    : null;
}

/** After a save whose connection was refused: the repository went first. */
export const REPOSITORY_STORED = "The repository was stored, but the project is not connected.";

export type Repositories = { repo: string; issues: string | null };

/** The project's repositories, when someone else moved them from what the form was drawn with. The
 *  form never takes them: they would be sent as this person's choice. */
export function RepositoriesMoved({ at }: { at: Repositories | null }) {
  if (!at) return null;
  return (
    <SectionMessage appearance="warning" title="The project's repositories changed" isAlert>
      {`The code repository is now ${at.repo}${at.issues ? ` and issues come from ${at.issues}` : ""}. Someone else may have moved them. The form still shows your choice, and saving puts the project back on it.`}
    </SectionMessage>
  );
}

/** The Git source's fields, in the order a person fills them: host, how Factorial connects, its
 *  credential, then the repository it reaches, and what most projects leave alone folded below. */
export function GitSourceFields({
  source,
  repo,
  onRepo,
  canManage,
  attempted,
  hostFixed = false,
  hostHelp,
  repoNote,
  onSignIn,
  cards = false,
}: {
  source: GitSource;
  repo: string;
  onRepo: (repo: string) => void;
  canManage: boolean;
  attempted: boolean;
  /** The host cannot change; `hostHelp` says why. */
  hostFixed?: boolean;
  hostHelp?: string;
  /** Said under the repository field: whether Factorial can reach it. */
  repoNote?: ReactNode;
  /** Leave for GitHub's sign-in, keeping what the page holds. */
  onSignIn: (install?: boolean) => void;
  /** The host and the GitHub connection as cards rather than dropdowns: the create page. */
  cards?: boolean;
}) {
  const fixed = !canManage;
  const { github, gitlabDraft } = source;
  const list = source.search();
  const fields = useRef<HTMLDivElement>(null);
  const placed = useRef<"no" | "message" | "done">(source.cameBack ? "no" : "done");
  // After a trip to GitHub the focus goes to what it brought: the list, or why there is none, and
  // from a message that a sign-in took away on to the list. Never from a control someone is in.
  useEffect(() => {
    if (placed.current === "done") return;
    if (document.activeElement?.matches("input, select, textarea, button, a")) {
      placed.current = "done";
      return;
    }
    const of = (selector: string) => fields.current?.querySelector<HTMLElement>(selector);
    const message = of("[data-outcome]");
    if (message && placed.current === "message") return;
    const target =
      message ??
      of("[data-repository] select:not(:disabled)") ??
      of("[data-repository-actions] button");
    if (!target) return;
    placed.current = message ? "message" : "done";
    // Two frames: the shell puts the focus on a new page's title in the first.
    requestAnimationFrame(() => requestAnimationFrame(() => target.focus()));
  });
  const repoField = (
    <TextField
      label="Repository URL"
      isRequired
      readOnly={fixed}
      value={repo}
      onChange={(event) => onRepo(event.target.value)}
      placeholder={
        source.gitlab ? "https://gitlab.example.com/group/project" : `${github.origin}/acme/widgets`
      }
      isMonospaced
      helperMessage="Where the project's source code lives."
      errorMessage={
        (attempted || repo.trim() !== "") && source.repoProblem ? source.repoProblem : undefined
      }
    />
  );
  return (
    <div ref={fields} className="space-y-4">
      {source.outcomeWords && !source.gitlab && (
        <div data-outcome tabIndex={-1}>
          <SectionMessage appearance="warning" title="The GitHub sign-in did not finish" isAlert>
            {source.outcomeWords}
          </SectionMessage>
        </div>
      )}
      {cards && !fixed && !hostFixed ? (
        <ChoiceCards
          label="Repository host"
          name="host"
          isRequired={source.requireConnection}
          options={HOST_CARDS}
          value={source.host}
          onChange={(value) => source.setHost(value === "gitlab" ? "gitlab" : "github")}
          help={hostHelp ?? `Tickets come from ${source.name} Issues, through this connection.`}
        />
      ) : (
        <Select
          label="Repository host"
          width="large"
          isRequired={source.requireConnection}
          options={REPOSITORY_HOSTS}
          value={source.host}
          disabled={fixed || hostFixed}
          onChange={(event) =>
            source.setHost(event.target.value === "gitlab" ? "gitlab" : "github")
          }
          helperMessage={
            hostHelp ?? `Tickets come from ${source.name} Issues, through this connection.`
          }
        />
      )}
      {source.gitlab ? (
        <>
          <TextField
            label="GitLab URL"
            className={FIELD_WIDTH.repository}
            readOnly={fixed}
            value={gitlabDraft.url}
            onChange={(event) => gitlabDraft.setUrl(event.target.value)}
            placeholder="https://gitlab.example.com"
            isMonospaced
            helperMessage={`Taken from the repository URL when left blank.${source.gitlabSecretsStored ? " A new server removes the stored access token, webhook secret and CA certificate." : ""}`}
            errorMessage={attempted && source.urlProblem ? source.urlProblem : undefined}
          />
          <GitLabConnectionFields
            draft={gitlabDraft}
            canManage={canManage}
            required={source.requireConnection}
            tokenStored={source.gitlabTokenStored}
            tokenProblem={attempted ? source.tokenProblem : null}
          />
        </>
      ) : github.choosing ? (
        <p role="status" className="text-body-sm text-subtle">
          Checking which connections are available.
        </p>
      ) : (
        <>
          {cards && !fixed ? (
            <ChoiceCards
              label="Connect with"
              name="github-mode"
              options={github.modes.map((each) => ({
                ...each,
                description: MODE_DESCRIPTIONS[each.value],
              }))}
              value={github.mode}
              onChange={(value) =>
                github.setMode(github.modes.find((each) => each.value === value)?.value ?? "app")
              }
            />
          ) : (
            <Select
              label="Connect with"
              width="large"
              options={github.modes}
              value={github.mode}
              disabled={fixed}
              onChange={(event) =>
                github.setMode(
                  github.modes.find((each) => each.value === event.target.value)?.value ?? "app",
                )
              }
            />
          )}
          {source.factorial ? (
            canManage && (
              <FactorialSignIn source={source} attempted={attempted} onSignIn={onSignIn} />
            )
          ) : (
            <GitHubCredentialFields
              draft={github}
              canManage={canManage}
              required={source.mustGive}
              missing={attempted ? source.githubMissing : { appId: null, secret: null }}
            />
          )}
        </>
      )}
      {source.factorial ? (
        <FactorialRepository
          source={source}
          onRepo={onRepo}
          canManage={canManage}
          attempted={attempted}
          repoNote={repoNote}
          onSignIn={onSignIn}
        />
      ) : (
        <div className={FIELD_WIDTH.repository}>
          {canManage && github.choosing && !source.gitlab ? (
            <Select
              label="Repository"
              disabled
              value={source.repoPath}
              onChange={() => undefined}
              options={[
                { value: source.repoPath, label: source.repoPath || "Loading repositories…" },
              ]}
            />
          ) : canManage ? (
            <RepositoryPicker
              // Another credential's list, or an answer still on its way, must not stay.
              key={JSON.stringify(list.request)}
              label="Repository"
              request={list.request}
              problem={list.problem}
              // Only a project with no credential at all, which may be saved without one.
              optional={
                !source.mustGive &&
                !source.requireConnection &&
                (source.gitlab ? !source.gitlabTokenStored : !github.stored?.mode)
              }
              value={source.repoPath}
              // GitLab's URL may be named by the repository's alone, which a bare path would drop.
              onPick={(name) =>
                onRepo(
                  source.gitlab && gitlabDraft.url.trim() === ""
                    ? `${gitlabDraft.settings.base_url}/${name}`
                    : name,
                )
              }
              field={repoField}
            />
          ) : (
            repoField
          )}
          {repoNote}
        </div>
      )}
      {source.gitlab ? (
        <>
          {canManage && (
            <TextField
              label="Webhook secret"
              type="password"
              autoComplete="new-password"
              className={FIELD_WIDTH.repository}
              value={gitlabDraft.webhookSecret}
              onChange={(event) => gitlabDraft.setWebhookSecret(event.target.value)}
              helperMessage={webhookSecretHelp(source.gitlabWebhookStored)}
            />
          )}
          <GitLabServerFields
            draft={gitlabDraft}
            canManage={canManage}
            caStored={source.gitlabCaStored}
          >
            <TextField
              label="Bot username"
              autoComplete="off"
              className={FIELD_WIDTH.name}
              readOnly={!canManage}
              value={gitlabDraft.bot}
              onChange={(event) => gitlabDraft.setBot(event.target.value)}
              placeholder="factory-bot"
              helperMessage="Optional. The GitLab username that owns the token. Factorial uses it to ignore its own comments."
            />
          </GitLabServerFields>
        </>
      ) : (
        !github.choosing && (
          <>
            {!source.factorial && <GitHubWebhookFields draft={github} canManage={canManage} />}
            <GitHubServerFields draft={github} canManage={canManage}>
              {!source.factorial && <GitHubConnectionExtras draft={github} canManage={canManage} />}
            </GitHubServerFields>
          </>
        )
      )}
    </div>
  );
}
