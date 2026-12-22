"""Resolve snapshot-local names against graph nodes and earlier items of this CV."""

from typing import Any
from uuid import NAMESPACE_URL, uuid5

from job_matching.schemas.profile import (
    Certification,
    Language,
    Location,
    Organization,
    Skill,
)
from job_matching.services.aliases import AliasDomain, AliasResolver, normalized_aliases
from job_matching.services.normalization import (
    accept_alias,
    best_match,
    normalize_text,
    organization_key,
)
from job_matching.tracing import stage

type Node = dict[str, Any]
type Shared = Certification | Language | Location | Organization | Skill


def key_for(domain: str, name: str) -> str:
    return domain + ":" + (normalize_text(name).replace(" ", "-") or name.casefold())


def conventional_aliases(
    name: str, values: list[str], threshold: float
) -> tuple[list[str], list[str]]:
    return normalized_aliases(
        name, [v for v in values if accept_alias(name, v, threshold)]
    )


class SharedResolution:
    def __init__(self, catalog: AliasResolver, threshold: float):
        self.catalog = catalog
        self.threshold = threshold

    def describe(self, item: Shared) -> Node:
        domain: AliasDomain
        aliases = list(item.aliases)
        extra: Node = {}
        context = None
        if isinstance(item, Location):
            country = self.catalog.exact_entry("country", item.country)
            display = country.display if country else item.country
            context = {
                "countryCode": country.metadata["countryCode"] if country else display
            }
            extra.update(
                country=display,
                countryNormalizedAliases=country.aliases if country else [],
                countryCanonicalKey=country.key
                if country
                else key_for("country", display),
            )
            domain = "city"
            value = item.city or ""
        else:
            value = item.name
            if isinstance(item, Organization):
                domain = "organization"
                value, other = organization_key(value)
                aliases.extend(other)
                # Preserve the trading name's capitalization on first use.
                words = item.name.split()
                for end in range(len(words), 0, -1):
                    if normalize_text(" ".join(words[:end])) == value:
                        value = " ".join(words[:end])
                        break
                industry = (
                    self.catalog.exact_entry("industry", item.industry)
                    if item.industry
                    else None
                )
                extra.update(
                    industry=item.industry,
                    industryCanonicalKey=industry.key
                    if industry
                    else key_for("industry", item.industry)
                    if item.industry
                    else None,
                    industryNormalizedAliases=industry.aliases if industry else [],
                )
            elif isinstance(item, Skill):
                domain = "skill"
                extra["category"] = item.category
            elif isinstance(item, Language):
                domain = "language"
            else:
                domain = "certification"
                issuer = (
                    self.catalog.exact_entry("certification_issuer", item.issuer)
                    if item.issuer
                    else None
                )
                extra.update(
                    issuerNormalizedAliases=issuer.aliases if issuer else [],
                    issuer=issuer.display if issuer else item.issuer,
                    issuerCanonicalKey=issuer.key
                    if issuer
                    else key_for("issuer", item.issuer)
                    if item.issuer
                    else None,
                )
        entry = self.catalog.exact_entry(domain, value, context)
        name = entry.display if entry else value
        if entry:
            aliases.extend(entry.aliases)
        normalized = normalize_text(name)
        canonical = entry.key if entry else key_for(domain, name)
        composite = normalized or name.casefold()
        if isinstance(item, Location):
            extra.update(
                city=name or None, cityCanonicalKey=canonical if name else None
            )
            composite = normalize_text(extra["country"]) + "|" + normalized
            canonical = "location:" + composite
            name = name or extra["country"]
        elif isinstance(item, Certification) and extra["issuer"]:
            composite = normalize_text(extra["issuer"]) + "|" + composite
            canonical = "certification:" + composite
        label = type(item).__name__
        node_id = str(uuid5(NAMESPACE_URL, f"{label}:{composite}"))
        aliases, keys = conventional_aliases(name, aliases, self.threshold)
        return {
            **extra,
            label.lower() + "Id": node_id,
            "canonicalKey": canonical,
            "name": name,
            "normalizedName": normalize_text(name),
            "aliases": aliases,
            "normalizedAliases": keys,
            "normalizedComposite": composite,
            "lookupBucket": label,
        }

    def resolve(self, item: Shared, nodes: dict[str, Node]) -> tuple[Node, bool]:
        label = type(item).__name__
        id_key = label.lower() + "Id"
        observed = (
            (item.city or item.country) if isinstance(item, Location) else item.name
        )
        with stage("neo4j.entity_resolution") as call:
            incoming = self.describe(item)
            call.input({"label": label, "item": item, "threshold": self.threshold})
            pool = nodes
            steps: Node = {}
            if isinstance(item, (Location, Certification)):
                field = "country" if isinstance(item, Location) else "issuer"
                primary = incoming.get(field) or ""
                compared = []
                winner, score = best_match(
                    primary,
                    ((k, v.get(field) or "", []) for k, v in nodes.items()),
                    self.threshold,
                    comparisons=compared,
                )
                steps[field] = {"value": primary, "score": score, "compared": compared}
                pool = {
                    k: v
                    for k, v in nodes.items()
                    if winner
                    and normalize_text(v.get(field))
                    == normalize_text(nodes[winner].get(field))
                }
                if isinstance(item, Location):
                    pool = {
                        k: v
                        for k, v in pool.items()
                        if bool(v.get("city")) == bool(item.city)
                    }
            compared = []
            key = "city" if isinstance(item, Location) else "name"
            chosen, score = best_match(
                incoming.get(key) or "",
                ((k, v.get(key) or "", v.get("aliases", [])) for k, v in pool.items()),
                self.threshold,
                comparisons=compared,
            )
            if chosen is not None:
                node = nodes[chosen]
                node["aliases"], node["normalizedAliases"] = conventional_aliases(
                    node["name"],
                    node.get("aliases", []) + incoming["aliases"],
                    self.threshold,
                )
            else:
                node = incoming
                nodes[node[id_key]] = node
            call.output(
                {
                    "label": label,
                    "observed": observed,
                    "normalized": incoming["normalizedName"],
                    "threshold": self.threshold,
                    "decision": "reused" if chosen else "created",
                    "method": "fuzzy_reused" if chosen else "created_below_threshold",
                    "id": node[id_key],
                    "score": score,
                    "compared": compared,
                    **steps,
                }
            )
            return node, chosen is None
