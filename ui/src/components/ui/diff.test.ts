import { describe, expect, it } from "vitest";
import { parseUnifiedDiff, unifiedDiff } from "./diff";

const SCREENSHOT = [
  "--- a/.factorial/processes/process-simple.yaml",
  "+++ b/.factorial/processes/process-simple.yaml",
  "@@ -21,7 +21,7 @@",
  " a",
  " b",
  " c",
  "-lanes: 1",
  "+lanes: 2",
  " d",
  " e",
  " f",
  "@@ -40,3 +40,4 @@",
  " x",
  "-y",
  "+y2",
  "+z",
  " w",
  "",
].join("\n");

const kinds = (text: string, lenient = false) =>
  parseUnifiedDiff(text, { lenient })?.map((l) => l.kind);

describe("parseUnifiedDiff", () => {
  it("parses_header_hunk_and_body", () => {
    const lines = parseUnifiedDiff(SCREENSHOT);
    expect(lines?.map((l) => l.kind)).toEqual([
      "file",
      "file",
      "hunk",
      "ctx",
      "ctx",
      "ctx",
      "del",
      "add",
      "ctx",
      "ctx",
      "ctx",
      "hunk",
      "ctx",
      "del",
      "add",
      "add",
      "ctx",
    ]);
    expect(lines?.[6]?.text).toBe("-lanes: 1");
  });

  it("removed_line_that_looks_like_a_header_is_del", () => {
    expect(kinds("--- a/x\n+++ b/x\n@@ -1,2 +1,1 @@\n--- keep\n ctx\n")?.[3]).toBe("del");
  });

  it("added_line_that_looks_like_a_header_is_add", () => {
    expect(kinds("--- a/x\n+++ b/x\n@@ -1,1 +1,2 @@\n+++ y\n ctx\n")?.[3]).toBe("add");
  });

  it("counts_default_to_one", () => {
    expect(kinds("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n")?.slice(3)).toEqual(["del", "add"]);
  });

  it("concatenated_files_and_dev_null", () => {
    const text =
      "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n--- /dev/null\n+++ b/y\n@@ -0,0 +1,2 @@\n+p\n+q\n";
    expect(kinds(text)).toEqual([
      "file",
      "file",
      "hunk",
      "del",
      "add",
      "file",
      "file",
      "hunk",
      "add",
      "add",
    ]);
  });

  it("not_a_diff_returns_null", () => {
    expect(parseUnifiedDiff("lanes: 2\n")).toBeNull();
    expect(parseUnifiedDiff("")).toBeNull();
  });

  it("lenient_classifies_by_prefix", () => {
    expect(kinds("-a\n+b\n c\n", true)).toEqual(["del", "add", "ctx"]);
    expect(parseUnifiedDiff("-a\n+b\n c\n")).toBeNull();
  });

  it("lenient_reads_a_second_files_headers_as_headers", () => {
    const two = "--- a/x\n+++ b/x\n@@\n-a\n+b\n--- a/y\n+++ b/y\n@@\n-c\n+d\n";
    expect(kinds(two, true)).toEqual([
      ...["file", "file", "hunk", "del", "add"],
      ...["file", "file", "hunk", "del", "add"],
    ]);
    const git = "@@\n-a\ndiff --git a/y b/y\n--- a/y\n+++ b/y\n@@\n+d\n";
    expect(kinds(git, true)).toEqual(["hunk", "del", "file", "file", "file", "hunk", "add"]);
    expect(kinds("@@\n--- x\n+y\n", true)).toEqual(["hunk", "del", "add"]);
  });

  it("round_trips", () => {
    const lines = parseUnifiedDiff(SCREENSHOT);
    expect(lines?.map((l) => l.text).join("\n")).toBe(SCREENSHOT.slice(0, -1));
  });
});

describe("unifiedDiff", () => {
  const kinds = (text: string) =>
    parseUnifiedDiff(text)?.filter((l) => l.kind === "add" || l.kind === "del");

  it("shows a change to the trailing newline alone", () => {
    const text = unifiedDiff("a\nb\n", "a\nb", "x.yaml");
    expect(text).toContain("\\ No newline at end of file");
    const lines = parseUnifiedDiff(text);
    expect(lines?.filter((l) => l.kind === "del").map((l) => l.text)).toEqual(["-b"]);
    expect(lines?.filter((l) => l.kind === "add").map((l) => l.text)).toEqual(["+b"]);
  });

  it("is empty for equal texts", () => {
    expect(unifiedDiff("a\nb\n", "a\nb\n", "x.yaml")).toBe("");
  });

  it("parses strictly and carries every added and removed line", () => {
    const old = ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l"].join("\n") + "\n";
    const next =
      ["a", "B", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l", "m"].join("\n") + "\n";
    const text = unifiedDiff(old, next, "p.yaml");
    expect(text.startsWith("--- a/p.yaml\n+++ b/p.yaml\n")).toBe(true);
    expect(kinds(text)).toEqual([
      { kind: "del", text: "-b" },
      { kind: "add", text: "+B" },
      { kind: "add", text: "+m" },
    ]);
    // Far apart changes make two hunks.
    expect(text.match(/^@@/gm)).toHaveLength(2);
  });

  it("diffs a new file against nothing", () => {
    const text = unifiedDiff("", "x\n-- y\n", "n.md");
    expect(text).toContain("@@ -0,0 +1,2 @@");
    expect(kinds(text)).toEqual([
      { kind: "add", text: "+x" },
      { kind: "add", text: "+-- y" },
    ]);
  });

  it("keeps a removed line that looks like a header inside its hunk", () => {
    const text = unifiedDiff("-- a\nb\n", "b\n", "f");
    expect(kinds(text)).toEqual([{ kind: "del", text: "--- a" }]);
  });
});
