#!/usr/bin/env node
/**
 * Cross-platform Next.js launcher preserving the local-edge / remote-readonly
 * security boundary (Windows / macOS / Linux).
 *
 * Modes:
 * - default (local): binds 127.0.0.1:<port> with GPGZT_LOCAL_EDGE=1 so local
 *   browser writes through Next /api/* rewrites keep Origin/Referer.
 * - --remote (or any non-loopback -H/--hostname): never sets GPGZT_LOCAL_EDGE
 *   so remote devices (LAN / Tailscale) are strictly read-only.
 */
import { spawn } from "node:child_process";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const nextBin = require.resolve("next/dist/bin/next");

const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1"]);

function extractHostFlag(args) {
  for (let i = 0; i < args.length; i += 1) {
    const arg = args[i];
    if ((arg === "-H" || arg === "--hostname") && i + 1 < args.length) {
      return args[i + 1];
    }
    if (arg.startsWith("--hostname=")) {
      return arg.slice("--hostname=".length);
    }
  }
  return null;
}

const rawArgs = process.argv.slice(2);
const mode = rawArgs[0];
if (mode !== "dev" && mode !== "start") {
  console.error("Usage: node scripts/run-next.mjs <dev|start> [--remote] [extra next args...]");
  process.exit(2);
}

const extraArgs = rawArgs.slice(1);
const remoteIndex = extraArgs.indexOf("--remote");
const isRemote = remoteIndex !== -1;
if (isRemote) {
  extraArgs.splice(remoteIndex, 1);
}

const explicitHost = extractHostFlag(extraArgs);
const hasPortFlag = extraArgs.some((a) => a === "-p" || a === "--port" || a.startsWith("--port="));

const defaultPort = process.env.PORT || (isRemote ? "3100" : "3000");
const defaultHost = isRemote ? "0.0.0.0" : "127.0.0.1";
const effectiveHost = (explicitHost || defaultHost).trim().toLowerCase();
const isTrustedLoopback = !isRemote && LOOPBACK_HOSTS.has(effectiveHost);

const nextArgs = [nextBin, mode];
if (!explicitHost) nextArgs.push("-H", defaultHost);
if (!hasPortFlag) nextArgs.push("-p", defaultPort);
nextArgs.push(...extraArgs);

const env = { ...process.env };
if (isTrustedLoopback) {
  env.GPGZT_LOCAL_EDGE = "1";
} else {
  delete env.GPGZT_LOCAL_EDGE;
}

const child = spawn(process.execPath, nextArgs, {
  stdio: "inherit",
  env,
});

for (const sig of ["SIGINT", "SIGTERM"]) {
  process.on(sig, () => {
    if (child.exitCode === null && child.signalCode === null) {
      child.kill(sig);
    }
  });
}

child.on("exit", (code, signal) => {
  if (signal) {
    process.kill(process.pid, signal);
    return;
  }
  process.exit(code ?? 0);
});
