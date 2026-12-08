"""Saving and reading a project's GitHub connection.

The one writer of `project.settings["github"]` and of the connection's stored secrets. A save
looks the credential up on GitHub first, so a connection that is stored always has its bot login
and the installation of every owner the project touches: neither is looked up during a tick.
It asks GitHub before it locks the project row, so a slow GitHub holds up no edit of the project,
and refuses when the project's repositories moved while it asked.

Two savers, one per kind of authority. `app` and `token` store a credential someone typed. Mode
`factorial` stores none: it takes the repository IDs from the caller's own proof
(`services.github_app`), and nothing a request says can name one. No other code writes the mode.
Importable without a request, for the script that moves a deployment's App onto its projects.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from urllib.parse import urlsplit

from githubkit.exception import RequestError, RequestFailed
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from orchestrator.api.schemas.admin import GitHubConnectionIn, GitHubConnectionOut
from orchestrator.api.services.errors import (
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    UpstreamFailed,
    as_sentence,
)
from orchestrator.api.services.github_app import (
    Person,
    ProvenRepository,
    may_manage,
    unexpired_proof,
)
from orchestrator.db.models import Project
from orchestrator.forge.host import GITHUB_ORIGIN, github_host, github_origin
from orchestrator.forge.hosts import (
    HostLookupFailed,
    HostRefused,
    check_project_github,
    checked_github_host,
)
from orchestrator.github.client import GitHubClient
from orchestrator.github.connection import (
    CONNECTION_SECRETS,
    PRIVATE_KEY_SECRET,
    TOKEN_SECRET,
    WEBHOOK_SECRET,
    GitHubConnection,
    github_bag,
    github_repos,
    project_bot_login,
)
from orchestrator.github.errors import AppCredentialError, TokenScopeNotGranted, split_repo
from orchestrator.github.private_key import private_key_problem
from orchestrator.secrets import store
from orchestrator.settings import APP_PREFIX, GitHubAppSettings, is_loopback_host

__all__ = ["connection_out", "save_github_connection", "webhook_url"]

logger = logging.getLogger(__name__)


def _given(value: SecretStr | None) -> SecretStr | None:
    return value if value is not None and value.get_secret_value().strip() else None


def webhook_url(base: str, project: Project) -> str:
    """Empty in mode `factorial`: the deployment's App has its webhook already."""
    bag = github_bag(project)
    mode = bag.get("mode")
    if mode == "app":
        tail = f"/webhooks/github/apps/{bag.get('app_id') or ''}"
    elif mode == "token":
        tail = f"/webhooks/github/projects/{project.id}"
    else:
        return ""
    return "" if is_loopback_host(urlsplit(base).hostname or "") else f"{base}{tail}"


async def connection_out(
    session: AsyncSession, project: Project, *, base_url: str = APP_PREFIX
) -> GitHubConnectionOut:
    bag = github_bag(project)
    mode = bag.get("mode")
    names = set(await store.list_names(session, project.id))
    installations = bag.get("installations")
    return GitHubConnectionOut(
        mode=mode if mode in ("app", "token", "factorial") else None,
        app_id=str(bag.get("app_id") or ""),
        bot_login=project_bot_login(project),
        installations=dict(installations) if isinstance(installations, dict) else {},
        private_key_set=PRIVATE_KEY_SECRET in names,
        webhook_secret_set=mode != "factorial" and WEBHOOK_SECRET in names,
        token_set=TOKEN_SECRET in names,
        webhook_url=webhook_url(base_url, project),
        base_url=str(bag.get("base_url") or ""),
        ca_bundle_set=bool(str(bag.get("ca_bundle") or "").strip()),
    )


async def _locked(session: AsyncSession, project_id: int) -> Project:
    """The project row, locked and re-read: an edit committed since this session read it shows.
    `FOR NO KEY UPDATE`, as every editor of the project but a PATCH takes it: a webhook's event
    insert, which names the project, need not wait for the save."""
    project = (
        await session.execute(
            select(Project)
            .where(Project.id == project_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if project is None:
        raise NotFound("Project not found.")
    return project


async def save_github_connection(
    session: AsyncSession,
    project: Project,
    change: GitHubConnectionIn,
    *,
    client_for: Callable[[GitHubConnection], GitHubClient] = GitHubClient,
    by: str,
    base_url: str = APP_PREFIX,
    shared_app: GitHubAppSettings | None = None,
    person: Person | None = None,
) -> GitHubConnectionOut:
    """Takes the project row's lock itself, after GitHub has answered; a caller already holding
    it, in the same transaction, re-locks it at no cost. `person` is the signed-in dashboard
    session, None for the API token; mode `factorial` needs one."""
    if change.mode == "factorial":
        return await _save_shared(
            session,
            project,
            change,
            client_for=client_for,
            by=by,
            base_url=base_url,
            app=shared_app,
            person=person,
        )
    if change.repository is not None or change.intake_repository is not None:
        raise Invalid("Only the Factorial GitHub App takes a repository choice.")
    bag = copy.deepcopy(github_bag(project))
    same_mode = bag.get("mode") == change.mode
    leaving_shared = bag.get("mode") == "factorial"
    given_key, given_token = _given(change.private_key), _given(change.token)
    given_webhook = _given(change.webhook_secret)
    if change.mode == "app" and given_key is not None:
        problem = private_key_problem(given_key.get_secret_value())
        if problem is not None:
            raise Invalid(problem)
    name = PRIVATE_KEY_SECRET if change.mode == "app" else TOKEN_SECRET
    given = given_key if change.mode == "app" else given_token
    # Never a row left from before mode `factorial`: the person leaving it must hold a credential.
    secret = given
    if secret is None and not leaving_shared:
        secret = (await store.get_many(session, project.id, {name})).get(name)

    host = {
        key: (given_host.strip() if given_host is not None else str(bag.get(key) or ""))
        for key, given_host in (("base_url", change.base_url), ("ca_bundle", change.ca_bundle))
    }
    try:
        check_project_github({"github": host})
        host["base_url"] = github_origin(host["base_url"])
        if (host["base_url"] or GITHUB_ORIGIN) != (
            github_origin(str(bag.get("base_url") or "")) or GITHUB_ORIGIN
        ):
            # The stored secret and CA were checked against the old server only: a newly named
            # one could be anyone's, and must never see them.
            if given is None:
                raise Invalid(
                    "Enter the GitHub App's private key again for the new server URL."
                    if change.mode == "app"
                    else "Enter the GitHub token again for the new server URL."
                )
            if change.ca_bundle is None:
                host["ca_bundle"] = ""
        forge = await checked_github_host({"github": host})
    except HostRefused as exc:
        raise Invalid(as_sentence(str(exc))) from exc
    except HostLookupFailed as exc:
        raise UpstreamFailed(as_sentence(str(exc))) from exc

    app_id = (change.app_id or "").strip() or (str(bag.get("app_id") or "") if same_mode else "")
    if change.mode == "app":
        if not app_id:
            raise Invalid("Enter the GitHub App's ID.")
        if secret is None or not secret.get_secret_value():
            raise Invalid("Enter the GitHub App's private key.")
        key, token = secret, None
    else:
        if secret is None or not secret.get_secret_value():
            raise Invalid("Enter a GitHub token.")
        key, token, app_id = None, secret, ""

    connection = GitHubConnection(
        mode=change.mode,
        app_id=app_id,
        private_key=key,
        token=token,
        webhook_secret=given_webhook,
        bot_login="",
        installations={},
        host=forge,
    )
    client = client_for(connection)
    bot_login = ""
    installations: dict[str, int] = {}
    repos = await github_repos(session, project)
    try:
        if change.mode == "app":
            bot_login = await client.describe_app()
            for repo in repos:
                owner = split_repo(repo)[0]
                if owner not in installations:
                    installations[owner] = await client.installation_for(repo)
        else:
            login = await client.describe_token_owner()
            typed = (change.bot_login or "").strip()
            if typed and typed.lower() != login.lower():
                raise Invalid(
                    f"This token belongs to {login}. Leave Bot username blank or enter {login}."
                )
            bot_login = login
    except AppCredentialError as exc:
        raise Invalid(as_sentence(str(exc))) from exc
    except RequestFailed as exc:
        if exc.response.status_code in (401, 403):
            raise Invalid("GitHub refused this credential.") from exc
        raise UpstreamFailed(f"GitHub answered {exc.response.status_code}. Try again.") from exc
    except RequestError as exc:
        raise UpstreamFailed("GitHub could not be reached. Try again.") from exc
    if not bot_login:
        raise Invalid("GitHub did not say which login this credential acts as. Enter it.")

    # What was checked against GitHub must still be what is stored: another save in between
    # would otherwise leave one App's id beside another's key, or installations for old repos.
    project = await _locked(session, project.id)
    moved = [repo.lower() for repo in await github_repos(session, project)] != [
        repo.lower() for repo in repos
    ]
    rekeyed = False
    if given is None:
        rekeyed = (await store.get_many(session, project.id, {name})).get(name) != secret
    if moved or rekeyed or github_bag(project) != bag:
        raise Conflict("The project changed while saving. Save again.")
    if given is not None:
        await store.put(session, project.id, name, given.get_secret_value())
    if given_webhook is not None:
        await store.put(session, project.id, WEBHOOK_SECRET, given_webhook.get_secret_value())
    elif leaving_shared:
        await store.delete(session, project.id, WEBHOOK_SECRET)
    await store.delete(
        session, project.id, TOKEN_SECRET if change.mode == "app" else PRIVATE_KEY_SECRET
    )

    settings = dict(project.settings) if isinstance(project.settings, dict) else {}
    new_bag: dict[str, object] = {
        "mode": change.mode,
        "bot_login": bot_login,
        "installations": installations,
    }
    if change.mode == "app":
        new_bag["app_id"] = app_id
    new_bag.update({key: value for key, value in host.items() if value})
    settings["github"] = new_bag
    project.settings = settings
    await session.flush()
    logger.info("github connection saved project=%s mode=%s by=%s", project.id, change.mode, by)
    return await connection_out(session, project, base_url=base_url)


_TYPED_FIELDS = ("app_id", "private_key", "webhook_secret", "token", "bot_login", "ca_bundle")


def _is_github_com(url: str) -> bool:
    """A bare origin, as a stored server URL must be: `github_origin` drops a path."""
    if github_origin(url) != GITHUB_ORIGIN:
        return False
    parts = urlsplit(url.strip())
    return parts.path in ("", "/") and not parts.query and not parts.fragment


def _choice(change: GitHubConnectionIn) -> list[str]:
    """The repositories the person chose, as `github_repos` lists a project's: code, then intake
    when that is another."""
    code = (change.repository or "").strip().lower()
    intake = (change.intake_repository or "").strip().lower()
    if not code:
        raise Invalid("Choose the repository.")
    return [code, intake] if intake and intake != code else [code]


def _require_chosen(choice: list[str], repos: list[str]) -> None:
    if [repo.lower() for repo in repos] != choice:
        raise Conflict(
            "The project's repositories are not the ones chosen. Check them and choose again."
        )


def _refuse_typed_fields(change: GitHubConnectionIn, stored_base_url: str) -> None:
    """Mode `factorial` is github.com's and takes nothing typed. A blank field is one not typed.
    Leaving a stored Enterprise server behind must be said, with a blank `base_url`: the project's
    repository name means another repository on github.com."""
    for name in _TYPED_FIELDS:
        value = getattr(change, name)
        text = value.get_secret_value() if isinstance(value, SecretStr) else value
        if text is not None and text.strip():
            raise Invalid(f"The Factorial GitHub App takes no {name}.")
    named = stored_base_url if change.base_url is None else change.base_url
    if named.strip() and not _is_github_com(named):
        raise Invalid("The Factorial GitHub App is on github.com only. Remove the server URL.")


def _chosen(
    repos: list[str], proven: tuple[ProvenRepository, ...]
) -> tuple[dict[str, int], dict[str, int]]:
    """Each of `repos` as the proof holds it: lower-cased name to ID, and owner to installation.
    Both come from the proof alone. A name the proof holds twice, or an owner on two
    installations, changed while GitHub was listing it."""
    repositories: dict[str, int] = {}
    installations: dict[str, int] = {}
    for repo in repos:
        name = repo.lower()
        found = [entry for entry in proven if entry.full_name.lower() == name]
        if not found:
            raise Invalid(
                f"{repo} is not a repository this GitHub sign-in proved. Connect to GitHub "
                "again as an admin of it, and install the Factorial GitHub App on it."
            )
        owner = name.partition("/")[0]
        if len(found) > 1 or (
            installations.setdefault(owner, found[0].installation_id) != found[0].installation_id
        ):
            raise Invalid(f"GitHub lists {repo} twice. Connect to GitHub again.")
        repositories[name] = found[0].id
    return repositories, installations


async def _save_shared(
    session: AsyncSession,
    project: Project,
    change: GitHubConnectionIn,
    *,
    client_for: Callable[[GitHubConnection], GitHubClient],
    by: str,
    base_url: str,
    app: GitHubAppSettings | None,
    person: Person | None,
) -> GitHubConnectionOut:
    """One key reaches every customer's installation, so what this stores is the only thing that
    keeps them apart: the IDs of the repositories `person` proved, for this project's
    organization. The request names the ones they chose, which can only narrow: they must be the
    project's own, which another member may have moved onto something else the person administers.
    """
    if app is None or not app.configured:
        raise Invalid("The Factorial GitHub App is not set up on this deployment.")
    if person is None:
        raise Forbidden("Sign in to the dashboard to connect through the Factorial GitHub App.")
    bag = copy.deepcopy(github_bag(project))
    _refuse_typed_fields(change, str(bag.get("base_url") or ""))
    choice = _choice(change)
    organization_id = project.organization_id
    repos = await github_repos(session, project)
    _require_chosen(choice, repos)
    proof = await unexpired_proof(session, person, organization_id)
    if proof is None:
        raise Invalid("Connect to GitHub first: no current sign-in proves a repository.")
    repositories, installations = _chosen(repos, proof.repositories)

    client = client_for(
        GitHubConnection(
            mode="factorial",
            app_id=app.app_id,
            private_key=app.private_key,
            token=None,
            webhook_secret=None,
            bot_login=app.bot_login,
            installations=installations,
            host=github_host(None),
            repositories=repositories,
            code_repository=choice[0],
        )
    )
    try:
        await client.confirm_repositories()
    except AppCredentialError as exc:
        raise Invalid(as_sentence(str(exc))) from exc
    except TokenScopeNotGranted as exc:
        raise UpstreamFailed("GitHub granted another token than the one asked for.") from exc
    except RequestFailed as exc:
        raise UpstreamFailed(f"GitHub answered {exc.response.status_code}. Try again.") from exc
    except RequestError as exc:
        raise UpstreamFailed("GitHub could not be reached. Try again.") from exc

    # Asking took time: the project, the proof, the session and the role are each read again under
    # the lock, and the proof must still hold exactly what GitHub was asked about.
    project = await _locked(session, project.id)
    _require_chosen(choice, await github_repos(session, project))
    if project.organization_id != organization_id or github_bag(project) != bag:
        raise Conflict("The project changed while saving. Save again.")
    if not await may_manage(session, person, organization_id):
        raise Forbidden("Your access changed while saving.")
    proof = await unexpired_proof(session, person, organization_id)
    if proof is None or _chosen(repos, proof.repositories) != (repositories, installations):
        raise Conflict("The GitHub sign-in changed while saving. Connect to GitHub again.")
    for name in sorted(CONNECTION_SECRETS):
        await store.delete(session, project.id, name)
    settings = dict(project.settings) if isinstance(project.settings, dict) else {}
    settings["github"] = {
        "mode": "factorial",
        "bot_login": app.bot_login,
        "installations": installations,
        "repositories": repositories,
        "code_repository": choice[0],
        "intake_repository": choice[1] if len(choice) > 1 else None,
        "confirmed_by": proof.login,
    }
    project.settings = settings
    await session.flush()
    logger.info(
        "github connection saved project=%s mode=factorial by=%s github=%s",
        project.id,
        by,
        proof.login,
    )
    return await connection_out(session, project, base_url=base_url)
