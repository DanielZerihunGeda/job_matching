"""Alias normalization plus optional bootstrap catalog data."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from importlib.resources import files
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from job_matching.services.normalization import (
    NORMALIZER_VERSION,
    levenshtein_similarity,
    normalize_text,
)

AliasDomain = Literal[
    "skill",
    "certification",
    "certification_issuer",
    "language",
    "country",
    "city",
    "role_title",
    "industry",
    "employment_type",
    "proficiency",
    "organization",
]
ResolutionStatus = Literal["resolved", "ambiguous", "unresolved"]
ResolutionMethod = Literal[
    "stable_id",
    "authoritative_code",
    "canonical",
    "alias",
    "levenshtein",
    "semantic",
    "ambiguous",
    "unresolved",
]


def canonical_key(domain: AliasDomain | str, canonical_name: str) -> str:
    """Build a stable, human-readable key without consulting a catalog."""

    normalized = normalize_text(canonical_name)
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    if not slug:
        raise ValueError("canonical name must contain letters or numbers")
    prefix = {"employment_type": "employment", "role_title": "role-title"}.get(
        str(domain), str(domain).replace("_", "-")
    )
    return f"{prefix}:{slug}"


def normalized_aliases(canonical_name: str, observed_values: list[str]) -> tuple[list[str], list[str]]:
    """Return stable display/normalized alias arrays, excluding the canonical name."""

    canonical = normalize_text(canonical_name)
    by_normalized: dict[str, str] = {}
    for value in observed_values:
        display = value.strip()
        normalized = normalize_text(display)
        if display and normalized and normalized != canonical:
            current = by_normalized.get(normalized)
            if current is None or (display.casefold(), display) < (current.casefold(), current):
                by_normalized[normalized] = display
    keys = sorted(by_normalized)
    return [by_normalized[key] for key in keys], keys


class CatalogModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AliasEntry(CatalogModel):
    key: str = Field(min_length=3, max_length=160, pattern=r"^[A-Za-z0-9:_.-]+$")
    display: str = Field(min_length=1, max_length=256)
    aliases: list[str] = Field(default_factory=list, max_length=100)
    codes: list[str] = Field(default_factory=list, max_length=32)
    metadata: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_normalized_aliases(self) -> Self:
        if any(alias != normalize_text(alias) for alias in self.aliases):
            raise ValueError("catalog aliases must already be normalized")
        if len(self.aliases) != len(set(self.aliases)):
            raise ValueError("entry contains duplicate normalized aliases")
        return self


class AliasDomainCatalog(CatalogModel):
    fuzzy_threshold: float = Field(alias="fuzzyThreshold", ge=0, le=1)
    entries: list[AliasEntry] = Field(max_length=10_000)
    ambiguous_aliases: dict[str, list[str]] = Field(
        default_factory=dict, alias="ambiguousAliases"
    )

    @model_validator(mode="after")
    def validate_uniqueness(self) -> Self:
        keys = [entry.key for entry in self.entries]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate canonical key in alias domain")
        known = set(keys)
        alias_targets: dict[str, set[str]] = {}
        code_targets: dict[str, set[str]] = {}
        for entry in self.entries:
            for alias in (*entry.aliases, normalize_text(entry.display)):
                alias_targets.setdefault(alias, set()).add(entry.key)
            for code in entry.codes:
                code_targets.setdefault(code.casefold(), set()).add(entry.key)
        for alias, targets in alias_targets.items():
            if len(targets) <= 1:
                continue
            declared = self.ambiguous_aliases.get(alias)
            if declared is None or set(declared) != targets:
                raise ValueError("duplicate normalized alias is not explicitly ambiguous")
        if any(len(targets) > 1 for targets in code_targets.values()):
            raise ValueError("authoritative code maps to multiple canonical keys")
        for alias, targets in self.ambiguous_aliases.items():
            if alias != normalize_text(alias):
                raise ValueError("ambiguous alias must be normalized")
            if len(targets) < 2 or not set(targets) <= known:
                raise ValueError("ambiguous alias must reference at least two known keys")
        return self


class AliasCatalog(CatalogModel):
    catalog_version: str = Field(
        alias="catalogVersion", pattern=r"^[A-Za-z0-9_.-]{1,64}$"
    )
    normalizer_version: str = Field(
        alias="normalizerVersion", pattern=r"^[A-Za-z0-9_.-]{1,64}$"
    )
    domains: dict[AliasDomain, AliasDomainCatalog]

    @model_validator(mode="after")
    def validate_domains_and_versions(self) -> Self:
        required = set(AliasDomain.__args__)  # type: ignore[attr-defined]
        if set(self.domains) != required:
            raise ValueError("alias catalog domains are incomplete or unknown")
        if self.normalizer_version != NORMALIZER_VERSION:
            raise ValueError("alias catalog normalizer version is incompatible")
        return self

    @classmethod
    def load(cls, path: Any) -> AliasCatalog:
        with path.open("r", encoding="utf-8") as stream:
            return cls.model_validate(json.load(stream))


class AliasResolution(CatalogModel):
    domain: AliasDomain
    original_value: str = Field(min_length=1, max_length=512)
    normalized_value: str = Field(max_length=512)
    status: ResolutionStatus
    method: ResolutionMethod
    confidence: float = Field(ge=0, le=1)
    canonical_key: str | None = Field(default=None, max_length=160)
    canonical_display: str | None = Field(default=None, max_length=256)
    metadata: dict[str, str] = Field(default_factory=dict)
    candidates: list[str] = Field(default_factory=list, max_length=20)
    catalog_version: str = Field(max_length=64)
    normalizer_version: str = Field(max_length=64)


class AliasResolver:
    """Resolve only explicitly aliasable entity domains in a fixed order."""

    def __init__(self, catalog: AliasCatalog) -> None:
        self.catalog = catalog
        self._by_key: dict[str, dict[str, AliasEntry]] = {}
        self._by_code: dict[str, dict[str, AliasEntry]] = {}
        self._by_canonical: dict[str, dict[str, list[AliasEntry]]] = {}
        self._by_alias: dict[str, dict[str, list[AliasEntry]]] = {}
        for domain, definition in catalog.domains.items():
            self._by_key[domain] = {item.key: item for item in definition.entries}
            self._by_code[domain] = {
                code.casefold(): item
                for item in definition.entries
                for code in item.codes
            }
            canonical: dict[str, list[AliasEntry]] = {}
            aliases: dict[str, list[AliasEntry]] = {}
            for item in definition.entries:
                canonical.setdefault(normalize_text(item.display), []).append(item)
                for alias in item.aliases:
                    aliases.setdefault(alias, []).append(item)
            self._by_canonical[domain] = canonical
            self._by_alias[domain] = aliases

    def exact_entry(self,domain:AliasDomain,value:str,context:dict[str,str]|None=None) -> AliasEntry|None:
        """Resolve only conventional names here. Score spelling differences against graph nodes."""
        key = normalize_text(value)
        entries = self._by_canonical[domain].get(key) or self._by_alias[domain].get(key,[])
        matches = self._compatible(domain,entries,context)
        return matches[0] if len(matches)==1 else None

    def resolve(
        self,
        domain: AliasDomain,
        value: str,
        *,
        context: dict[str, str] | None = None,
        semantic_candidates: list[tuple[str, float]] | None = None,
    ) -> AliasResolution:
        original = value.strip()
        normalized = normalize_text(original)
        if not original:
            raise ValueError("alias resolution value must not be empty")
        definition = self.catalog.domains[domain]
        if original in self._by_key[domain]:
            return self._resolved(domain, original, normalized, self._by_key[domain][original], "stable_id", 1)
        code = self._by_code[domain].get(original.casefold())
        if code is not None:
            return self._resolved(domain, original, normalized, code, "authoritative_code", 1)
        exact = self._compatible(domain, self._by_canonical[domain].get(normalized, []), context)
        if exact:
            return self._unique_or_ambiguous(domain, original, normalized, exact, "canonical", 1)
        aliases = self._compatible(domain, self._by_alias[domain].get(normalized, []), context)
        if aliases:
            return self._unique_or_ambiguous(domain, original, normalized, aliases, "alias", 1)
        scored = sorted(
            (
                (levenshtein_similarity(normalized, alias), entry.key, entry)
                for mapping in (self._by_alias[domain],self._by_canonical[domain]) for alias, entries in mapping.items()
                for entry in self._compatible(domain, entries, context)
            ),
            key=lambda item: (-item[0], item[1]),
        )
        if scored and scored[0][0] >= definition.fuzzy_threshold:
            best_score = scored[0][0]
            best = {item.key: item for score, _, item in scored if score == best_score}
            return self._unique_or_ambiguous(domain, original, normalized, list(best.values()), "levenshtein", best_score)
        if semantic_candidates:
            valid = [(key, score) for key, score in semantic_candidates if key in self._by_key[domain] and 0 <= score <= 1]
            valid.sort(key=lambda item: (-item[1], item[0]))
            if valid and valid[0][1] >= definition.fuzzy_threshold:
                return self._resolved(domain, original, normalized, self._by_key[domain][valid[0][0]], "semantic", valid[0][1])
        return self._result(domain, original, normalized, "unresolved", "unresolved", scored[0][0] if scored else 0)

    @staticmethod
    def _compatible(domain: str, entries: list[AliasEntry], context: dict[str, str] | None) -> list[AliasEntry]:
        if domain not in {"city", "organization"} or not context:
            return entries
        result = []
        for entry in entries:
            if all(not entry.metadata.get(key) or entry.metadata.get(key) == value for key, value in context.items()):
                result.append(entry)
        return result

    def _unique_or_ambiguous(self, domain: AliasDomain, original: str, normalized: str, entries: list[AliasEntry], method: ResolutionMethod, confidence: float) -> AliasResolution:
        unique = {item.key: item for item in entries}
        if len(unique) == 1:
            return self._resolved(domain, original, normalized, next(iter(unique.values())), method, confidence)
        return self._result(domain, original, normalized, "ambiguous", "ambiguous", confidence, candidates=sorted(unique))

    def _resolved(self, domain: AliasDomain, original: str, normalized: str, entry: AliasEntry, method: ResolutionMethod, confidence: float) -> AliasResolution:
        return self._result(domain, original, normalized, "resolved", method, confidence, entry=entry)

    def _result(self, domain: AliasDomain, original: str, normalized: str, status: ResolutionStatus, method: ResolutionMethod, confidence: float, *, entry: AliasEntry | None = None, candidates: list[str] | None = None) -> AliasResolution:
        return AliasResolution(
            domain=domain,
            original_value=original,
            normalized_value=normalized,
            status=status,
            method=method,
            confidence=confidence,
            canonical_key=entry.key if entry else None,
            canonical_display=entry.display if entry else None,
            metadata=entry.metadata if entry else {},
            candidates=candidates or [],
            catalog_version=self.catalog.catalog_version,
            normalizer_version=self.catalog.normalizer_version,
        )


@lru_cache(maxsize=1)
def get_default_alias_resolver() -> AliasResolver:
    resource = files("job_matching.resources").joinpath("alias_catalog.v2.json")
    return AliasResolver(AliasCatalog.load(resource))


__all__ = [
    "AliasCatalog",
    "AliasDomain",
    "AliasEntry",
    "AliasResolution",
    "AliasResolver",
    "get_default_alias_resolver",
    "canonical_key",
    "normalized_aliases",
]
