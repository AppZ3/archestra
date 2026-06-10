export interface ParsedMcpEnvVar {
  key: string;
  value: string;
  isPlaceholder: boolean;
}

export interface ParsedMcpServerConfig {
  command?: string;
  arguments?: string[];
  environment?: ParsedMcpEnvVar[];
  transportType?: "stdio" | "streamable-http";
  serverUrl?: string;
  serverType?: "local" | "remote";
}

const PLACEHOLDER_PATTERNS = [
  /^<[^>]+>$/,
  /^\$\{[^}]+\}$/,
  /^\$[A-Z_][A-Z0-9_]*$/,
  /^YOUR_/i,
  /xxx+/i,
  /^\.{3}$/,
  /^todo$/i,
  /^changeme$/i,
  /^placeholder$/i,
  /^$/,
];

const DANGEROUS_KEYS = new Set(["__proto__", "constructor", "prototype"]);

function isPlaceholder(value: string): boolean {
  return PLACEHOLDER_PATTERNS.some((p) => p.test(value.trim()));
}

function extractServerObject(
  parsed: unknown,
): Record<string, unknown> | null {
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return null;
  }
  const obj = parsed as Record<string, unknown>;

  if (obj.mcpServers && typeof obj.mcpServers === "object") {
    const servers = obj.mcpServers as Record<string, unknown>;
    const first = Object.values(servers)[0];
    if (typeof first === "object" && first !== null) {
      return first as Record<string, unknown>;
    }
    return null;
  }

  if (obj.servers && typeof obj.servers === "object") {
    const servers = obj.servers as Record<string, unknown>;
    const first = Object.values(servers)[0];
    if (typeof first === "object" && first !== null) {
      return first as Record<string, unknown>;
    }
    return null;
  }

  const knownKeys = ["command", "args", "url", "serverUrl", "type", "env"];
  if (knownKeys.some((k) => k in obj)) {
    return obj;
  }

  return null;
}

function parseEnvObject(
  env: unknown,
): ParsedMcpEnvVar[] {
  if (typeof env !== "object" || env === null || Array.isArray(env)) return [];
  const result: ParsedMcpEnvVar[] = [];
  for (const [k, v] of Object.entries(env as Record<string, unknown>)) {
    if (DANGEROUS_KEYS.has(k)) continue;
    if (typeof v !== "string" && typeof v !== "number" && typeof v !== "boolean") continue;
    const value = String(v);
    result.push({ key: k, value, isPlaceholder: isPlaceholder(value) });
  }
  return result;
}

export function parseMcpServerConfig(
  text: string,
): ParsedMcpServerConfig | null {
  try {
    const parsed = JSON.parse(text);

    if (Array.isArray(parsed)) {
      const args = parsed
        .filter((a) => typeof a === "string" || typeof a === "number")
        .map(String);
      if (args.length === 0) return null;
      return { arguments: args };
    }

    const server = extractServerObject(parsed);
    if (!server) return null;

    const url = typeof server.url === "string" ? server.url :
                typeof server.serverUrl === "string" ? server.serverUrl : undefined;
    const type = typeof server.type === "string" ? server.type.toLowerCase() : undefined;

    if (url && !server.command) {
      if (!url.startsWith("http://") && !url.startsWith("https://")) return null;
      const isRemoteType = !type || type === "http" || type === "sse" || type === "streamable-http" || type === "remote";
      if (isRemoteType) {
        const transportType = type === "streamable-http" ? "streamable-http" : undefined;
        return { serverUrl: url, serverType: "remote", transportType };
      }
    }

    const command = typeof server.command === "string" ? server.command : undefined;
    const rawArgs = Array.isArray(server.args) ? server.args : undefined;
    const args = rawArgs
      ? rawArgs
          .filter((a) => typeof a === "string" || typeof a === "number")
          .map(String)
          .slice(0, 100)
      : undefined;

    const environment = parseEnvObject(server.env);
    const transportType =
      type === "streamable-http" ? "streamable-http" :
      type === "stdio" ? "stdio" : undefined;

    if (!command && !args && environment.length === 0) return null;

    return {
      command,
      arguments: args,
      environment: environment.length > 0 ? environment : undefined,
      transportType,
      serverType: "local",
    };
  } catch {
    return null;
  }
}
