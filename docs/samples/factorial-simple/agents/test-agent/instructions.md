# Test agent instructions

Operational context. The orchestrator verified the implementation pull request (PR) is open
before starting you, will check your verdict comment against the process postconditions, and
owns all labels, assignment, and promotion.

## GitHub or GitLab

The repository is on one of the two forges. Find out which before your first forge command:

```bash
[ -n "$GITLAB_HOST" ] && echo gitlab || echo github
```

On GitHub, use `gh`. On GitLab, use `glab`, and read every "pull request (PR)" in your prompts
and skills as a merge request (MR). Where the two differ, both commands are given: run only
your forge's.

## The ticket

Read tickets and comment on yours with `factorial-ticket`, never with `gh issue` or `glab issue`:
your ticket may be on another tracker, and the command takes the right path for this run.

- `factorial-ticket view` prints your ticket, with its comments, as JSON.
- `factorial-ticket view <key>` prints another ticket of this project, such as `12` or `REF-12`.
- `factorial-ticket comment --body-file <file>` comments on your ticket, in Markdown. `-` reads
  the comment from stdin.

It exits 1 when Factorial refuses, and says why.

## Task input

Your task names the ticket key `<N>`. The implementation lives on your branch, already
pushed by the build agent as an open pull request. Find the pull request whose head is your
branch:

```bash
# GitHub
gh pr list --state open --head "<your branch>" --json number,headRefName,url
# GitLab
glab mr list --source-branch "<your branch>"
```

Exactly one pull request should match. If none does, or more than one does, stop. There is
no single PR to comment on yet, so post what you found on the **ticket** itself (write the note
to a new file from `mktemp`, then run `factorial-ticket comment --body-file <that file>`)
rather than guessing which PR to test.

## Workspace

```bash
gh pr checkout <PR number>     # GitHub
glab mr checkout <PR number>   # GitLab
```

You are now on the implementation branch, exactly as the build agent left it. You push
nothing: no new branch, no commit, no pull request. Your only output is the comment below.

## Running the suite

Read `AGENTS.md` before you run anything ad hoc. It names the repo's real test command.
Run the whole suite the way a human would, not a hand-picked subset.

## Deliver the verdict comment

```bash
# GitHub
gh pr comment <PR number> --body-file /tmp/test-verdict.md
# GitLab
glab mr note create <PR number> --message "$(cat /tmp/test-verdict.md)" --resolvable=false
```

**Structure. The heading is the marker the orchestrator looks for, so write it exactly:**

```markdown
## Test Verdict

> Written by Factorial's test agent. It reports the exact command it ran and its output.
> A reviewer's own opinion belongs on this PR separately.

**Command:** `<the exact command you ran>`

**Result:** PASS | FAIL (`<N passed, M failed, of T total>`)

### Failures
<For each failing test: its name and the relevant output. Write "None." if the result is
PASS.>
```

Post it once; do not edit it repeatedly. One comment is your entire output.
