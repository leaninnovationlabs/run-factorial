import { describe, expect, test } from "vitest";
import cases from "./configFileCases.json";
import { configFileLink, configRelativePath } from "./configFileLink";

describe("configFileLink", () => {
  test("a config file's path links to the editor on it", () => {
    expect(configFileLink(".factorial/agents/x/agent.yaml", 7)).toBe(
      "/projects/7/configuration/process?file=agents%2Fx%2Fagent.yaml",
    );
  });

  test("a line number rides along", () => {
    expect(configFileLink(".factorial/processes/process-simple.yaml:12", 7)).toBe(
      "/projects/7/configuration/process?file=processes%2Fprocess-simple.yaml&line=12",
    );
  });

  test("a path that climbs out, or lies outside the folder, is never a link", () => {
    expect(configFileLink(".factorial/../secrets.yaml", 7)).toBeNull();
    expect(configFileLink(".factorial/agents/../../x", 7)).toBeNull();
    expect(configFileLink(".factorial/a..b", 7)).toBeNull();
    expect(configFileLink("src/main.py", 7)).toBeNull();
    expect(configFileLink(".factorial", 7)).toBeNull();
    expect(configFileLink(".factorial/x y", 7)).toBeNull();
  });

  test("with no project in context a path stays text", () => {
    expect(configFileLink(".factorial/agents/x/agent.yaml", null)).toBeNull();
  });

  test("the address's file is checked again on arrival", () => {
    expect(configRelativePath("agents/x/agent.yaml")).toBe("agents/x/agent.yaml");
    expect(configRelativePath("../x")).toBeNull();
    expect(configRelativePath("agents/x:3")).toBeNull();
    expect(configRelativePath(null)).toBeNull();
  });
});

describe("the server's path shape", () => {
  test.each(cases.valid)("%s opens", (file) => expect(configRelativePath(file)).toBe(file));
  test.each(cases.invalid)("%s does not", (file) => expect(configRelativePath(file)).toBeNull());
});
