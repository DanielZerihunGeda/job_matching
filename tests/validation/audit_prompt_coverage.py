"""Audit the provider's actual nested contract, including all entity descriptions."""

from job_matching.schemas.extraction import CVExtraction
from job_matching.services.parsing import openai_structured_output_schema


def main() -> int:
    schema = openai_structured_output_schema(CVExtraction.model_json_schema())
    errors = []
    for name, model in {"CVExtraction": schema, **schema["$defs"]}.items():
        if "properties" not in model:
            continue
        fields = model["properties"]
        if (
            model["required"] != list(fields)
            or model["additionalProperties"] is not False
        ):
            errors.append(f"{name} fails strict structured output")
        for key, field in fields.items():
            if not field.get("description"):
                errors.append(f"{name}.{key} needs a field definition")
    for name in (
        "Seniority",
        "EngagementType",
        "ProjectType",
        "SkillCategory",
        "Proficiency",
    ):
        if not schema["$defs"].get(name, {}).get("enum"):
            errors.append(f"{name} needs enum values")
    for error in errors:
        print(error)
    print("FAIL" if errors else "PASS")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
