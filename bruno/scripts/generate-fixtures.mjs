import { copyFile, mkdir, open } from "node:fs/promises";
import { dirname, resolve } from "node:path";

const target = resolve("bruno/fixtures/oversized.pdf");
// Exceed both UPLOAD_MAX_BYTES and the middleware's 64 KiB multipart allowance.
const size = 10 * 1024 * 1024 + 128 * 1024;

await mkdir(dirname(target), { recursive: true });
await copyFile(
  resolve("tests/fixtures/candidate_ingestion/valid/minimal.pdf"),
  resolve("bruno/fixtures/unsupported.exe"),
);
const fixture = await open(target, "w", 0o600);
try {
  await fixture.write(Buffer.from("%PDF-1.7\n"), 0, 9, 0);
  await fixture.truncate(size);
} finally {
  await fixture.close();
}
