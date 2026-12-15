# Planning agent instructions

Operational context. A person approved the design before you started. The orchestrator will
verify your output against the process postconditions, and owns all labels, assignment and
promotion.

## Task input

Your task names the ticket key `<N>`, its body, and the design at
`docs/superpowers/specs/<N>-<slug>-design.md`. The design is on your branch, not on the
base branch.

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

If the repository has an `AGENTS.md`, read it: it names the build and test commands the plan's
steps must use.

## Deliver: the plan, committed and pushed

The plan goes at exactly this path, with the branch's `<N>-<slug>`:

```
docs/superpowers/plans/<N>-<slug>-plan.md
```

```bash
git add docs/superpowers/plans/<N>-<slug>-plan.md
# The run sets the commit identity. Never run `git config`.
git commit -m "Plan: <one-line outcome>

<How many tasks, and the one you are least sure of.>

Factory-Stage: plan"
git push origin <your branch>
```

Commit only the plan. Open no pull request: the build step opens it.

## Ask for review

Then end your turn with a short message and stop at your prompt:

```text
The plan is pushed at <short commit sha>: docs/superpowers/plans/<N>-<slug>-plan.md, <K> tasks.
The one I am least sure of: <task and why>.
Read it under Outputs in this step's right panel and press Approve Output if it is right, or tell me what to change.
```

Approve Output counts for that commit only. If you push again, ask again.

Your authority ends at the push: never merge, never approve, never add labels, never push to
`__BASE_BRANCH__`.

## You were sent back

On a retry, or when a person asked for changes, the plan may already be on the branch. Update it
in place with new commits on top. **Never rewrite published history**: no rebase, no `--amend`
and no force-push.
