/** The code editor's field says what it is, and which file, to a script that reads a line of it. */

import { renderToString } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CodeEditor } from "./CodeEditor";

describe("CodeEditor", () => {
  it("marks its field as a code editor, with the file when it is one", () => {
    const html = renderToString(
      <CodeEditor label="process.yaml" value="kind: Process" file=".factorial/process.yaml" />,
    );
    expect(html).toMatch(/<textarea[^>]* data-code-editor="true"/);
    expect(html).toContain('data-code-file=".factorial/process.yaml"');
  });

  it("names no file when it holds none", () => {
    const html = renderToString(<CodeEditor label="Draft" value="" />);
    expect(html).toMatch(/<textarea[^>]* data-code-editor="true"/);
    expect(html).not.toContain("data-code-file");
  });
});

describe("CodeEditor's marked lines", () => {
  const text = "a: 1\nb: 2\nc: 3\nd: 4\n";

  it("tints the marked lines' numbers and draws their rows behind the text", () => {
    const html = renderToString(
      <CodeEditor label="f" value={text} marked={{ from: 2, to: 3, tone: "warning" }} />,
    );
    expect(html).toContain('data-marked-lines="2-3"');
    // The numbers 2 and 3 carry the tint; 1 and 4 stay as they are.
    expect(html.match(/<div class="[^"]*bg-diff-attention[^"]*">(\d+)<\/div>/g)).toHaveLength(2);
    expect(html).toMatch(/<div>1<\/div>/);
    expect(html).toMatch(/<div>4<\/div>/);
  });

  it("draws nothing behind the text with no lines marked", () => {
    const html = renderToString(<CodeEditor label="f" value={text} />);
    expect(html).not.toContain("data-marked-lines");
    expect(html).not.toContain("bg-diff-");
  });

  it("marks an error in the diff's removed-line tint", () => {
    const html = renderToString(
      <CodeEditor label="f" value={text} marked={{ from: 1, to: 1, tone: "error" }} />,
    );
    expect(html).toContain("bg-diff-removed");
  });
});
