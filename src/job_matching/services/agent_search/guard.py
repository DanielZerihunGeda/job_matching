"""Conservative lexical subset for reads sent to the read-only MCP server."""

import re

from job_matching.schemas.matching import CriterionKind

from .batches import PATHS

PRIVATE_FIELDS = frozenset(
    "email phone telegramid fullname headline summary credentialid credentialurl".split()
)
_PROCEDURE = "db.index.vector.querynodes"
_FUNCTIONS = frozenset(
    """
abs all any avg ceil coalesce collect count elementid endnode exists floor head labels
last left length max min none nodes range reduce relationships replace reverse right
round single size split sqrt startnode substring sum tail toboolean tofloat tointeger
tolower tostring toupper trim type apoc.text.levenshteinsimilarity
apoc.text.sorensendicesimilarity apoc.text.clean vector.similarity.cosine
""".split()
)
# These keywords can precede a parenthesized expression or graph pattern.
_GROUP = frozenset(
    """
match where with as return distinct in and or xor not when then else by unwind
contains is starts ends optional case
""".split()
)
_FORBIDDEN = frozenset(
    """
create insert merge delete detach nodetach set remove drop alter rename enable
disable grant deny revoke reallocate deallocate start stop terminate enable server
load csv show use explain profile foreach finish transaction transactions execute
admin catalog constraint indexes database databases user users password
privileges roles impersonate union let filter for
""".split()
)
_READ_WORDS = _GROUP | frozenset(
    """
    true false null end order asc desc ascending descending limit skip offset
    call yield all count collect exists shortest path
""".split()
)
_LIST_PREFIX = {"with", "return", "distinct", "in", "then", "else", "unwind", "case"}

_TOKEN = re.compile(
    r"""(?P<skip>\s+|//[^\r\n]*|/\*.*?\*/)"""
    r"""|(?P<string>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")"""
    r"""|\$?[A-Za-z_][A-Za-z_0-9]*|\d+(?:\.\d+)?|[(){}\[\].,:|+*/=<>!%^-]""",
    re.DOTALL,
)


def _tokens(query: str) -> list[str]:
    if re.search(r"[`;]|\\[uU]", query):
        raise ValueError(
            "Use one statement without backticks, semicolons or Unicode escapes"
        )
    tokens = []
    position = 0
    while position < len(query):
        match = _TOKEN.match(query, position)
        if not match or (
            query.startswith("/*", position) and match.lastgroup != "skip"
        ):
            raise ValueError(
                "Use simple Cypher identifiers and close strings and comments"
            )
        if match.lastgroup != "skip":
            tokens.append("''" if match.lastgroup == "string" else match[0])
        position = match.end()
    return tokens


def _constant_score(tokens: list[str], start: int) -> bool:
    # A parameter elsewhere in the query cannot legitimize a literal score.
    # This is a lexical check, not a proof of expression dependencies.
    for word in tokens[start:]:
        if word in {",", "}"}:
            break
        if word.isidentifier() and word not in _FUNCTIONS | {"null", "true", "false"}:
            return False
    return True


def guard_read(query: str) -> set[str]:
    """Return the exact parameter references or explain the refusal to the agent."""
    raw = _tokens(query)
    tokens = [word.lower() for word in raw]
    if tokens[:2] == ["cypher", "25"]:
        tokens = tokens[2:]
        raw = raw[2:]
    if (
        len(tokens) < 3
        or tokens[-2] != "limit"
        or not tokens[-1].isdigit()
        or int(tokens[-1]) > 200
    ):
        raise ValueError("End the query with a literal LIMIT of at most 200")
    if (
        tokens[0] not in {"match", "optional", "with", "unwind", "return", "call"}
        or "return" not in tokens
    ):
        raise ValueError("Start with a read clause and RETURN rows")
    stack: list[tuple[str, str]] = []
    closing = {"(": ")", "[": "]", "{": "}"}
    variables: set[str] = set()
    for i, word in enumerate(tokens):
        prev = tokens[i - 1] if i else ""
        if word in PRIVATE_FIELDS:
            raise ValueError("Remove personal fields from the query")
        if word in _FORBIDDEN or word == "cypher":
            raise ValueError(f"Use read clauses only. Remove {word}")
        following = tokens[i + 1] if i + 1 < len(tokens) else ""
        if word == "score" and following == ":" and _constant_score(tokens, i + 2):
            raise ValueError(
                "Compute evidence scores from the criterion parameters, not constants"
            )
        if word == "score" and prev == "as" and i >= 2 and tokens[i - 2][0].isdigit():
            raise ValueError("Compute scores from the criterion parameters")
        if word.isidentifier():
            # Only allow bare names introduced by a binding, a pattern, or a
            # comprehension. Labels, map keys and property names have delimiters.
            if prev in {"as", "yield", "(", "["} or following == "in":
                if word in _LIST_PREFIX and prev in {"as", "yield", "("}:
                    raise ValueError("Avoid clause keywords as variable names")
                variables.add(word)
            if (
                word not in _READ_WORDS
                and word not in variables
                and prev not in {".", ":"}
                and following not in {":", "(", "."}
                and not (prev == "," and word in {"node", "score"})
            ):
                raise ValueError(f"Unknown clause or unbound variable {word}")
        if word == "[" and (
            prev.startswith("$")
            or prev in {")", "]", "}", "''"}
            or (prev.isidentifier() and (prev not in _LIST_PREFIX or prev in variables))
        ):
            raise ValueError("Use static property names instead of bracket access")
        if word == "*" and prev == ".":
            raise ValueError("Select only named public properties")
        if word == "call" and tokens[i + 1 : i + 2] not in (["("], ["{"]):
            if "".join(tokens[i + 1 : i + 8]) != _PROCEDURE or tokens[
                i + 8 : i + 9
            ] == ["."]:
                raise ValueError(
                    "Only CALL db.index.vector.queryNodes or subqueries are allowed"
                )
        if (
            word in {"embedding", "vector"}
            and prev == "."
            and tokens[i - 4 : i] != ["db", ".", "index", "."]
        ):
            if not stack or stack[-1][1] not in {
                _PROCEDURE,
                "vector.similarity.cosine",
            }:
                raise ValueError("Use embeddings only in vector similarity calls")
        if word in closing:
            name = ""
            if word == "(" and prev.isidentifier():
                start = i - 1
                while start >= 2 and tokens[start - 1] == ".":
                    start -= 2
                name = "".join(tokens[start:i])
                if name not in _GROUP | _FUNCTIONS | {"call", _PROCEDURE}:
                    raise ValueError(f"Function {name} is not allowed")
            stack.append((closing[word], name))
        elif word in closing.values():
            if not stack or stack.pop()[0] != word:
                raise ValueError("Balance all brackets")
    if stack:
        raise ValueError("Close all brackets before the final LIMIT")
    return {word[1:] for word in raw if word.startswith("$")}


def guard_query(query: str, kind: CriterionKind) -> set[str]:
    """Restrict the read subset to direct Candidate facts for this batch."""
    used = guard_read(query)
    if not {"criteria", "candidateIds"} <= used:
        raise ValueError("Use both $criteria and $candidateIds")
    if used - {"criteria", "candidateIds", "wordScore", "embeddingModel"}:
        raise ValueError(
            "Use only $criteria, $candidateIds, $wordScore and $embeddingModel"
        )

    path = PATHS[kind]
    error = f"Use only MATCH (c:Candidate) and {path.pattern} for {path.value}"
    raw = _tokens(query)
    words = [t.lower() for t in raw]
    # A pattern expression or comprehension can traverse edges without MATCH.
    if "".join(raw).count("-") != 2:
        raise ValueError(error)
    # Match the complete sequence of graph reads, including the ownership join.
    # Permit different node/edge identifiers, but no extra hops or comma patterns.
    reads = []
    for i, word in enumerate(words):
        if word == "match":
            end = next(
                (
                    j
                    for j in range(i + 1, len(words))
                    if words[j]
                    in {
                        "where",
                        "optional",
                        "match",
                        "call",
                        "with",
                        "unwind",
                        "return",
                    }
                ),
                len(words),
            )
            reads.append("".join(raw[i + 1 : end]))
    if len(reads) != (3 if kind == "industry" else 2) or reads[0] != "(c:Candidate)":
        raise ValueError(error)
    edge = re.fullmatch(
        rf"\(c\)-\[(\w*):{path.relationship}\]->\((\w+):{path.label}\)", reads[1]
    )
    if not edge:
        raise ValueError(error)
    rel, node = edge.groups()
    owner, prop = path.value.split(".")
    if owner in {"x", "o"} and not rel:
        raise ValueError(error)
    aliases = {"x": rel, "n": node, "p": node}
    if kind == "industry":
        org = re.fullmatch(
            rf"\((\w+):Organization\{{organizationId:{rel}\.organizationId\}}\)",
            reads[2],
        )
        if not org:
            raise ValueError(error)
        aliases["o"] = org[1]

    fields = {("c", "candidateId"), (aliases[owner], prop), ("criterion", "id")}
    if path.aliases:
        fields.add((node, "aliases"))
    if kind == "industry":
        fields.add((rel, "organizationId"))
    if kind == "work":
        fields.update({(node, "name"), (node, "embeddingModel")})

    criterion_field = {"work": "vector", "experience_years": "years"}.get(kind, "terms")
    fields.add(("criterion", criterion_field))
    fields.add(("e", "score"))
    seen = set()
    for i, word in enumerate(raw):
        if word == ".":
            # Qualified function names have already passed the function allowlist.
            if raw[i - 1].lower() in {
                "apoc",
                "text",
                "vector",
                "similarity",
                "db",
                "index",
            } and (raw[i + 2 : i + 3] in (["."], ["("])):
                continue
            pair = (raw[i - 1], raw[i + 1])
            if pair not in fields or (
                pair[1] == "score" and pair[0] in aliases.values()
            ):
                raise ValueError(error)
            seen.add(pair)
        if (
            word == ":"
            and raw[i - 1] not in {"criterionId", "matched", "score", "organizationId"}
            and raw[i + 1]
            not in {"Candidate", path.label, path.relationship, "Organization"}
        ):
            raise ValueError(error)
        if word == "$criteria" and (
            words[i - 1] != "unwind" or words[i + 1 : i + 3] != ["as", "criterion"]
        ):
            raise ValueError("UNWIND $criteria AS criterion")
        if (
            kind == "work"
            and word == "criterion"
            and raw[i + 1] != "."
            and words[i - 1] != "as"
            and raw[i + 1 : i + 3] != [")", "{"]
        ):
            raise ValueError("Never return the criterion or its vector")
    if ("criterion", criterion_field) not in seen:
        raise ValueError(f"Use criterion.{criterion_field} to compare the batch values")
    if (aliases[owner], prop) not in seen:
        raise ValueError(error)
    return used
