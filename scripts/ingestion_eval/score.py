"""Score each ingestion stage separately, one fact at a time.

parse    the model's answer, after production validation, against the labels
flatten  nothing in that answer is lost on the way to ParsedProfile
resolve  the right entities of different CVs become one node

Names are compared with a local key. Reusing the production normalizer would hide
its own mistakes, such as reading C, C++ and C# as one skill.
"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from job_matching.schemas.extraction import CVExtraction, CVProject, CVSkill
from job_matching.schemas.profile import ParsedProfile
from job_matching.services.aliases import get_default_alias_resolver
from job_matching.services.graph_resolution import SharedResolution
from job_matching.services.normalization import (
    normalize_text,
    organization_key,
    role_title_key,
)

from .resumes import Job, Pair, Resume, Work

STAGES = ("parse", "flatten", "resolve")


@dataclass(frozen=True)
class Check:
    stage: str
    field: str
    item: str
    ok: bool
    detail: str = ""


def key(name: str) -> str:
    return normalize_text(name.replace("+", " plus ").replace("#", " sharp "))


def org_key(name: str) -> str:
    return organization_key(name)[0]


def title_key(name: str) -> str:
    return role_title_key(name)[0]


def first(label: str) -> str:
    return label.split("|")[0]


def names(label: str | None, by=key) -> set[str]:
    return {by(name) for name in label.split("|")} if label else set()


def _known(item: Any, by=key) -> set[str]:
    return {by(getattr(item, "title", None) or item.name), *map(by, item.aliases)}


def _find(label: str, items: Iterable[Any], by=key) -> Any | None:
    """Prefer the item's own name, so that a shared alias cannot steal a match."""
    items, wanted = list(items), names(label, by)
    for item in items:
        if by(getattr(item, "title", None) or item.name) in wanted:
            return item
    return next((item for item in items if _known(item, by) & wanted), None)


def skills_of(cv: CVExtraction) -> list[CVSkill]:
    projects = [*cv.projects, *(p for role in cv.roles for p in role.projects)]
    return [
        *cv.skills,
        *(s for role in cv.roles for s in role.skills),
        *(s for project in projects for s in project.skills),
    ]


def expected_skills(resume: Resume) -> list[str]:
    works = [*resume.work, *(w for job in resume.jobs for w in job.work)]
    labels = [
        *resume.skills,
        *(s for job in resume.jobs for s in job.skills),
        *(s for work in works for s in work.skills),
    ]
    unique: dict[str, str] = {}
    for label in labels:
        unique.setdefault(key(first(label)), label)
    return list(unique.values())


@dataclass
class Held:
    """All entries for one title at one employer, as the graph would see them."""

    title: str
    org: Any
    roles: list[Any]

    @property
    def periods(self):
        return [(p, role) for role in self.roles for p in role.periods]

    @property
    def projects(self):
        return [p for role in self.roles for p in role.projects]


def _held(cv: CVExtraction) -> list[Held]:
    groups: dict[tuple[str, str | None], Held] = {}
    for role in cv.roles:
        org = role.organization
        group = groups.setdefault(
            (title_key(role.title), org_key(org.name) if org else None),
            Held(role.title, org, []),
        )
        group.roles.append(role)
    return list(groups.values())


def _org_ok(job: Job, org: Any) -> bool:
    if job.organization is None or org is None:
        return job.organization is None and org is None
    return bool(_known(org, org_key) & names(job.organization, org_key))


def _title_ok(job: Job, held: Held) -> bool:
    wanted = names(job.title, title_key)
    return any(_known(role, title_key) & wanted for role in held.roles)


def _starts(value: date | None, label: str) -> bool:
    return value is not None and value.isoformat().startswith(label)


def _pair_jobs(jobs: tuple[Job, ...], held: list[Held]) -> dict[int, Held]:
    """Closest entry first, so one wrong field is reported as that field."""
    scored = []
    for i, job in enumerate(jobs):
        for j, group in enumerate(held):
            shared = sum(
                any(_starts(p.from_date, want.start) for p, _ in group.periods)
                for want in job.periods
            )
            org = _org_ok(job, group.org)
            named = org and job.organization is not None
            score = 3 * named + 2 * _title_ok(job, group) + 2 * bool(shared) + org
            # A title alone is weak evidence that this is the same job.
            if score >= 3:
                scored.append((-score, i, j))
    pairs: dict[int, Held] = {}
    used = set()
    for _, i, j in sorted(scored):
        if i not in pairs and j not in used:
            pairs[i] = held[j]
            used.add(j)
    return pairs


def _mentions(work: Work, project: CVProject) -> bool:
    text = f"{project.name} {project.description or ''}".casefold()
    return any(word in text for word in work.words)


def _pair_work(
    works: tuple[Work, ...], projects: list[CVProject]
) -> dict[int, CVProject]:
    """Largest one-to-one pairing, so one folded Project cannot satisfy two labels."""
    owner: dict[int, int] = {}

    def place(i: int, tried: set[int]) -> bool:
        # A match on the name is better evidence than one on the description.
        order = sorted(
            range(len(projects)),
            key=lambda j: (
                not any(w in projects[j].name.casefold() for w in works[i].words)
            ),
        )
        for j in order:
            if j in tried or not _mentions(works[i], projects[j]):
                continue
            tried.add(j)
            if j not in owner or place(owner[j], tried):
                owner[j] = i
                return True
        return False

    for i in range(len(works)):
        place(i, set())
    return {i: projects[j] for j, i in owner.items()}


def _in_text(name: str, text: str) -> bool:
    pattern = r"(?<![\w+#])" + re.escape(name.casefold()) + r"(?![\w+#])"
    if re.search(pattern, text.casefold()):
        return True
    loose = key(name)
    return bool(loose) and f" {loose} " in f" {key(text)} "


def score_parse(resume: Resume, cv: CVExtraction) -> list[Check]:
    checks: list[Check] = []

    def check(field: str, item: str, ok: bool, detail: object = "") -> None:
        checks.append(
            Check("parse", field, item, bool(ok), "" if ok else f"got {detail}")
        )

    def extras(field: str, found: list[str]) -> None:
        check(field, "nothing extra", not found, found)

    person = cv.candidate
    check(
        "candidate.name",
        resume.name,
        key(person.full_name) == key(resume.name),
        person.full_name,
    )
    check(
        "candidate.email",
        str(resume.email),
        (person.email or "").casefold() == (resume.email or "").casefold(),
        person.email,
    )
    check(
        "candidate.phone",
        str(resume.phone),
        re.sub(r"\D", "", person.phone or "") == re.sub(r"\D", "", resume.phone or ""),
        person.phone,
    )

    place = (cv.location.city, cv.location.country) if cv.location else None
    if resume.location is None or place is None:
        check("location", str(resume.location), place == resume.location, place)
    else:
        city, country = resume.location
        check("location.city", str(city), {key(place[0] or "")} <= names(city), place)
        check("location.country", country, key(place[1]) in names(country), place)

    held = _held(cv)
    pairs = _pair_jobs(resume.jobs, held)
    for i, job in enumerate(resume.jobs):
        item = f"{first(job.title)} @ {first(job.organization or 'no employer')}"
        group = pairs.get(i)
        check("role.found", item, group is not None, "no such job")
        if group is None:
            continue
        check("role.title", item, _title_ok(job, group), group.title)
        leveled = [r.title for r in group.roles if role_title_key(r.title)[1]]
        check("role.title_without_level", item, not leveled, leveled)
        check(
            "role.organization",
            item,
            _org_ok(job, group.org),
            group.org and group.org.name,
        )
        left = list(group.periods)
        for want in job.periods:
            when = f"{item} from {want.start}"
            match = next((p for p in left if _starts(p[0].from_date, want.start)), None)
            check(
                "period.from",
                when,
                match is not None,
                [str(p.from_date) for p, _ in left],
            )
            if match is None:
                continue
            left.remove(match)
            period, role = match
            ended = (
                period.is_current and period.to_date is None
                if want.end is None
                else _starts(period.to_date, want.end) and not period.is_current
            )
            check(
                "period.to",
                f"{when} to {want.end or 'now'}",
                ended,
                f"{period.to_date}, current={period.is_current}",
            )
            check(
                "period.engagement",
                f"{when}: {want.engagement}",
                period.engagement_type == want.engagement,
                period.engagement_type,
            )
            # Projection falls back to a level left in the title, so accept it here.
            level = period.seniority or role_title_key(role.title)[1]
            check(
                "period.seniority",
                f"{when}: {want.seniority}",
                level == want.seniority,
                level,
            )
        extras("period.extra", [f"{item} {p.from_date}" for p, _ in left])

        works = _pair_work(job.work, group.projects)
        for n, work in enumerate(job.work):
            _score_work(
                check, resume, cv, f"{item}: {work.name}", work, works.get(n), group
            )
        if job.exact:
            spare = [p.name for p in group.projects if p not in works.values()]
            extras("project.extra", spare)
    extras(
        "role.extra",
        [
            f"{g.title} @ {g.org.name if g.org else None}"
            for g in held
            if g not in pairs.values()
        ],
    )

    works = _pair_work(resume.work, cv.projects)
    for n, work in enumerate(resume.work):
        _score_work(check, resume, cv, work.name, work, works.get(n), None)
    extras("project.extra", [p.name for p in cv.projects if p not in works.values()])

    banned = [
        *resume.leaks,
        *(n for job in resume.jobs for n in (job.organization or "").split("|") if n),
    ]
    for project in [*cv.projects, *(p for g in held for p in g.projects)]:
        text = f"{project.name}. {project.description or ''}"
        leaked = [word for word in banned if _in_text(word, text)]
        check("project.reusable_wording", project.name, not leaked, leaked)

    found = skills_of(cv)
    expected = expected_skills(resume)
    for label in expected:
        match = _find(label, found)
        check("skill.found", first(label), match is not None, "missing")
        if match is not None:
            stated = any(
                s.evidence == "stated" for s in found if _known(s) & names(label)
            )
            check("skill.evidence", first(label), stated, "inferred")
    for label in resume.not_skills:
        check(
            "skill.absent",
            first(label),
            _find(label, found) is None,
            "claimed as a skill",
        )
    allowed = set().union(*(names(label) for label in expected))
    unsupported = {
        s.name
        for s in found
        if s.evidence == "stated"
        and not _known(s) & allowed
        and not any(_in_text(n, resume.text) for n in (s.name, *s.aliases))
    }
    extras("skill.stated_but_not_in_text", sorted(unsupported))

    for label, proficiency in resume.languages:
        match = _find(label, cv.languages)
        check("language.found", first(label), match is not None, "missing")
        if match is not None:
            check(
                "language.proficiency",
                f"{first(label)}: {proficiency}",
                match.proficiency == proficiency,
                match.proficiency,
            )
    known = [_find(label, cv.languages) for label, _ in resume.languages]
    # Mentioning a language outside a languages section is not labelled either way.
    if resume.languages:
        extras("language.extra", [x.name for x in cv.languages if x not in known])

    left_certs = list(cv.certifications)
    for label, issuer in resume.certifications:
        named = [c for c in left_certs if _known(c) & names(label)]
        exact = [
            c
            for c in named
            if names(c.issuer) <= names(issuer) and bool(c.issuer) == bool(issuer)
        ]
        match = next(iter(exact or named), None)
        item = f"{first(label)} ({first(issuer) if issuer else 'no issuer'})"
        check("certification.found", item, match is not None, "missing")
        if match is not None:
            left_certs.remove(match)
            check("certification.issuer", item, bool(exact), match.issuer)
    extras("certification.extra", [c.name for c in left_certs])
    return checks


def _score_work(
    check,
    resume: Resume,
    cv: CVExtraction,
    item: str,
    work: Work,
    project: CVProject | None,
    group: Held | None,
) -> None:
    detail = "missing"
    if project is None:
        near = group.projects if group else cv.projects
        if folded := [p.name for p in near if _mentions(work, p)]:
            detail = f"folded into {folded[0]!r}"
        else:
            every = [*cv.projects, *(p for r in cv.roles for p in r.projects)]
            if moved := [p.name for p in every if _mentions(work, p)]:
                detail = f"filed under another job or section: {moved[0]!r}"
    check("project.found", item, project is not None, detail)
    if project is not None:
        for label in work.skills:
            check(
                "project.skill",
                f"{item} uses {first(label)}",
                _find(label, project.skills) is not None,
                [s.name for s in project.skills],
            )


def score_flatten(cv: CVExtraction, profile: ParsedProfile) -> list[Check]:
    """Compare what validation accepted with what will be stored."""

    def lost(before: Iterable[str], after: Iterable[str], by=key) -> list[str]:
        remaining = {by(name) for name in after}
        return sorted({name for name in before if by(name) not in remaining})

    projects = [*cv.projects, *(p for role in cv.roles for p in role.projects)]
    losses = {
        "skill": lost(
            (s.name for s in skills_of(cv)), (s.name for s in profile.skills)
        ),
        "organization": lost(
            (r.organization.name for r in cv.roles if r.organization),
            (o.name for o in profile.organizations),
        ),
    }
    checks = [
        Check(
            "flatten", f"{field}.kept", "all", not gone, f"lost {gone}" if gone else ""
        )
        for field, gone in losses.items()
    ]
    for field, before, after in (
        ("role", len(cv.roles), len(profile.roles)),
        ("period", sum(len(r.periods) for r in cv.roles), len(profile.candidate_roles)),
        ("project", len(projects), len(profile.projects)),
        ("language", len(cv.languages), len(profile.languages)),
        ("certification", len(cv.certifications), len(profile.certifications)),
    ):
        ok = before == after
        checks.append(
            Check(
                "flatten",
                f"{field}.kept",
                "count",
                ok,
                "" if ok else f"{before} -> {after}",
            )
        )
    return checks


_COLLECTIONS = {
    "Role": "roles",
    "Organization": "organizations",
    "Location": "locations",
    "Skill": "skills",
    "Language": "languages",
    "Certification": "certifications",
}


async def resolve(profiles: dict[str, ParsedProfile], threshold: float):
    """Run production resolution in CV order, with a dict in place of Neo4j."""
    shared = SharedResolution(get_default_alias_resolver(), threshold)
    graph: dict[str, dict[str, dict]] = {label: {} for label in _COLLECTIONS}
    placed: dict[str, list[tuple[str, Any, str]]] = {
        label: [] for label in _COLLECTIONS
    }
    for cv_id, profile in profiles.items():
        for label, collection in _COLLECTIONS.items():
            nodes = graph[label]

            async def pages(nodes=nodes):
                yield nodes

            for item in getattr(profile, collection):
                node, _ = await shared.resolve(item, pages)
                node_id = node[label.lower() + "Id"]
                nodes[node_id] = node
                placed[label].append((cv_id, item, node_id))
    return placed


def _observed(label: str, item: Any) -> str:
    if label == "Location":
        return item.city or item.country
    return item.title if label == "Role" else item.name


def score_resolve(pairs: list[Pair], placed) -> list[tuple[set[str], Check]]:
    results = []
    for pair in pairs:
        by = {"Role": title_key, "Organization": org_key}.get(pair.label, key)
        ends = []
        for cv_id, wanted in (pair.left, pair.right):
            label, _, issuer = wanted.partition("@")
            ends.append(
                next(
                    (
                        node_id
                        for owner, item, node_id in placed[pair.label]
                        if owner == cv_id
                        and by(_observed(pair.label, item)) in names(label, by)
                        and (not issuer or key(item.issuer or "") == key(issuer))
                    ),
                    None,
                )
            )
        # An entity that never arrived is already reported by an earlier stage.
        if None in ends:
            continue
        ok = (ends[0] == ends[1]) == pair.same
        relation = "same node as" if pair.same else "separate from"
        item = f"{first(pair.left[1])} {relation} {first(pair.right[1])}"
        detail = "" if ok else ("split" if pair.same else "merged")
        field = f"{pair.label.lower()}.{'merged' if pair.same else 'kept_apart'}"
        results.append(
            ({pair.left[0], pair.right[0]}, Check("resolve", field, item, ok, detail))
        )
    return results


def collisions(placed) -> list[str]:
    """Differently named entities sharing one node, for a person to look over."""
    lines = []
    for label, rows in placed.items():
        by = {"Role": title_key, "Organization": org_key}.get(label, key)
        merged: dict[str, dict[str, str]] = {}
        for _, item, node_id in rows:
            name = _observed(label, item)
            merged.setdefault(node_id, {}).setdefault(by(name), name)
        lines += [
            f"{label}: " + " = ".join(found.values())
            for found in merged.values()
            if len(found) > 1
        ]
    return lines


def ideal(resume: Resume, schema_version: str) -> dict:
    """The answer a perfect model would give, used to test everything after it."""

    def day(value: str | None, last: bool = False) -> str | None:
        if value is None:
            return None
        if len(value) == 4:
            return value + ("-12-31" if last else "-01-01")
        return value + "-01"

    def skill(label: str) -> dict:
        return {"name": first(label)}

    def project(work: Work) -> dict:
        return {"name": work.name, "skills": [skill(s) for s in work.skills]}

    return {
        "schema_version": schema_version,
        "candidate": {
            "full_name": resume.name,
            "email": resume.email,
            "phone": resume.phone,
        },
        "location": resume.location
        and {
            "city": resume.location[0] and first(resume.location[0]),
            "country": resume.location[1],
        },
        "roles": [
            {
                "title": first(job.title),
                "organization": job.organization and {"name": first(job.organization)},
                "periods": [
                    {
                        "from": day(p.start),
                        "to": day(p.end, last=True),
                        "is_current": p.end is None,
                        "engagement_type": p.engagement,
                        "seniority": p.seniority,
                    }
                    for p in job.periods
                ],
                "skills": [skill(s) for s in job.skills],
                "projects": [project(w) for w in job.work],
            }
            for job in resume.jobs
        ],
        "projects": [project(w) for w in resume.work],
        "skills": [skill(s) for s in resume.skills],
        "languages": [
            {"name": first(name), "proficiency": level}
            for name, level in resume.languages
        ],
        "certifications": [
            {"name": first(name), "issuer": issuer and first(issuer)}
            for name, issuer in resume.certifications
        ],
    }


def candidate_id(resume: Resume):
    return uuid5(NAMESPACE_URL, "ingestion-eval:" + (resume.person or resume.id))


def report(results: dict[str, list[Check]]) -> bool:
    """Print rates per field, then every CV's earliest broken stage."""
    totals: Counter = Counter()
    passed: Counter = Counter()
    for checks in results.values():
        for c in checks:
            totals[c.stage, c.field] += 1
            passed[c.stage, c.field] += c.ok
    print(f"{'stage':8} {'check':32} {'pass':>9}")
    order = sorted(totals, key=lambda k: STAGES.index(k[0]))
    for previous, current in pairwise([None, *order]):
        if previous and previous[0] != current[0]:
            print()
        flag = "" if passed[current] == totals[current] else "  <-"
        rate = f"{passed[current]}/{totals[current]}"
        print(f"{current[0]:8} {current[1]:32} {rate:>9}{flag}")
    print("\nFirst broken stage per CV")
    clean = True
    for name, checks in results.items():
        failed = [c for c in checks if not c.ok]
        stage = min((STAGES.index(c.stage) for c in failed), default=None)
        print(f"  {name:40} {'ok' if stage is None else STAGES[stage]}")
        for c in failed:
            clean = False
            print(f"      {c.stage}/{c.field}: {c.item}: {c.detail}")
    return clean
