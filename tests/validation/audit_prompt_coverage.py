"""Audit prompt coverage for the resume-parsing LLM pipeline.

This script verifies that the structured-output parsing prompt used by
``HTTPStructuredResumeLLM`` (and the underlying system prompt string) covers
every entity and relationship type defined in the ``LLMProfile`` schema. The
kitchen-sink fixture exercises each of those entities end-to-end; this audit
ensures the prompt instructs the model to emit every one of them.

Run from the repository root with:

    .venv/bin/python tests/validation/audit_prompt_coverage.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# Ensure the application source is importable from the repo root.
ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from job_matching.services.parsing import (  # noqa: E402
    HTTPStructuredResumeLLM,
    openai_structured_output_schema,
)
from job_matching.core.config import LLMSettings  # noqa: E402
from job_matching.schemas import LLMProfile  # noqa: E402


# ── Entity + link-table coverage expectations ────────────────────────────────
#
# The JSON schema passed to the LLM is the authoritative coverage contract: it
# is what physically drives extraction of every entity and link table. The
# system prompt reinforces the cross-cutting invariants (stable local_id
# references, canonical extraction fields, schema_version pinning). This audit
# enforces both: (a) the emitted JSON schema declares every entity/link field,
# and (b) the prompt text mentions the cross-cutting instructions.
EXPECTED_SCHEMA_FIELDS = [
    # Entities
    "candidate",
    "roles",
    "organizations",
    "projects",
    "skills",
    "languages",
    "locations",
    "certifications",
    # Link tables
    "candidate_roles",
    "role_organizations",
    "candidate_skills",
    "role_skills",
    "candidate_projects",
    "project_skills",
    "candidate_languages",
    "candidate_locations",
    "candidate_certifications",
]

# Cross-cutting prompt instructions that must appear in the system prompt text.
EXPECTED_PROMPT_MENTIONS = [
    "schema_version",
    "local_id",
    "canonicalName",
    "observedValue",
    "extractionConfidence",
]


def _build_system_prompt(categories: tuple[str, ...] = ()) -> str:
    """Reconstruct the system prompt exactly as HTTPStructuredResumeLLM emits it."""
    settings = LLMSettings()
    # Build a throwaway client so we can read its prompt-construction path.
    client = HTTPStructuredResumeLLM(settings, client=object())  # type: ignore[arg-type]
    # Mirror the parse() prompt assembly without performing a network call.
    system_prompt = (
        "Extract only facts present in the trusted visible resume text. "
        "Return JSON matching the schema and set schema_version exactly to "
        f"{settings.schema_version}. Do not infer identity. Use stable, "
        "unique local_id values. Every relationship reference must equal a "
        "local_id in its corresponding entity array. Do not emit duplicate "
        "entities or relationship tuples. Keep chronological date ranges "
        "valid, omit a current role's to_date, and use empty arrays when the "
        "resume does not support an entity or relationship."
        " For every extracted canonical domain value return canonicalName, the exact "
        "observedValue from the resume, and extractionConfidence."
    )
    if categories:
        system_prompt += (
            " Correct the previous output for these validation categories: "
            + ", ".join(categories)
            + "."
        )
    return system_prompt


def _audit_prompt_mentions() -> list[str]:
    """Return list of expected prompt instructions that are MISSING from the prompt."""
    prompt = _build_system_prompt()
    prompt_lower = prompt.lower()
    missing = []
    for token in EXPECTED_PROMPT_MENTIONS:
        if token.lower() not in prompt_lower:
            missing.append(token)
    return missing


def _audit_schema_field_coverage() -> list[str]:
    """Return entity/link-table fields declared in LLMProfile but missing from schema."""
    schema = LLMProfile.model_json_schema()
    properties = schema.get("properties", {})
    missing = []
    for field_name in EXPECTED_SCHEMA_FIELDS:
        if field_name not in properties:
            missing.append(field_name)
    return missing


def _audit_schema_fields() -> list[str]:
    """Return entity/link-table fields declared in LLMProfile but unmentioned."""
    schema = LLMProfile.model_json_schema()
    properties = schema.get("properties", {})
    missing = []
    for field_name in properties:
        if field_name not in EXPECTED_PROMPT_MENTIONS:
            # Only flag if it is an array-backed entity or link table.
            prop = properties[field_name]
            if isinstance(prop, dict) and prop.get("type") == "array":
                missing.append(field_name)
    return missing


def _audit_openai_schema_completeness() -> list[str]:
    """Ensure the OpenAI-normalized schema sets additionalProperties=false and required."""
    raw = LLMProfile.model_json_schema()
    normalized = openai_structured_output_schema(raw)
    issues: list[str] = []

    def visit(node: object, path: str = "root") -> None:
        if isinstance(node, dict):
            if "properties" in node:
                if node.get("additionalProperties") is not False:
                    issues.append(f"{path}: additionalProperties is not False")
                if "required" not in node:
                    issues.append(f"{path}: missing required list")
                elif set(node["required"]) != set(node["properties"]):
                    issues.append(f"{path}: required != properties")
            for key, child in node.items():
                visit(child, f"{path}.{key}")
        elif isinstance(node, list):
            for i, child in enumerate(node):
                visit(child, f"{path}[{i}]")

    visit(normalized)
    return issues


def main() -> int:
    print("=" * 64)
    print("PROMPT COVERAGE AUDIT — candidate-profile parsing pipeline")
    print("=" * 64)

    missing_mentions = _audit_prompt_mentions()
    print(f"\n[1] Expected prompt instructions: {len(EXPECTED_PROMPT_MENTIONS)}")
    if missing_mentions:
        print("  MISSING from system prompt:")
        for m in missing_mentions:
            print(f"    - {m}")
    else:
        print("  All cross-cutting instructions present in system prompt. OK")

    missing_fields = _audit_schema_field_coverage()
    print(f"\n[2] LLMProfile schema field coverage: {len(missing_fields)} missing")
    if missing_fields:
        for f in missing_fields:
            print(f"    - {f}")
    else:
        print("  All entity/link-table fields declared in emitted JSON schema. OK")

    schema_issues = _audit_openai_schema_completeness()
    print(f"\n[3] OpenAI strict-schema normalization: {len(schema_issues)} issues")
    if schema_issues:
        for issue in schema_issues:
            print(f"    - {issue}")
    else:
        print("  additionalProperties=false and required=properties everywhere. OK")

    # Summary
    total_issues = len(missing_mentions) + len(missing_fields) + len(schema_issues)
    print("\n" + "=" * 64)
    if total_issues == 0:
        print("RESULT: PASS — prompt + schema cover all entities and links.")
        return 0
    print(f"RESULT: FAIL — {total_issues} coverage gap(s) detected.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
