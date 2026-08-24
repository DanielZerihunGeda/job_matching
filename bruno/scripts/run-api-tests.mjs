import { spawnSync } from "node:child_process";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";

const root = resolve("bruno/collections/job-matching");
await mkdir(resolve("bruno/reports"), { recursive: true });

const port = process.env.API_PORT || "8000";
const healthUrl = `http://127.0.0.1:${port}/api/v1/health/live`;
const startupDeadline = Date.now() + 30_000;
let reachable = false;
while (Date.now() < startupDeadline) {
  try {
    const response = await fetch(healthUrl, { signal: AbortSignal.timeout(2_000) });
    if (response.ok) {
      reachable = true;
      break;
    }
  } catch {
    // The development container may still be inside its startup lifecycle.
  }
  await new Promise((resolveDelay) => setTimeout(resolveDelay, 500));
}
if (!reachable) {
  throw new Error(`Development API did not become reachable at ${healthUrl}`);
}

const args = [
  "run",
  "-r",
  "--env",
  "development",
  "--tests-only",
  "--bail",
  "--reporter-json",
  "../../reports/results.json",
  "--reporter-junit",
  "../../reports/results.xml",
  "--reporter-skip-headers",
  "Authorization",
  "--reporter-skip-request-body",
  ...process.argv.slice(2),
];

const result = spawnSync(resolve("node_modules/.bin/bru"), args, {
  cwd: root,
  env: process.env,
  stdio: "inherit",
});

if (result.error) {
  throw new Error(`Unable to start Bruno: ${result.error.message}`);
}
process.exitCode = result.signal ? 1 : (result.status ?? 1);
