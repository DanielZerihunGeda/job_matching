"""Compare one ParsedProfile with one expected answer, one fact at a time.

Every check is pass or fail. Names are compared with a local key, not with the
production normalizer, which would hide its own mistakes: it reads C, C++ and C#
as the same word.

"A|B" in an expected answer accepts either spelling.
"""

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from job_matching.schemas.profile import ParsedProfile

LEVELS = set(
    "intern junior jr jnr mid senior sr snr lead staff principal i ii iii".split()
)


@dataclass(frozen=True)
class Check:
    field: str
    item: str
    expected: Any
    actual: Any
    passed: bool


@dataclass
class Job:
    """Every role entry with one title at one employer."""

    titles: list[str]
    names: set[str]
    organization: Any
    periods: list[Any] = field(default_factory=list)
    projects: list["Work"] = field(default_factory=list)


@dataclass
class Work:
    name: str
    text: str
    skills: list[Any]


def key(name: str | None) -> str:
    text = unicodedata.normalize("NFKC", name or "").casefold()
    text = text.replace("+", " plus ").replace("#", " sharp ")
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


def title_key(title: str) -> str:
    return " ".join(w for w in key(title).split() if w not in LEVELS) or key(title)


def org_key(name: str) -> str:
    return re.sub(r" (plc|ltd|inc|llc|gmbh)$", "", key(name))


def accepted(label: str | None, by=key) -> set[str]:
    return {by(name) for name in label.split("|")} if label else set()


def first(label: str | None) -> str | None:
    return label and label.split("|")[0]


def known(item: Any, by=key) -> set[str]:
    return {by(name) for name in (item.name, *item.aliases)}


def find(label: str, items: list[Any]) -> Any | None:
    """Prefer an item's own name, so a shared alias cannot steal the match."""
    wanted = accepted(label)
    own = (item for item in items if key(item.name) in wanted)
    return next(own, None) or next((i for i in items if known(i) & wanted), None)


def in_text(name: str, text: str) -> bool:
    """Whether a CV mentions a name, even across a line break or a hyphenated one."""
    joined = re.sub(r"-\s*\n\s*", "", text)
    return any(f" {key(name)} " in f" {key(version)} " for version in (text, joined))


def expected_projects(expected: dict) -> list[dict]:
    return [*expected["projects"], *(p for r in expected["roles"] for p in r["projects"])]


def expected_skills(expected: dict) -> list[str]:
    labels = [*expected["skills"], *(s for p in expected_projects(expected) for s in p["skills"])]
    return list({key(first(label)): label for label in reversed(labels)}.values())[::-1]


def read_profile(profile: ParsedProfile) -> tuple[list[Job], list[Work]]:
    """Follow the stored links back into jobs and the projects outside any job."""
    skills = {s.local_id: s for s in profile.skills}
    organizations = {o.local_id: o for o in profile.organizations}
    used = defaultdict(list)
    for link in profile.project_skills:
        used[link.project_ref].append(skills[link.skill_ref])
    works = {
        p.local_id: Work(p.name, f"{p.name}. {p.description or ''}", used[p.local_id])
        for p in profile.projects
    }
    employer = {
        link.role_ref: organizations[link.organization_ref]
        for link in profile.role_organizations
    }
    jobs: dict[tuple, Job] = {}
    owner = {}
    for role in profile.roles:
        org = employer.get(role.local_id)
        group = (title_key(role.title), org and org_key(org.name))
        job = jobs.setdefault(group, Job([], set(), org))
        job.titles.append(role.title)
        job.names |= {title_key(name) for name in (role.title, *role.aliases)}
        owner[role.local_id] = job
    for period in profile.candidate_roles:
        owner[period.role_ref].periods.append(period)
    for link in profile.role_projects:
        owner[link.role_ref].projects.append(works.pop(link.project_ref))
    return list(jobs.values()), list(works.values())


def _same_org(label: str | None, org: Any) -> bool:
    if label is None or org is None:
        return label is None and org is None
    return bool(known(org, org_key) & accepted(label, org_key))


def _starts(value: Any, label: str | None) -> bool:
    if value is None or label is None:
        return value is None and label is None
    return value.isoformat().startswith(label)


def _pair_jobs(expected: list[dict], jobs: list[Job]) -> dict[int, Job]:
    """Closest first, so one wrong field is reported as that field."""
    scored = []
    for i, want in enumerate(expected):
        for j, job in enumerate(jobs):
            org = _same_org(want["organization"], job.organization)
            title = bool(job.names & accepted(want["title"], title_key))
            start = any(
                p["from"] and _starts(q.from_date, p["from"])
                for p in want["periods"]
                for q in job.periods
            )
            named = org and want["organization"] is not None
            score = 3 * named + 2 * title + 2 * start + org
            # A title alone is weak evidence that this is the same job.
            if score >= 3:
                scored.append((-score, i, j))
    pairs: dict[int, Job] = {}
    used = set()
    for _, i, j in sorted(scored):
        if i not in pairs and j not in used:
            pairs[i] = jobs[j]
            used.add(j)
    return pairs


def _pair_works(expected: list[dict], works: list[Work]) -> dict[int, Work]:
    """Largest one-to-one pairing, so one vague project cannot satisfy two labels."""
    owner: dict[int, int] = {}

    def mentions(want: dict, text: str) -> bool:
        return any(word in text.casefold() for word in want["about"])

    def place(i: int, tried: set[int]) -> bool:
        order = sorted(
            range(len(works)), key=lambda j: not mentions(expected[i], works[j].name)
        )
        for j in order:
            if j in tried or not mentions(expected[i], works[j].text):
                continue
            tried.add(j)
            if j not in owner or place(owner[j], tried):
                owner[j] = i
                return True
        return False

    for i in range(len(expected)):
        place(i, set())
    return {i: works[j] for j, i in owner.items()}


def score(expected: dict, text: str, profile: ParsedProfile) -> list[Check]:
    checks: list[Check] = []

    def check(field: str, item: str, want: Any, got: Any, passed: Any) -> None:
        checks.append(Check(field, item, want, got, bool(passed)))

    def none(field: str, item: str, found: list) -> None:
        check(field, item, [], found, not found)

    person, want = profile.candidate, expected["candidate"]
    check("candidate.name", "name", want["name"], person.full_name,
          key(person.full_name) == key(want["name"]))
    check("candidate.email", "email", want["email"], person.email,
          (person.email or "").casefold() == (want["email"] or "").casefold())
    digits = [re.sub(r"\D", "", v or "") for v in (person.phone, want["phone"])]
    check("candidate.phone", "phone", want["phone"], person.phone, digits[0] == digits[1])

    want, place = expected["location"], next(iter(profile.locations), None)
    if want is None or place is None:
        got = place and {"city": place.city, "country": place.country}
        check("location.found", "location", want, got, want is None and place is None)
    else:
        check("location.city", "city", want["city"], place.city,
              key(place.city) in (accepted(want["city"]) or {""}))
        check("location.country", "country", want["country"], place.country,
              key(place.country) in accepted(want["country"]))

    jobs, outside = read_profile(profile)
    pairs = _pair_jobs(expected["roles"], jobs)
    for i, want in enumerate(expected["roles"]):
        label = f"{first(want['title'])} @ {first(want['organization']) or 'no employer'}"
        job = pairs.get(i)
        seen = [f"{j.titles[0]} @ {j.organization.name if j.organization else None}" for j in jobs]
        check("role.found", label, label, job.titles if job else seen, job)
        if job:
            _score_job(check, none, label, want, job)
            _score_works(check, none, label, want["projects"], job.projects)
    none("role.nothing_extra", "roles", [j.titles[0] for j in jobs if j not in pairs.values()])
    _score_works(check, none, "outside any job", expected["projects"], outside)

    banned = expected["not_in_projects"] + [
        name for r in expected["roles"] if r["organization"] for name in r["organization"].split("|")
    ]
    for work in [*outside, *(w for job in jobs for w in job.projects)]:
        none("project.no_client_or_product_names", work.name,
             [word for word in banned if in_text(word, work.text)])

    evidence = {link.skill_ref: link.evidence for link in profile.candidate_skills}
    labels = expected_skills(expected)
    for kind, wanted in (("stated", labels), ("inferred", expected["inferred_skills"])):
        for label in wanted:
            skill = find(label, profile.skills)
            check("skill.found", first(label), label, skill and skill.name, skill)
            if skill:
                got = evidence[skill.local_id]
                check("skill.evidence", first(label), kind, got, got == kind)
                same = [s.name for s in profile.skills if key(s.name) in accepted(label)]
                check("skill.listed_once", first(label), 1, same, len(same) <= 1)
    for label in expected["not_skills"]:
        skill = find(label, profile.skills)
        check("skill.not_claimed", first(label), None, skill and skill.name, not skill)
    allowed = set().union(*(accepted(label) for label in labels))
    none("skill.stated_are_in_the_cv", "skills", [
        s.name for s in profile.skills
        if evidence[s.local_id] == "stated" and not known(s) & allowed
        and not any(in_text(name, text) for name in (s.name, *s.aliases))
    ])

    level = {link.language_ref: link.proficiency for link in profile.candidate_languages}
    matched = []
    for want in expected["languages"]:
        language = find(want["name"], profile.languages)
        matched.append(language)
        name = first(want["name"])
        check("language.found", name, name, language and language.name, language)
        if language:
            got = level[language.local_id]
            check("language.proficiency", name, want["proficiency"], got, got == want["proficiency"])
    none("language.nothing_extra", "languages", [x.name for x in profile.languages if x not in matched])

    left = list(profile.certifications)
    for want in expected["certifications"]:
        named = [c for c in left if known(c) & accepted(want["name"])]
        exact = [c for c in named if key(c.issuer) in (accepted(want["issuer"]) or {""})]
        match = next(iter(exact or named), None)
        name = f"{first(want['name'])} ({first(want['issuer']) or 'no issuer'})"
        check("certification.found", name, first(want["name"]), match and match.name, match)
        if match:
            left.remove(match)
            check("certification.issuer", name, first(want["issuer"]), match.issuer, exact)
    none("certification.nothing_extra", "certifications", [c.name for c in left])
    return checks


def _score_job(check, none, label: str, want: dict, job: Job) -> None:
    check("role.title", label, want["title"], job.titles,
          job.names & accepted(want["title"], title_key))
    none("role.title_has_no_level", label,
         [t for t in job.titles if LEVELS & set(key(t).split())])
    got = job.organization and job.organization.name
    check("role.organization", label, want["organization"], got,
          _same_org(want["organization"], job.organization))
    left = list(job.periods)
    for period in want["periods"]:
        item = f"{label}, from {period['from'] or 'no date'}"
        match = next((p for p in left if _starts(p.from_date, period["from"])), None)
        check("period.found", item, period["from"], [str(p.from_date) for p in job.periods], match)
        if match is None:
            continue
        left.remove(match)
        check("period.to", item, period["to"], match.to_date and str(match.to_date),
              _starts(match.to_date, period["to"]))
        for name in ("is_current", "engagement_type", "seniority"):
            got = getattr(match, name)
            check(f"period.{name}", item, period[name], got, got == period[name])
    none("period.nothing_extra", label, [str(p.from_date) for p in left])


def _score_works(check, none, label: str, expected: list[dict], works: list[Work]) -> None:
    pairs = _pair_works(expected, works)
    for i, want in enumerate(expected):
        item, work = f"{label}: {want['name']}", pairs.get(i)
        check("project.found", item, want["name"], work.name if work else [w.name for w in works], work)
        for skill in want["skills"] if work else []:
            names = [s.name for s in work.skills]
            check("project.skill", f"{item} uses {first(skill)}", first(skill), names,
                  find(skill, work.skills))
    none("project.nothing_extra", label, [w.name for w in works if w not in pairs.values()])
