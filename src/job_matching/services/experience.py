"""Resolve candidate-owned experience inside a single projection transaction."""

from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import uuid4

from job_matching.schemas.profile import CandidateRole, ParsedProfile, Project, Role
from job_matching.services.aliases import AliasResolver
from job_matching.services.graph_resolution import Node, conventional_aliases, key_for
from job_matching.services.normalization import best_match, role_title_key
from job_matching.tracing import stage

# Ownership also covers roles retained after dropping all their invalid periods.
READ_ROLES = """CYPHER 25
MATCH (r:Role {candidateId:$owner})
OPTIONAL MATCH (r)-[:AT]->(o:Organization)
OPTIONAL MATCH (:Candidate)-[p:HAS_EXPERIENCE_IN]->(r)
RETURN r.roleId AS id,r.title AS title,r.normalizedTitle AS normalizedTitle,
       r.titleAliases AS aliases,r.titleCanonicalKey AS titleKey,o.organizationId AS org,
       collect(p{.from,.to,.seniority,.engagementType,.isCurrent,edge:elementId(p)}) AS periods"""


def embedding(item: Role | Project) -> Node:
    return {
        "description": item.description,
        "embedding": item.embedding,
        "embeddingModel": item.embedding_model,
        "embeddingDimension": len(item.embedding) if item.embedding else None,
    }


def _month(value: date) -> int:
    return value.year * 12 + value.month


def _touches(left: Node, right: Node) -> bool:
    a, b = left["from"], right["from"]
    if a is None or b is None:
        return a is b
    if a == b:
        return True
    earlier, later = (left, right) if a < b else (right, left)
    if earlier["to"] is None or later["from"] < earlier["to"]:
        return True
    # A change of level at the boundary is a promotion, not a date correction.
    return (
        left["seniority"] == right["seniority"]
        and _month(later["from"]) <= _month(earlier["to"]) + 1
    )


def _merge_period(
    periods: list[Node],
    period: CandidateRole,
    level: str | None,
    role_id: str,
    obsolete: list[str],
) -> None:
    row = {
        "from": period.from_date,
        "to": period.to_date,
        "isCurrent": period.is_current,
        "seniority": period.seniority or level,
        "engagementType": period.engagement_type,
    }
    with stage("neo4j.period_resolution") as call:
        call.input({"roleId": role_id, "incoming": row, "existing": periods})
        matches = [p for p in periods if _touches(p, row)]
        if matches:
            for p in matches:
                periods.remove(p)
            row["from"] = (
                min([row["from"], *(p["from"] for p in matches)])
                if row["from"]
                else None
            )
            ends = [p["to"] for p in matches] + [row["to"]]
            row["to"] = (
                None
                if row["isCurrent"]
                else max((end for end in ends if end), default=None)
            )
            edges = [p["edge"] for p in matches if p.get("edge")]
            if edges:
                row["edge"] = edges[0]
                obsolete.extend(edges[1:])
        row["dirty"] = True
        periods.append(row)
        call.output(
            {
                "roleId": role_id,
                "decision": "merged" if matches else "added",
                "overwritten": ["isCurrent", "seniority", "engagementType"]
                if matches
                else [],
                "period": row,
            }
        )


@dataclass
class ProjectionContext:
    tx: Any
    profile: ParsedProfile
    refs: dict[str, dict[str, str]]
    params: dict[str, Any]


async def resolve_roles(
    context: ProjectionContext,
    catalog: AliasResolver,
    threshold: float,
) -> None:
    profile, refs, params = context.profile, context.refs, context.params
    owner = str(profile.candidate.candidate_id)
    result = await context.tx.run(READ_ROLES, owner=owner)
    roles = {r["id"]: dict(r) async for r in result}
    for role in roles.values():
        for period in role["periods"]:
            for field in ("from", "to"):
                if period[field] is not None:
                    period[field] = period[field].to_native()
    organizations = {
        r.role_ref: refs["Organization"][r.organization_ref]
        for r in profile.role_organizations
    }
    writes: dict[str, Node] = {}
    refs["Role"] = {}
    for item in profile.roles:
        org = organizations.get(item.local_id)
        title, level = role_title_key(item.title)
        entry = catalog.exact_entry("role_title", title)
        display = (
            entry.display
            if entry
            else item.title
            if not level
            else " ".join(
                word.upper() if word in {"ai", "ml", "qa", "vp"} else word.capitalize()
                for word in title.split()
            )
        )
        normalized = role_title_key(display)[0]
        compared = []
        with stage("neo4j.role_resolution") as call:
            call.input(
                {
                    "title": item.title,
                    "normalized": normalized,
                    "seniority": level,
                    "organizationId": org,
                    "threshold": threshold,
                }
            )
            chosen, score = best_match(
                normalized,
                (
                    (
                        k,
                        v["normalizedTitle"],
                        [role_title_key(a)[0] for a in v["aliases"]],
                    )
                    for k, v in roles.items()
                    if v["org"] == org
                ),
                threshold,
                comparisons=compared,
            )
            role_id = chosen or str(uuid4())
            role = roles.setdefault(
                role_id,
                {
                    "org": org,
                    "title": display,
                    "titleKey": entry.key
                    if entry
                    else key_for("role-title", normalized),
                    "normalizedTitle": normalized,
                    "aliases": [],
                    "periods": [],
                },
            )
            aliases = role["aliases"] + item.aliases + (entry.aliases if entry else [])
            role["aliases"], keys = conventional_aliases(
                role["title"], aliases, threshold
            )
            refs["Role"][item.local_id] = role_id
            writes[role_id] = {
                "roleId": role_id,
                "organizationId": org,
                "title": role["title"],
                "normalizedTitle": role["normalizedTitle"],
                "titleCanonicalKey": role["titleKey"],
                "props": {
                    **embedding(item),
                    "candidateId": owner,
                    "resolutionMethod": "levenshtein",
                    "resolutionThreshold": threshold,
                    "resolutionScore": score,
                    "titleAliases": role["aliases"],
                    "titleNormalizedAliases": keys,
                },
            }
            call.output(
                {
                    "decision": "reused" if chosen else "created",
                    "roleId": role_id,
                    "score": score,
                    "threshold": threshold,
                    "compared": compared,
                }
            )
        for period in profile.candidate_roles:
            if period.role_ref == item.local_id:
                _merge_period(
                    role["periods"], period, level, role_id, params["obsolete"]
                )
    params["roles"] = list(writes.values())
    for role_id, role in roles.items():
        for period in role["periods"]:
            if period.pop("dirty", False):
                edge = period.pop("edge", None)
                params["periods"].append(
                    {"roleId": role_id, "edge": edge, "props": period}
                )
    params["roleSkills"] = [
        {
            "roleId": refs["Role"][r.role_ref],
            "skillId": refs["Skill"][r.skill_ref],
            "primary": r.is_primary,
        }
        for r in profile.role_skills
    ]


READ_PROJECTS = """CYPHER 25
MATCH (p:Project {candidateId:$owner})
OPTIONAL MATCH (source)-[:HAS_PROJECT]->(p)
RETURN p.projectId AS id,p.name AS name,p.embedding AS embedding,p.embeddingModel AS model,
       p.embeddingDimension AS dimension,collect(coalesce(source.roleId,source.candidateId)) AS sources"""


def _cosine(left: list[float], right: list[float]) -> float:
    from math import hypot, sumprod

    scale = hypot(*left) * hypot(*right)
    return min(1.0, sumprod(left, right) / scale) if scale else 0.0


async def resolve_projects(
    context: ProjectionContext,
    threshold: float,
) -> None:
    from job_matching.services.embeddings import project_embedding_text

    profile, refs, params = context.profile, context.refs, context.params
    owner = str(profile.candidate.candidate_id)
    result = await context.tx.run(READ_PROJECTS, owner=owner)
    projects = {r["id"]: dict(r) async for r in result}
    writes: dict[str, Node] = {}
    ids = {}
    standalone = {r.project_ref for r in profile.candidate_projects}
    for item in profile.projects:
        with stage("neo4j.project_resolution") as call:
            call.input(
                {
                    "name": item.name,
                    "text": project_embedding_text(profile, item.local_id),
                    "threshold": threshold,
                }
            )
            compared: list[Node] = []
            if item.embedding:
                for node_id, node in projects.items():
                    if node["model"] == item.embedding_model and node[
                        "dimension"
                    ] == len(item.embedding):
                        compared.append(
                            {
                                "id": node_id,
                                "name": node["name"],
                                "cosine": _cosine(item.embedding, node["embedding"]),
                            }
                        )
            best = min(
                compared, key=lambda row: (-row["cosine"], row["id"]), default=None
            )
            reuse = best is not None and best["cosine"] >= threshold
            project_id = best["id"] if best and reuse else str(uuid4())
            ids[item.local_id] = project_id
            sources = {
                refs["Role"][r.role_ref]
                for r in profile.role_projects
                if r.project_ref == item.local_id
            }
            if item.local_id in standalone:
                sources.add(owner)
            existing = set(projects.get(project_id, {}).get("sources", []))
            added = sorted(sources - existing)
            projects[project_id] = {
                "name": item.name,
                "model": item.embedding_model,
                "embedding": item.embedding,
                "dimension": len(item.embedding or []),
                "sources": sources | existing,
            }
            writes[project_id] = {
                "projectId": project_id,
                "props": {
                    **embedding(item),
                    "candidateId": owner,
                    "resolutionMethod": "cosine",
                    "resolutionThreshold": threshold,
                    "resolutionScore": best["cosine"] if best else 0.0,
                    "name": item.name,
                    "projectType": item.project_type,
                    "startDate": item.start_date,
                    "endDate": item.end_date,
                },
            }
            for source in added:
                if source == owner:
                    params["candidateProjects"].append(project_id)
                else:
                    params["roleProjects"].append(
                        {"roleId": source, "projectId": project_id}
                    )
            decision = {
                "label": "Project",
                "observed": item.name,
                "decision": "reused" if reuse else "created",
                "projectId": project_id,
                "threshold": threshold,
                "score": best["cosine"] if best else 0.0,
                "compared": compared,
                "addedSources": added,
            }
            call.output(decision)
            with stage("neo4j.entity_resolution") as entity:
                entity.input({"label": "Project", "name": item.name})
                entity.output(decision)
    params["projects"] = list(writes.values())
    params["projectSkills"] = [
        {
            "projectId": ids[r.project_ref],
            "skillId": refs["Skill"][r.skill_ref],
            "primary": r.is_primary,
        }
        for r in profile.project_skills
    ]
