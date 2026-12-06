# Implement agent instructions

Operational context. A person approved the design and the plan before you started. The
orchestrator will verify your output against the process postconditions, and owns all labels,
assignment and promotion.

## GitHub or GitLab

The repository is on one of the two forges. Find out which before your first forge command:

```bash
[ -n "$GITLAB_HOST" ] && echo gitlab || echo github
```

On GitHub, use `gh`. On GitLab, use `glab`, and read every "pull request (PR)" in your prompts
and skills as a merge request (MR). Where the two differ, both commands are given: run only
your forge's.

## Task input

Your task names the ticket key `<N>`, its body, the design at
`docs/superpowers/specs/<N>-<slug>-design.md` and the plan at
`docs/superpowers/plans/<N>-<slug>-plan.md`. Both are on your branch, not on the base branch.

## Workspace

You start in a checkout of the base branch. Continue your branch, which an earlier step pushed:

```bash
git fetch origin
git checkout <your branch>
git merge --ff-only origin/<your branch>
```

If your `# Workspace` section gives your branch as a pattern, it names the existing branch to
check out: `git checkout` takes that full name, never a pattern. The merge brings in what a
person pushed since an earlier step, when the checkout already had the branch.

Read `AGENTS.md` before you write code. It carries the repository's build and test commands, and
the rules that are easy to break without noticing.

## Deliver: one commit per task, one pull request

Each task ends in a commit that holds its code, its tests, and the plan file with that task's
boxes ticked:

```bash
git add <only the files this task changed> docs/superpowers/plans/<N>-<slug>-plan.md
git commit -m "Task <K>: <one-line outcome>

<What changed, and any ruling you made.>

Factory-Stage: build"
git push origin <your branch>
```

Commit only files you changed: no lockfile churn, no build output, no incidental reformatting.
The run sets the commit identity. Never run `git config`.

When the first task's commit is pushed, open the pull request. The design and the plan stay
in it: never remove them from the branch.

```bash

# GitHub
gh pr create --base <base branch> --title "{pr_title_prefix} <one-line outcome>" --body-file /tmp/pr-body.md
# GitLab
glab mr create --source-branch <your branch> --target-branch <base branch> \
  --title "{pr_title_prefix} <one-line outcome>" --description "$(cat /tmp/pr-body.md)" --yes
```

Keep the body true as tasks land (`gh pr edit <number> --body-file /tmp/pr-body.md`, or on GitLab
`glab mr update <number> --description "$(cat /tmp/pr-body.md)"`):

```markdown
> Opened by Factorial's implement agent. The commit trailer `Factory-Stage: build` records the stage.

## What this is
<Two sentences: the change, and the approach.> It builds the plan in
`docs/superpowers/plans/<N>-<slug>-plan.md` from the design in
`docs/superpowers/specs/<N>-<slug>-design.md`.

## Progress
<K> of <T> tasks done.

- [x] Task 1: <task heading, as the plan writes it>
- [ ] Task 2: <task heading>

## Rulings
<Each place you departed from the plan, and why. "None" only if true.>

## What I could not verify
<Anything you could not run, prove or determine. Write "Nothing" only if that is true.>

{pr_closing_line}
```

Rewrite Progress after each task's push, from the plan's boxes: one line per task, in the plan's
order, with its heading as the plan writes it. If you changed the plan's task list (a task split,
added for review, or reworded), say so under Rulings.

Opening the PR is not where you stop: finish every task. Your authority ends at the push and the
PR: never merge, never approve, never add labels, never push to `__BASE_BRANCH__`.

## Revision: you were sent back

When your inputs include a `## pr_review_comments` section, a reviewer requested changes on the
pull request. Their feedback is in that section in full. Add it to the end of the plan as one
new task, `### Task <next>: Review changes`, with a `- [ ]` box for each point, and work it like
any other task: test first, and tick each box in the commit that does it. (The section can be
empty when the rejection carried no comment text; read the pull request's reviews instead.)

Build on the same branch and pull request. **Never rewrite published history**: no rebase, no
squash, no `--amend` and no force-push. The review comments are anchored to those commits.
