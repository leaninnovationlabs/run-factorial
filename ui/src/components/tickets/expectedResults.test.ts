import { expect, it } from "vitest";
import type { StepRun } from "../../api/types/tickets";
import { run as runOf } from "../../pages/TicketPage.fixture";
import { expectedResults } from "./expectedResults";

const run = runOf(5, "plan", 1, "failed") as StepRun;

it("lists the pinned postconditions unmarked for a run recorded before checks", () => {
  expect(expectedResults({ ...run, checks: null }, ['branch_exists("spec/1-*")'])).toEqual([
    { call: 'branch_exists("spec/1-*")', mark: null },
  ]);
});

it("lists them unmarked for a server older than checks, which sends no key", () => {
  const { checks: _, ...older } = run;
  expect(expectedResults(older as StepRun, ["ci_green()"])).toEqual([
    { call: "ci_green()", mark: null },
  ]);
});

it("marks each recorded check", () => {
  const checks = [
    { call: 'branch_exists("spec/1-x")', holds: true },
    { call: "ci_green()", holds: false },
    { call: "pr_open()", holds: null },
  ];
  expect(expectedResults({ ...run, checks }, ["ignored()"])).toEqual([
    { call: 'branch_exists("spec/1-x")', mark: "holds" },
    { call: "ci_green()", mark: "fails" },
    { call: "pr_open()", mark: "unknown" },
  ]);
});
