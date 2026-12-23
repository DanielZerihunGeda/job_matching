"""Resolve snapshot-local names against graph nodes and earlier items of this CV."""

from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from job_matching.schemas.profile import (
    Certification,
    Language,
    Location,
    Organization,
    Role,
    Skill,
)
from job_matching.services.aliases import AliasDomain, AliasResolver, normalized_aliases
from job_matching.services.normalization import (
    accept_alias,
    best_match,
    normalize_text,
    organization_key,
    role_title_key,
)
from job_matching.tracing import stage

type Node = dict[str, Any]
type Pages = Callable[[], AsyncIterator[dict[str, Node]]]
type Shared = Certification | Language | Location | Organization | Role | Skill


def key_for(domain: str, name: str) -> str:
    key = domain + ":" + (normalize_text(name).replace(" ", "-") or name.casefold())
    return key if len(key) <= 160 else f"{domain}:{uuid5(NAMESPACE_URL, key)}"


def conventional_aliases(
    name: str, values: list[str], threshold: float
) -> list[str]:
    return normalized_aliases(
        name, [v for v in values if accept_alias(name, v, threshold)]
    )[0]


def role_display(title: str) -> str:
    """The keyword without seniority, keeping the CV's spelling when it had none."""
    name = role_title_key(title)[0]
    if normalize_text(title) == name:
        return title
    return " ".join(
        word.upper() if word in {"ai", "ml", "qa", "vp"} else word.capitalize()
        for word in name.split()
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
                countryCanonicalKey=country.key
                if country
                else key_for("country", display),
            )
            domain = "city"
            value = item.city or ""
        elif isinstance(item, Role):
            domain = "role_title"
            value = role_display(item.title)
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
        canonical = entry.key if entry else key_for(domain.replace("_", "-"), name)
        composite = normalized or name.casefold()
        if isinstance(item, Location):
            extra.update(
                city=name or None, cityCanonicalKey=canonical if name else None
            )
            composite = normalize_text(extra["country"]) + "|" + normalized
            canonical = "location:" + composite
            name = name or extra["country"]
        else:
            extra["name"] = name
        if isinstance(item, Certification) and extra["issuer"]:
            composite = normalize_text(extra["issuer"]) + "|" + composite
            canonical = "certification:" + composite
        label = type(item).__name__
        node_id = str(uuid5(NAMESPACE_URL, f"{label}:{composite}"))
        return {
            **extra,
            label.lower() + "Id": node_id,
            "canonicalKey": canonical
            if len(canonical) <= 160
            else label.lower() + ":" + node_id,
            "aliases": conventional_aliases(name, aliases, self.threshold),
        }

    async def _best(
        self,
        pages: Pages,
        value: str,
        field: str,
        comparisons: list[Node] | None,
        *,
        primary: tuple[str, str] | None = None,
    ) -> tuple[Node | None, float]:
        best_id = None
        best = None
        score = 0.0
        async for page in pages():
            choices = (
                (
                    k,
                    v.get(field) or "",
                    (v.get("aliases") or []) if field in {"city", "name"} else [],
                )
                for k, v in page.items()
                if (primary is None or normalize_text(v.get(primary[0])) == primary[1])
                and (field != "city" or bool(v.get("city")) == bool(value))
                and (field != "issuer" or bool(v.get("issuer")) == bool(value))
            )
            candidate, similarity = best_match(
                value, choices, self.threshold, comparisons=comparisons
            )
            if candidate and (
                similarity > score
                or (similarity == score and (best_id is None or candidate < best_id))
            ):
                best_id = candidate
                best = page[candidate]
            score = max(score, similarity)
        return best, score

    async def resolve(self, item: Shared, pages: Pages) -> tuple[Node, bool]:
        label = type(item).__name__
        id_key = label.lower() + "Id"
        observed = (
            item.city or item.country
            if isinstance(item, Location)
            else item.title
            if isinstance(item, Role)
            else item.name
        )
        span = "role" if isinstance(item, Role) else "entity"
        with stage(f"neo4j.{span}_resolution") as call:
            incoming = self.describe(item)
            call.input({"label": label, "item": item, "threshold": self.threshold})
            steps: Node = {}
            primary = None
            if isinstance(item, (Location, Certification)):
                field = "country" if isinstance(item, Location) else "issuer"
                value = incoming.get(field) or ""
                compared = [] if call.capturing else None
                first, score = await self._best(pages, value, field, compared)
                steps[field] = {"value": value, "score": score, "compared": compared}
                if first is not None:
                    # A new city or credential inherits the resolved parent even
                    # when it has no second-stage match.
                    value = first.get(field) or ""
                    incoming = self.describe(
                        item.model_copy(update={field: value or None})
                    )
                primary = (field, normalize_text(value))
            key = "city" if isinstance(item, Location) else "name"
            compared = [] if call.capturing else None
            winner, score = await self._best(
                pages, incoming.get(key) or "", key, compared, primary=primary
            )
            node = winner or incoming
            if winner is not None:
                node["aliases"] = conventional_aliases(
                    node.get("name") or node.get("city") or node["country"],
                    (node.get("aliases") or []) + incoming["aliases"],
                    self.threshold,
                )
            method = "fuzzy_reused" if winner else "created_below_threshold"
            call.output(
                {
                    "label": label,
                    "observed": observed,
                    "normalized": normalize_text(
                        incoming.get("name") or incoming.get("city") or observed
                    ),
                    "seniority": role_title_key(item.title)[1]
                    if isinstance(item, Role)
                    else None,
                    "threshold": self.threshold,
                    "decision": "reused" if winner else "created",
                    "method": method,
                    "id": node[id_key],
                    "score": score,
                    "compared": compared,
                    **steps,
                }
            )
            return node, winner is None
