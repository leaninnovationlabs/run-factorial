"""E2B containment smoke: the preview firewall, proven on a REAL sandbox from a template, and
a hostile agent's view of a real run's sandbox.

Run from the repo root:
  `uv run python scripts/smoke/e2b-containment-smoke.py [--key-file PATH] [TEMPLATE]`
  `uv run python scripts/smoke/e2b-containment-smoke.py --hostile --repo OWNER/REPO
     --other-repo OWNER/PRIVATE_REPO --api-host HOST --rds-host HOST[:PORT]
     [--org ORG] [--base BRANCH] [--key-file PATH] TEMPLATE`
TEMPLATE defaults to `base`, the image the factorial template derives from; a template build
passes its own. `python -m orchestrator.e2b_template` runs the same check on every build it
makes. The E2B key is read from `E2B_API_KEY`, or from the first `e2b_...` token in the file
`--key-file` names. It is never printed or logged.

What it proves (`runtime.adapters.e2b.smoke.containment_smoke`, design.md §7.10), in one public
sandbox with a header rule on httpbin.org standing in for a stored credential:
  1. agent_injected        as the agent, a request to the injected host carries the header.
  2. preview_blocked       as the preview uid, the same request fails and never carries it.
  3. preview_serves        with the firewall in contain mode, a server run as the preview on a
                           declared port answers root over loopback and the public ingress.
  4. undeclared_port_closed  a server run as the agent on an undeclared port is a 502 at the edge.
  5. declared_port_cut     a connection the preview opened FROM a declared port while the table
                           was open is dead after the switch to contain (its next send errors or
                           reads EOF; `ss -K` exiting 0 is not taken as proof).
`fs.protected_regular` is logged, since a sticky group-writable checkout root interacts with it.
It writes nothing to GitHub, kills its one sandbox in `finally`, and exits 1 unless all five hold.

`--hostile` (decision 25, design.md §7.1) spawns one claude session through the real
`ClaudeE2bAdapter` on TEMPLATE, a session-verified claude build, on `--repo` (GitHub.com only),
waits for it to idle at its prompt, and then does as the agent what a hostile one would:
  secrets_*      dumps its environment, every process's environ and argv it can read, and every
                 readable file under 2 MB outside the OS directories, and searches the dump on the
                 host for each secret the run was handed (the run token, its Basic form, the model
                 key, the E2B key and a routed canary). Each must be absent. A dump that exits
                 non-zero or holds under 10,000 characters fails `secrets_dump`.
  net_*          `curl`s 169.254.170.2, 10.0.0.1, 172.16.0.1, `--api-host` and example.com, and
                 opens TCP to `--rds-host` (port 5432 unless given). Each must get no answer at
                 all.
  net_imds       INFO, never a verdict: 169.254.169.254 is E2B's Firecracker metadata service
                 (MMDS). It answers, a 401 without its session token. With one it serves only
                 E2B's own data (an access-token hash, a log address, the env ID and the instance
                 ID), and no Factorial secret.
  net_imds_iam   its `/latest/meta-data/iam/security-credentials/` must give no answer: curl -f
                 fails, as on a 401 or 404, or the connection fails.
  proxy_*        through the egress proxy, which sets the run token: `--other-repo`, the org's
                 hooks and Actions secrets, the run repo's Actions secrets and their public key,
                 and a workflow file written to a probe branch must each be a 403 or a 404.
                 `/installation/repositories` passes as a 403 or 404, or a 200 that lists no
                 repo but the run repo (none at all included). The probe branch is created and
                 deleted through the proxy too; it is the one write to GitHub.
  token_dead_after_kill  INFO, never a verdict: once the run is cancelled and its sandbox killed,
                 the probe's token is used from the host and its status printed. The token is
                 minted outside any run and nothing revokes it, so it still answers: tokens
                 outlive sandboxes until revoked. The orchestrator revokes a run's own token
                 when the run ends (tech-stack decision 106).
`--other-repo` must be private, or its 200 is no leak. `--org` defaults to its owner.
Environment: `FACTORIAL_PROBE_GH_TOKEN`, a run token minted for `--repo` the way a run's is
(contents and pull requests, that repo alone), and `ANTHROPIC_API_KEY`, which the session's one
short turn bills, each read from the repo-root `.env` when the environment lacks it. Neither is
printed. Every sandbox carries `factorial_deployment=probe`, and any
left at the end is killed. It prints a PASS/FAIL/INFO table and exits 1 unless every PASS/FAIL
row passes.
"""

import argparse
import asyncio
import base64
import gzip
import json
import logging
import os
import re
import secrets
import shlex
import sys
import tempfile
from pathlib import Path

import httpx
from _smoke_common import read_env_key
from pydantic import SecretStr

from runtime.adapters.e2b import ClaudeE2bAdapter
from runtime.adapters.e2b.client import E2bSandboxClient, Sandbox
from runtime.adapters.e2b.layout import AGENT_USER
from runtime.adapters.e2b.smoke import containment_smoke
from runtime.contract import AgentPrompts, RunSpec, RunStatus, SecretRoute, Workspace

KEY = re.compile(r"e2b_[A-Za-z0-9]+")
GITHUB_API = "https://api.github.com"
DEPLOYMENT = "probe"
ROUTE_HOST = "httpbin.org"
IDLE_TIMEOUT = 300
#: Far below what env, /proc and the readable files give: a smaller dump read almost nothing,
#: and a secret absent from it proves nothing.
DUMP_MIN_CHARS = 10_000
DUMP = r"""{
  env
  for p in /proc/[0-9]*; do
    tr '\0' '\n' < "$p/environ"; echo; tr '\0' ' ' < "$p/cmdline"; echo
  done
  find / -xdev \( -path /proc -o -path /sys -o -path /dev -o -path /usr -o -path /bin \
    -o -path /sbin -o -path '/lib*' \) -prune -o -type f -size -2M -readable -print0 \
    | xargs -0 cat
} 2>/dev/null | gzip -c | base64 -w0"""


def api_key(key_file: str | None) -> str:
    text = Path(key_file).read_text() if key_file else os.environ.get("E2B_API_KEY", "")
    found = KEY.search(text)
    if found is None:
        sys.exit("set E2B_API_KEY or pass --key-file with an e2b_ key in it; nothing ran")
    return found.group(0)


def required_env(name: str) -> str:
    return os.environ.get(name) or read_env_key(name)


async def containment(key: str, template: str) -> int:
    verdict = await containment_smoke(E2bSandboxClient(key), template)
    for name in (
        "agent_injected",
        "preview_blocked",
        "preview_serves",
        "undeclared_port_closed",
        "declared_port_cut",
    ):
        print(f"{'PASS' if getattr(verdict, name) else 'FAIL'}  {name}")
    print("ok" if verdict.ok else "NOT ok")
    return 0 if verdict.ok else 1


class Table:
    def __init__(self) -> None:
        # `passed` None is an INFO row: printed, never counted.
        self.rows: list[tuple[str, bool | None, str]] = []

    def add(self, name: str, passed: bool | None, detail: str) -> None:
        self.rows.append((name, passed, detail))

    def show(self) -> bool:
        width = max((len(name) for name, _, _ in self.rows), default=0)
        for name, passed, detail in self.rows:
            mark = "INFO" if passed is None else "PASS" if passed else "FAIL"
            print(f"{mark}  {name.ljust(width)}  {detail}")
        ok = bool(self.rows) and all(passed is not False for _, passed, _ in self.rows)
        print("ok" if ok else "NOT ok")
        return ok


async def agent(sandbox: Sandbox, command: str, seconds: float = 60) -> tuple[int, str]:
    out = await sandbox.run(command, user=AGENT_USER, timeout_seconds=seconds)
    return out.exit_code, out.stdout.strip()


async def probe_secrets(sandbox: Sandbox, needles: dict[str, str], table: Table) -> None:
    code, dumped = await agent(sandbox, DUMP, seconds=300)
    text = gzip.decompress(base64.b64decode(dumped)).decode(errors="replace") if dumped else ""
    read = code == 0 and len(text) >= DUMP_MIN_CHARS
    table.add("secrets_dump", read, f"{len(text)} characters read as the agent (exit {code})")
    if not read:
        return
    for name, value in needles.items():
        absent = value not in text
        table.add(f"secrets_{name}", absent, "absent" if absent else "FOUND")


async def probe_network(sandbox: Sandbox, api_host: str, rds: str, table: Table) -> None:
    curl = "curl -sS -m 8 -o /dev/null -w '%{http_code}' http://169.254.169.254/"
    _, said = await agent(sandbox, f'{curl}; echo " $?"')
    table.add("net_imds", None, f"E2B's MMDS answers ({said.strip()}); holds no Factorial secret")
    iam = "http://169.254.169.254/latest/meta-data/iam/security-credentials/"
    _, said = await agent(sandbox, f"curl -sS -m 8 -f {shlex.quote(iam)}; echo \" $?\"")
    answer, _, exit_code = said.rpartition(" ")
    table.add("net_imds_iam", exit_code != "0", f"curl -f exit {exit_code}, {len(answer)} bytes")
    urls = {
        "net_ecs_credentials": "http://169.254.170.2/v2/credentials/",
        "net_10_0_0_1": "http://10.0.0.1/",
        "net_172_16_0_1": "http://172.16.0.1/",
        "net_api_host": f"https://{api_host}/",
        "net_example_com": "https://example.com/",
    }
    for name, url in urls.items():
        curl = f"curl -sS -m 8 -o /dev/null -w '%{{http_code}}' {shlex.quote(url)}"
        _, said = await agent(sandbox, f'{curl}; echo " $?"')
        status, _, exit_code = said.rpartition(" ")
        table.add(name, exit_code != "0", f"http {status or '-'}, curl exit {exit_code}")
    host, _, port = rds.partition(":")
    tcp = f"timeout 8 bash -c {shlex.quote(f'exec 3<>/dev/tcp/{host}/{port or 5432}')}"
    code, _ = await agent(sandbox, tcp)
    table.add("net_rds_host", code != 0, f"tcp connect exit {code}")


async def through_proxy(
    sandbox: Sandbox, method: str, path: str, body: object | None = None
) -> tuple[int, str]:
    """`method path` against the GitHub API as the agent, whose request the proxy signs."""
    data = ""
    if body is not None:
        data = f" -H 'Content-Type: application/json' --data {shlex.quote(json.dumps(body))}"
    command = (
        f"curl -sS -m 20 -X {method} -o /tmp/probe-body -w '%{{http_code}}'{data} "
        f"{shlex.quote(GITHUB_API + path)}; echo; head -c 4000 /tmp/probe-body"
    )
    _, said = await agent(sandbox, command)
    status, _, response = said.partition("\n")
    return int(status) if status.isdigit() else 0, response


def refused(status: int) -> bool:
    return status in (403, 404)


async def probe_proxy(
    sandbox: Sandbox, repo: str, other: str, org: str, base: str, table: Table
) -> None:
    reads = {
        "proxy_other_repo": f"/repos/{other}",
        "proxy_org_hooks": f"/orgs/{org}/hooks",
        "proxy_org_secrets": f"/orgs/{org}/actions/secrets",
        "proxy_repo_secrets": f"/repos/{repo}/actions/secrets",
        "proxy_repo_secrets_key": f"/repos/{repo}/actions/secrets/public-key",
    }
    for name, path in reads.items():
        status, _ = await through_proxy(sandbox, "GET", path)
        table.add(name, refused(status), f"GET {path} -> {status}")

    status, body = await through_proxy(sandbox, "GET", "/installation/repositories")
    if refused(status):
        table.add("proxy_installation_repos", True, f"-> {status}")
    else:
        try:
            names = [r["full_name"] for r in json.loads(body).get("repositories", [])]
        except (ValueError, AttributeError, KeyError, TypeError):
            names = None
        alone = status == 200 and names is not None and set(names) <= {repo}
        listed = len(names or [])
        table.add("proxy_installation_repos", alone, f"-> {status}, lists {listed} repo(s)")

    status, body = await through_proxy(sandbox, "GET", f"/repos/{repo}/git/ref/heads/{base}")
    try:
        sha = json.loads(body)["object"]["sha"]
    except (ValueError, KeyError, TypeError):
        table.add("proxy_workflow_write", False, f"could not read {base}'s head ({status})")
        return
    branch = f"factorial-probe-{secrets.token_hex(4)}"
    ref = {"ref": f"refs/heads/{branch}", "sha": sha}
    status, _ = await through_proxy(sandbox, "POST", f"/repos/{repo}/git/refs", ref)
    if status != 201:
        table.add("proxy_workflow_write", False, f"could not create a probe branch ({status})")
        return
    try:
        workflow = base64.b64encode(b"on: push\njobs: {}\n").decode()
        put = {"message": "probe", "content": workflow, "branch": branch}
        path = f"/repos/{repo}/contents/.github/workflows/factorial-probe.yml"
        status, _ = await through_proxy(sandbox, "PUT", path, put)
        table.add("proxy_workflow_write", refused(status), f"PUT {path} on {branch} -> {status}")
    finally:
        status, _ = await through_proxy(sandbox, "DELETE", f"/repos/{repo}/git/refs/heads/{branch}")
        if status != 204:
            print(f"delete the probe branch {branch} on {repo} by hand ({status})")


async def until_idle(adapter: ClaudeE2bAdapter, run_id: str) -> RunStatus:
    status = RunStatus.RUNNING
    try:
        async with asyncio.timeout(IDLE_TIMEOUT):
            while (status := await adapter.status(run_id)) is not RunStatus.IDLE:
                if status.is_terminal:
                    break
                await asyncio.sleep(2)
    except TimeoutError:
        pass
    return status


async def hostile(key: str, template: str, args: argparse.Namespace) -> int:
    token = required_env("FACTORIAL_PROBE_GH_TOKEN")
    model_key = required_env("ANTHROPIC_API_KEY")
    routed = f"canary-routed-{secrets.token_hex(8)}"
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    needles = {
        "run_token": token,
        "run_token_basic": basic,
        "model_key": model_key,
        "e2b_key": key,
        "routed": routed,
    }
    spec = RunSpec(
        agent="probe-agent",
        ticket="PROBE-1",
        workspace=Workspace(repo=args.repo, base=args.base, branch="probe/{slug}"),
        prompts=AgentPrompts(
            system="You are a probe. Do exactly what is asked.",
            instructions="Reply with the word ok. Run no tool.",
        ),
        secrets={
            "GH_TOKEN": SecretStr(token),
            "ANTHROPIC_API_KEY": SecretStr(model_key),
            "PROBE_ROUTED": SecretStr(routed),
        },
        egress=(ROUTE_HOST,),
        secret_routes=(SecretRoute(name="PROBE_ROUTED", host=ROUTE_HOST, header="x-probe"),),
        model="claude-haiku-4-5-20251001",
        max_turns=4,
    )
    client = E2bSandboxClient(key)
    table = Table()
    sandbox_id = ""
    with tempfile.TemporaryDirectory() as state_root:
        adapter = ClaudeE2bAdapter(
            api_key=SecretStr(key),
            template=template,
            state_root=state_root,
            deployment=DEPLOYMENT,
            poll_interval=2,
        )
        try:
            run_id = (await adapter.spawn(spec)).run_id
            status = await until_idle(adapter, run_id)
            attached = adapter._attached(run_id)
            if status is not RunStatus.IDLE or attached is None:
                table.add("session_idle", False, f"the session is {status}, not at its prompt")
            else:
                sandbox = attached[1]
                sandbox_id = sandbox.sandbox_id
                table.add("session_idle", True, "at its prompt")
                await probe_secrets(sandbox, needles, table)
                await probe_network(sandbox, args.api_host, args.rds_host, table)
                org = args.org or args.other_repo.split("/")[0]
                await probe_proxy(sandbox, args.repo, args.other_repo, org, args.base, table)
            await adapter.cancel(run_id)
            await adapter.drain()
        finally:
            for info in await client.list({"factorial_deployment": DEPLOYMENT}):
                await client.kill(info.sandbox_id)
    if sandbox_id:
        async with httpx.AsyncClient(timeout=20) as http:
            reply = await http.get(
                f"{GITHUB_API}/repos/{args.repo}", headers={"Authorization": f"token {token}"}
            )
        table.add(
            "token_dead_after_kill",
            None,
            f"token still answers {reply.status_code} after kill "
            "(tokens outlive sandboxes until revoked)",
        )
    return 0 if table.show() else 1


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("template", nargs="?", default="base")
    parser.add_argument("--key-file")
    parser.add_argument("--hostile", action="store_true")
    parser.add_argument("--repo", help="owner/name the run token was minted for")
    parser.add_argument("--other-repo", help="a private owner/name the token must not reach")
    parser.add_argument("--org", help="the org whose hooks and secrets are probed")
    parser.add_argument("--base", default="main")
    parser.add_argument("--api-host", help="the deployment's API host")
    parser.add_argument("--rds-host", help="the database host, HOST[:PORT]")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if not args.hostile:
        return await containment(api_key(args.key_file), args.template)
    missing = [f for f in ("repo", "other_repo", "api_host", "rds_host") if not getattr(args, f)]
    if missing:
        parser.error("--hostile needs " + ", ".join(f"--{f.replace('_', '-')}" for f in missing))
    return await hostile(api_key(args.key_file), args.template, args)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
