"""LLM client for alias candidate generation (offline batch process only).

Reuses the shared OpenAI-compatible structured output client from parsing.py
and LLMSettings from core.config for consistent configuration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from job_matching.core.config import LLMSettings
from job_matching.services.parsing import (
    OpenAIStructuredOutputClient,
    openai_structured_output_schema,
)


class ProposedAliasesSchema(BaseModel):
    """Structured output schema for LLM alias proposals."""
    model_config = ConfigDict(extra="forbid")

    proposed_aliases: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Additional commonly-used aliases/abbreviations/alternate spellings not already present"
    )


class AliasCandidateGenerator:
    """LLM-based alias candidate generator for offline enrichment.

    Uses the shared OpenAIStructuredOutputClient for transport,
    configured via LLMSettings (endpoint, api_key, model, timeout).
    """

    def __init__(self, settings: LLMSettings | None = None, client: OpenAIStructuredOutputClient | None = None) -> None:
        self.settings = settings or LLMSettings()
        self._client = client or OpenAIStructuredOutputClient(self.settings)

    def _build_prompt(self, domain: str, canonical_name: str, display_name: str, existing_aliases: list[str]) -> str:
        """Build the system prompt for alias generation."""
        existing = ", ".join(existing_aliases) if existing_aliases else "none"
        return (
            f"You are an expert in {domain} terminology. "
            f"Given the canonical entity below, propose additional commonly-used aliases, "
            f"abbreviations, or alternate spellings that real humans use but are NOT already listed.\n\n"
            f"Domain: {domain}\n"
            f"Canonical Name: {canonical_name}\n"
            f"Display Name: {display_name}\n"
            f"Existing Aliases: {existing}\n\n"
            f"Rules:\n"
            f"1. Only propose aliases that are genuinely used in practice\n"
            f"2. Do NOT repeat any existing aliases\n"
            f"3. Do NOT propose the canonical name or display name\n"
            f"4. Focus on: common abbreviations, alternate spellings, colloquial names, "
            f"acronyms, shorthand, typos people commonly make\n"
            f"5. Maximum 10 proposals\n"
            f"6. Return ONLY valid JSON matching the schema"
        )

    def _build_user_prompt(self, domain: str, canonical_name: str, display_name: str, existing_aliases: list[str]) -> str:
        """Build the user prompt."""
        return f"Propose additional aliases for {domain}: {display_name} ({canonical_name})"

    async def generate_candidates(
        self,
        domain: str,
        canonical_name: str,
        display_name: str,
        existing_aliases: list[str],
    ) -> list[str]:
        """Generate alias candidates for a single entity."""
        system_prompt = self._build_prompt(domain, canonical_name, display_name, existing_aliases)
        user_prompt = self._build_user_prompt(domain, canonical_name, display_name, existing_aliases)

        schema = ProposedAliasesSchema.model_json_schema()

        result = await self._client.complete(
            system_prompt=system_prompt,
            user_text=user_prompt,
            schema_name="alias_proposals",
            schema=schema,
            span_name="llm.alias_enrichment",
        )

        # Parse the JSON content from the LLM result
        content = result.payload
        if isinstance(content, str):
            validated = ProposedAliasesSchema.model_validate_json(content)
        else:
            validated = ProposedAliasesSchema.model_validate(content)
        return validated.proposed_aliases


@dataclass
class GenerationResult:
    """Result of candidate generation for one entity."""
    domain: str
    canonical_key: str
    canonical_name: str
    display_name: str
    existing_aliases: list[str]
    proposed_aliases: list[str]
    error: str | None = None


async def generate_candidates_for_domain(
    catalog,
    domain: str,
    generator: AliasCandidateGenerator,
    limit: int | None = None,
) -> list[GenerationResult]:
    """Generate candidates for all entities in a domain."""
    definition = catalog.domains[domain]

    results: list[GenerationResult] = []
    for i, entry in enumerate(definition.entries):
        if limit and i >= limit:
            break

        try:
            proposed = await generator.generate_candidates(
                domain=domain,
                canonical_name=entry.key,
                display_name=entry.display,
                existing_aliases=entry.aliases,
            )
            results.append(GenerationResult(
                domain=domain,
                canonical_key=entry.key,
                canonical_name=entry.key,
                display_name=entry.display,
                existing_aliases=entry.aliases,
                proposed_aliases=proposed,
            ))
        except Exception as e:
            results.append(GenerationResult(
                domain=domain,
                canonical_key=entry.key,
                canonical_name=entry.key,
                display_name=entry.display,
                existing_aliases=entry.aliases,
                proposed_aliases=[],
                error=str(e),
            ))

    return results


async def generate_candidates_all_domains(
    catalog,
    generator: AliasCandidateGenerator,
    domains: list[str] | None = None,
    limit_per_domain: int | None = None,
) -> dict[str, list[GenerationResult]]:
    """Generate candidates for all or specified domains."""
    from job_matching.services.aliases import AliasDomain

    target_domains = domains or list(AliasDomain.__args__)
    results: dict[str, list[GenerationResult]] = {}

    for domain in target_domains:
        results[domain] = await generate_candidates_for_domain(
            catalog, domain, generator, limit=limit_per_domain
        )

    return results


__all__ = [
    "AliasCandidateGenerator",
    "GenerationResult",
    "generate_candidates_for_domain",
    "generate_candidates_all_domains",
    "ProposedAliasesSchema",
]