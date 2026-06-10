import { describe, expect, it } from "vitest";
import { parseMcpServerConfig } from "./mcp-config-json-parser";

describe("parseMcpServerConfig", () => {
  it("parses Claude Desktop mcpServers format", () => {
    const input = JSON.stringify({
      mcpServers: {
        myServer: {
          command: "npx",
          args: ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
          env: { API_KEY: "abc123" },
        },
      },
    });
    const result = parseMcpServerConfig(input);
    expect(result).toEqual({
      command: "npx",
      arguments: ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
      environment: [{ key: "API_KEY", value: "abc123", isPlaceholder: false }],
      serverType: "local",
      transportType: undefined,
    });
  });

  it("parses VS Code servers format", () => {
    const input = JSON.stringify({
      servers: {
        myServer: {
          command: "node",
          args: ["server.js"],
        },
      },
    });
    const result = parseMcpServerConfig(input);
    expect(result).toEqual({
      command: "node",
      arguments: ["server.js"],
      environment: undefined,
      serverType: "local",
      transportType: undefined,
    });
  });

  it("parses bare {command, args, env} object", () => {
    const input = JSON.stringify({
      command: "uvx",
      args: ["mcp-server-git", "--repository", "/repo"],
      env: { TOKEN: "secret" },
    });
    const result = parseMcpServerConfig(input);
    expect(result).toEqual({
      command: "uvx",
      arguments: ["mcp-server-git", "--repository", "/repo"],
      environment: [{ key: "TOKEN", value: "secret", isPlaceholder: false }],
      serverType: "local",
      transportType: undefined,
    });
  });

  it("parses remote {url, type: 'http'} object", () => {
    const input = JSON.stringify({
      url: "https://api.example.com/mcp",
      type: "http",
    });
    const result = parseMcpServerConfig(input);
    expect(result).toEqual({
      serverUrl: "https://api.example.com/mcp",
      serverType: "remote",
      transportType: undefined,
    });
  });

  it("parses remote {url, type: 'sse'} object", () => {
    const input = JSON.stringify({
      url: "https://api.example.com/mcp/sse",
      type: "sse",
    });
    const result = parseMcpServerConfig(input);
    expect(result?.serverType).toBe("remote");
    expect(result?.serverUrl).toBe("https://api.example.com/mcp/sse");
  });

  it("parses plain args array", () => {
    const input = JSON.stringify(["npx", "-y", "some-pkg"]);
    const result = parseMcpServerConfig(input);
    expect(result).toEqual({ arguments: ["npx", "-y", "some-pkg"] });
  });

  it("returns null for malformed JSON", () => {
    expect(parseMcpServerConfig("{not json}")).toBeNull();
    expect(parseMcpServerConfig("")).toBeNull();
  });

  it("returns null for unknown format", () => {
    expect(parseMcpServerConfig(JSON.stringify({ foo: "bar" }))).toBeNull();
    expect(parseMcpServerConfig(JSON.stringify({ name: "test" }))).toBeNull();
  });

  it("detects placeholder env values", () => {
    const input = JSON.stringify({
      command: "npx",
      args: ["-y", "pkg"],
      env: {
        REAL: "actual-value",
        FAKE1: "<YOUR_TOKEN>",
        FAKE2: "${API_KEY}",
        FAKE3: "YOUR_SECRET_HERE",
      },
    });
    const result = parseMcpServerConfig(input);
    expect(result?.environment).toEqual([
      { key: "REAL", value: "actual-value", isPlaceholder: false },
      { key: "FAKE1", value: "<YOUR_TOKEN>", isPlaceholder: true },
      { key: "FAKE2", value: "${API_KEY}", isPlaceholder: true },
      { key: "FAKE3", value: "YOUR_SECRET_HERE", isPlaceholder: true },
    ]);
  });

  it("rejects non-http(s) URLs", () => {
    expect(
      parseMcpServerConfig(JSON.stringify({ url: "javascript:alert(1)", type: "http" })),
    ).toBeNull();
  });

  it("drops prototype-polluting env keys", () => {
    const input = JSON.stringify({
      command: "node",
      args: [],
      env: { __proto__: "evil", constructor: "evil", VALID: "ok" },
    });
    const result = parseMcpServerConfig(input);
    const keys = result?.environment?.map((e) => e.key) ?? [];
    expect(keys).not.toContain("__proto__");
    expect(keys).not.toContain("constructor");
    expect(keys).toContain("VALID");
  });

  it("drops non-scalar env values", () => {
    const input = JSON.stringify({
      command: "node",
      args: [],
      env: { NESTED: { a: 1 }, ARR: [1, 2], GOOD: "yes" },
    });
    const result = parseMcpServerConfig(input);
    const keys = result?.environment?.map((e) => e.key) ?? [];
    expect(keys).toEqual(["GOOD"]);
  });

  it("caps arguments at 100", () => {
    const args = Array.from({ length: 120 }, (_, i) => `arg${i}`);
    const input = JSON.stringify({ command: "node", args });
    const result = parseMcpServerConfig(input);
    expect(result?.arguments?.length).toBe(100);
  });
});
