# Candidate-ingestion document fixtures

These documents contain fictional, synthetic test data only. They are shared by
pytest integration tests and deployed-API collections such as Bruno.

## Layout

- `valid/`: documents expected to be accepted and eventually reach `SUCCEEDED`.
- `invalid/`: documents expected to be rejected at upload or processing time.
- `security/`: valid documents containing hidden sentinel text that must never
  enter trusted extracted text.
- `manifest.json`: expected outcomes, artifact sizes, and SHA-256 digests.

Generate or refresh the corpus from the repository root:

```bash
.venv/bin/python tests/fixtures/candidate_ingestion/generate.py
```

The generator deliberately does not create an oversized fixture or an EICAR
antivirus fixture. Those should be generated temporarily by the test that needs
them rather than committed to the repository.

Real resumes, personal contact data, credentials, and production identifiers
must not be added to this directory.
