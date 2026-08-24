# Bruno API tests

These OpenCollection YAML tests target the disposable Docker Compose development
stack at `http://127.0.0.1:${API_PORT:-8000}`. They use real HTTP, PostgreSQL,
Neo4j, ClamAV, in-process workers, and the development provider configuration.

Keep `APP_SERVICE_CREDENTIAL` in the ignored repository-root `.env`. Then run:

```bash
npm install
npm run test:api
```

The runner waits briefly for liveness, generates deterministic oversized and
unsupported-extension fixtures under the ignored `bruno/fixtures/` directory,
executes requests sequentially in Bruno safe mode, and writes sanitized JSON and
JUnit reports under the ignored `bruno/reports/` directory.

Focused feedback loops are available with Bruno tags, for example:

```bash
npm run test:api -- --tags smoke
npm run test:api -- --tags processing-rejection
npm run test:api -- --tags negative
npm run test:api -- --tags large-file
```
