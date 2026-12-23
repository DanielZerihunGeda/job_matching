"""Resolve candidate-owned experience inside a single projection transaction."""

from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from job_matching.schemas.profile import CandidateRole, ParsedProfile
from job_matching.services.graph_resolution import Node
from job_matching.services.normalization import normalize_text, role_title_key
from job_matching.tracing import stage

READ_PERIODS = """CYPHER 25
MATCH (:Candidate {candidateId:$owner})-[p:HAS_EXPERIENCE_IN]->(r:Role)
RETURN r.roleId AS role,p{.organizationId,.from,.to,.seniority,.engagementType,.isCurrent,
       edge:elementId(p)} AS period"""

# Neo4j reports cosine as (1 + cosine) / 2; the threshold is a raw cosine.
FIND_PROJECTS = """CYPHER 25
MATCH (p:Project {projectId:$id})
RETURN p.projectId AS id,p.name AS name,1.0 AS cosine
UNION ALL
CALL db.index.vector.queryNodes('project_embedding_vector_idx',$limit,$embedding) YIELD node
WHERE node.embeddingModel=$model AND node.projectId<>$id
RETURN node.projectId AS id,node.name AS name,
       2*vector.similarity.cosine(node.embedding,$embedding)-1 AS cosine"""

FIND_PROJECT_BY_NAME = """CYPHER 25
MATCH (p:Project {projectId:$id}) RETURN p.projectId AS id,p.name AS name,1.0 AS cosine"""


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
    organization_id: str | None,
    obsolete: list[str],
) -> None:
    row = {
        "organizationId": organization_id,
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


async def resolve_periods(context: ProjectionContext) -> None:
    """Attach this Candidate's stretches to shared Roles, one Organization at a time."""
    profile, refs, params = context.profile, context.refs, context.params
    result = await context.tx.run(
        READ_PERIODS, owner=str(profile.candidate.candidate_id)
    )
    held: dict[tuple[str, str | None], list[Node]] = {}
    async for record in result:
        period = dict(record["period"])
        for field in ("from", "to"):
            if period[field] is not None:
                period[field] = period[field].to_native()
        held.setdefault((record["role"], period["organizationId"]), []).append(period)
    organizations = {
        r.role_ref: refs["Organization"][r.organization_ref]
        for r in profile.role_organizations
    }
    for item in profile.roles:
        role_id, org = refs["Role"][item.local_id], organizations.get(item.local_id)
        level = role_title_key(item.title)[1]
        for period in profile.candidate_roles:
            if period.role_ref == item.local_id:
                _merge_period(
                    held.setdefault((role_id, org), []),
                    period,
                    level,
                    role_id,
                    org,
                    params["obsolete"],
                )
    for (role_id, _), periods in held.items():
        for period in periods:
            if period.pop("dirty", False):
                edge = period.pop("edge", None)
                params["periods"].append(
                    {"roleId": role_id, "edge": edge, "props": period}
                )
    params["roleOrganizations"] = [
        {"roleId": refs["Role"][ref], "organizationId": org}
        for ref, org in organizations.items()
    ]
    params["roleSkills"] = [
        {"roleId": refs["Role"][r.role_ref], "skillId": refs["Skill"][r.skill_ref]}
        for r in profile.role_skills
    ]


def _cosine(left: list[float], right: list[float]) -> float:
    from math import hypot, sumprod

    scale = hypot(*left) * hypot(*right)
    return min(1.0, sumprod(left, right) / scale) if scale else 0.0


async def resolve_projects(
    context: ProjectionContext, threshold: float, limit: int
) -> None:
    """Reuse a shared capability by name, then by meaning, or create it."""
    from job_matching.services.embeddings import project_embedding_text

    profile, refs, params = context.profile, context.refs, context.params
    created: dict[str, Node] = {}
    ids: dict[str, str] = {}
    for item in profile.projects:
        own_id = str(uuid5(NAMESPACE_URL, "Project:" + normalize_text(item.name)))
        with stage("neo4j.project_resolution") as call:
            call.input(
                {
                    "name": item.name,
                    "text": project_embedding_text(profile, item.local_id),
                    "threshold": threshold,
                }
            )
            result = await context.tx.run(
                FIND_PROJECTS if item.embedding else FIND_PROJECT_BY_NAME,
                id=own_id,
                embedding=item.embedding,
                model=item.embedding_model,
                limit=limit,
            )
            compared = [dict(record) async for record in result]
            # The index does not hold projects created earlier in this CV.
            for node_id, node in created.items():
                if node_id == own_id:
                    cosine = 1.0
                elif item.embedding and node["embeddingModel"] == item.embedding_model:
                    cosine = _cosine(item.embedding, node["embedding"])
                else:
                    continue
                compared.append({"id": node_id, "name": node["name"], "cosine": cosine})
            same_name = any(row["id"] == own_id for row in compared)
            best = min(
                compared, key=lambda row: (-row["cosine"], row["id"]), default=None
            )
            if same_name:
                project_id, method = own_id, "name"
            elif best and best["cosine"] >= threshold:
                project_id, method = best["id"], "cosine"
            else:
                project_id, method = own_id, "created"
                created[own_id] = {
                    "projectId": own_id,
                    "name": item.name,
                    "description": item.description,
                    "embedding": item.embedding,
                    "embeddingModel": item.embedding_model,
                }
            ids[item.local_id] = project_id
            call.output(
                {
                    "label": "Project",
                    "observed": item.name,
                    "decision": "created" if method == "created" else "reused",
                    "method": method,
                    "projectId": project_id,
                    "threshold": threshold,
                    "score": best["cosine"] if best else 0.0,
                    "compared": compared,
                    "roles": [
                        refs["Role"][r.role_ref]
                        for r in profile.role_projects
                        if r.project_ref == item.local_id
                    ],
                }
            )
    params["projects"] = list(created.values())
    params["candidateProjects"] = sorted(set(ids.values()))
    params["roleProjects"] = [
        {"roleId": refs["Role"][r.role_ref], "projectId": ids[r.project_ref]}
        for r in profile.role_projects
    ]
    params["projectSkills"] = [
        {"projectId": ids[r.project_ref], "skillId": refs["Skill"][r.skill_ref]}
        for r in profile.project_skills
    ]
