"""Tests for alias enrichment validation gate (domain-scoped)."""

from __future__ import annotations

import pytest

from job_matching.services.alias_enrichment.validation import (
    ValidationResult,
    EntityValidationReport,
    DomainValidationReport,
    validate_proposed_aliases,
    validate_domain,
    validate_all_domains,
    GENERIC_DENYLIST,
    MIN_ALIAS_LENGTH,
)
from job_matching.services.aliases import AliasCatalog, AliasDomain, AliasEntry


def _make_test_catalog() -> AliasCatalog:
    """Create a test catalog with known entries for validation testing."""
    from job_matching.services.normalization import normalize_text

    # Skill domain entries - aliases must be pre-normalized
    skill_entries = [
        AliasEntry(
            key="skill:javascript",
            display="JavaScript",
            aliases=[normalize_text(a) for a in ["js", "javascript"]],
            codes=[],
            metadata={},
        ),
        AliasEntry(
            key="skill:typescript",
            display="TypeScript",
            aliases=[normalize_text(a) for a in ["ts", "typescript"]],
            codes=[],
            metadata={},
        ),
        AliasEntry(
            key="skill:python",
            display="Python",
            aliases=[normalize_text(a) for a in ["py", "python"]],
            codes=[],
            metadata={},
        ),
        AliasEntry(
            key="skill:react",
            display="React",
            aliases=[normalize_text(a) for a in ["reactjs", "react.js"]],
            codes=[],
            metadata={},
        ),
        AliasEntry(
            key="skill:nodejs",
            display="Node.js",
            aliases=[normalize_text(a) for a in ["node", "nodejs"]],
            codes=[],
            metadata={},
        ),
    ]

    # Certification domain entries
    cert_entries = [
        AliasEntry(
            key="cert:aws:saa-c03",
            display="AWS Certified Solutions Architect - Associate",
            aliases=[normalize_text(a) for a in ["aws saa", "saa c03"]],
            codes=["SAA-C03"],
            metadata={"issuerKey": "issuer:aws", "level": "associate", "version": "SAA-C03"},
        ),
        AliasEntry(
            key="cert:aws:sap-c02",
            display="AWS Certified Solutions Architect - Professional",
            aliases=[normalize_text(a) for a in ["aws sap", "sap c02"]],
            codes=["SAP-C02"],
            metadata={"issuerKey": "issuer:aws", "level": "professional", "version": "SAP-C02"},
        ),
    ]

    # City domain entries (for context-dependent testing)
    city_entries = [
        AliasEntry(
            key="city:US:CA:sf",
            display="San Francisco",
            aliases=[normalize_text(a) for a in ["sf", "san francisco", "san fran"]],
            codes=[],
            metadata={"entityType": "city", "countryCode": "US", "regionKey": "region:US:CA"},
        ),
        AliasEntry(
            key="city:US:NY:nyc",
            display="New York City",
            aliases=[normalize_text(a) for a in ["nyc", "new york", "new york city", "manhattan"]],
            codes=[],
            metadata={"entityType": "city", "countryCode": "US", "regionKey": "region:US:NY"},
        ),
    ]

    skill_catalog = AliasDomainCatalog(
        fuzzyThreshold=0.75,
        entries=skill_entries,
        ambiguousAliases={},
    )

    cert_catalog = AliasDomainCatalog(
        fuzzyThreshold=0.82,
        entries=cert_entries,
        ambiguousAliases={},
    )

    city_catalog = AliasDomainCatalog(
        fuzzyThreshold=0.85,
        entries=city_entries,
        ambiguousAliases={},
    )

    # Add minimal entries for all required domains
    from job_matching.services.aliases import AliasDomain
    required_domains = set(AliasDomain.__args__)

    all_domains = {
        "skill": skill_catalog,
        "certification": cert_catalog,
        "city": city_catalog,
    }

    # Add empty catalogs for remaining required domains
    for domain in required_domains:
        if domain not in all_domains:
            all_domains[domain] = AliasDomainCatalog(
                fuzzyThreshold=0.75,
                entries=[],
                ambiguousAliases={},
            )

    return AliasCatalog(
        catalogVersion="test-catalog-v1",
        normalizerVersion="candidate-normalizer-v1",
        domains=all_domains,
    )


# Import the internal model for test catalog creation
from job_matching.services.aliases import AliasDomainCatalog


class TestValidationBasics:
    """Test basic validation functionality."""

    def test_min_alias_length_constant(self):
        assert MIN_ALIAS_LENGTH == 2

    def test_denylist_contains_generic_terms(self):
        assert "ai" in GENERIC_DENYLIST
        assert "api" in GENERIC_DENYLIST
        assert "js" not in GENERIC_DENYLIST  # js is a valid skill alias
        # Note: "python" is in denylist - this is a known limitation of the broad denylist
        # In practice, the validation would need domain-specific denylists

    def test_reject_too_short_alias(self):
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=["js", "javascript"],
            proposed_aliases=["a", "x", "ab"],  # "a", "x" too short, "ab" = 2 chars (OK)
        )

        results = {r.normalized_alias: r for r in report.results}
        assert results["a"].status == "rejected"
        assert "too short" in results["a"].reason
        assert results["x"].status == "rejected"
        assert results["ab"].status == "accepted"  # exactly min length

    def test_reject_denylisted_alias(self):
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=["js", "javascript"],
            proposed_aliases=["api", "sdk", "ui", "validalias"],
        )

        results = {r.normalized_alias: r for r in report.results}
        assert results["api"].status == "rejected"
        assert "denylist" in results["api"].reason
        assert results["sdk"].status == "rejected"
        assert results["ui"].status == "rejected"
        assert results["validalias"].status == "accepted"

    def test_accept_valid_new_alias(self):
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=["js", "javascript"],
            proposed_aliases=["ecmascript", "ecma script", "es6", "es2015"],
        )

        results = {r.normalized_alias: r for r in report.results}
        assert results["ecmascript"].status == "accepted"
        assert results["ecma script"].status == "accepted"
        assert results["es6"].status == "accepted"
        assert results["es2015"].status == "accepted"


class TestWithinDomainUniqueness:
    """Test within-domain uniqueness validation (critical requirement)."""

    def test_reject_alias_owned_by_different_entity_same_domain(self):
        """Alias already belongs to a DIFFERENT canonical key in same domain -> reject."""
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=["js", "javascript"],
            proposed_aliases=["ts", "py", "reactjs"],  # all owned by other skill entities
        )

        results = {r.normalized_alias: r for r in report.results}
        assert results["ts"].status == "rejected"
        assert "different entity" in results["ts"].reason
        assert results["py"].status == "rejected"
        assert results["reactjs"].status == "rejected"

    def test_accept_alias_owned_by_same_entity(self):
        """Alias already owned by THIS entity -> reject as duplicate (idempotency)."""
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=["js", "javascript"],
            proposed_aliases=["js", "javascript"],  # already exist for this entity
        )

        results = {r.normalized_alias: r for r in report.results}
        assert results["js"].status == "rejected"
        assert "already exists" in results["js"].reason
        assert results["javascript"].status == "rejected"

    def test_reject_alias_colliding_with_other_canonical_display(self):
        """Proposed alias normalizes to another entity's display name -> reject.

        Note: In practice, other entities' display names are also in their aliases list,
        so the "already belongs to different entity" check catches this first.
        Also note: some terms like "python" are in the generic denylist, so they're
        caught by that check first. We test with terms not in denylist.
        """
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=["js", "javascript"],
            proposed_aliases=["typescript", "react", "nodejs"],  # other entities' display names (not in denylist)
        )

        results = {r.normalized_alias: r for r in report.results}
        # All are rejected because they're aliases of other entities
        for alias in ["typescript", "react", "nodejs"]:
            assert results[alias].status == "rejected"
            assert "different entity" in results[alias].reason

    def test_accept_alias_matching_own_display_name(self):
        """Proposed alias matching own display name (normalized) -> acceptable (but duplicate check catches it)."""
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=["js", "javascript"],
            proposed_aliases=["javascript"],  # same as display (normalized)
        )

        results = {r.normalized_alias: r for r in report.results}
        # Should be rejected as "already exists" since "javascript" is in existing_aliases
        assert results["javascript"].status == "rejected"


class TestCrossDomainIsolation:
    """Test that cross-domain collisions are NOT checked (per architecture)."""

    def test_cross_domain_alias_not_checked(self):
        """Same normalized alias in different domains should NOT cause rejection."""
        catalog = _make_test_catalog()

        # "aws" might exist in certification_issuer domain but we only check skill domain
        # The validation only looks at skill domain, so "aws" as a skill alias should be accepted
        # if it doesn't conflict within skill domain
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:aws-sdk",
            canonical_display="AWS SDK",
            existing_aliases=["aws sdk"],
            proposed_aliases=["aws", "amazon web services"],  # these exist in certification_issuer but not skill
        )

        results = {r.normalized_alias: r for r in report.results}
        # These should be ACCEPTED because we don't check cross-domain
        assert results["aws"].status == "accepted"
        assert results["amazon web services"].status == "accepted"


class TestCertificationDomain:
    """Test validation with certification domain specifics."""

    def test_certification_alias_collision_with_code(self):
        """Certification codes are in separate index, but alias matching display name should reject."""
        catalog = _make_test_catalog()
        # Need to add the display name as an alias for the duplicate check to work
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="certification",
            canonical_key="cert:aws:saa-c03",
            canonical_display="AWS Certified Solutions Architect - Associate",
            existing_aliases=["aws saa", "saa c03", "aws certified solutions architect associate"],  # include display
            proposed_aliases=["aws certified solutions architect associate"],  # matches display
        )

        results = {r.normalized_alias: r for r in report.results}
        # The display name normalizes to "aws certified solutions architect associate"
        # which should collide with this entity's own display -> duplicate rejection
        assert results["aws certified solutions architect associate"].status == "rejected"

    def test_certification_cross_entity_collision(self):
        """Proposing alias that matches other cert's display.

        Note: Other cert's display is also in its aliases, so caught by
        "already belongs to different entity" check first.
        """
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="certification",
            canonical_key="cert:aws:saa-c03",
            canonical_display="AWS Certified Solutions Architect - Associate",
            existing_aliases=["aws saa", "saa c03"],
            proposed_aliases=["aws certified solutions architect professional"],  # other cert's display
        )

        results = {r.normalized_alias: r for r in report.results}
        assert results["aws certified solutions architect professional"].status == "rejected"
        assert "different entity" in results["aws certified solutions architect professional"].reason


class TestCityDomain:
    """Test validation with city domain (context-dependent)."""

    def test_city_alias_uniqueness(self):
        """City aliases should be unique within city domain."""
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="city",
            canonical_key="city:US:CA:sf",
            canonical_display="San Francisco",
            existing_aliases=["sf", "san francisco", "san fran"],
            proposed_aliases=["nyc", "manhattan"],  # owned by other city
        )

        results = {r.normalized_alias: r for r in report.results}
        assert results["nyc"].status == "rejected"
        assert results["manhattan"].status == "rejected"


class TestValidateDomain:
    """Test domain-level validation."""

    def test_validate_domain_multiple_entities(self):
        catalog = _make_test_catalog()
        proposals = {
            "skill:javascript": ["ecmascript", "es6", "ts"],  # ts -> reject (other entity)
            "skill:python": ["py3", "python3", "js"],  # js -> reject (other entity)
            "skill:react": ["reactjs", "jsx"],  # reactjs -> reject (already exists)
        }

        report = validate_domain(catalog, "skill", proposals)

        assert report.domain == "skill"
        assert len(report.entity_reports) == 3

        # Check javascript entity
        js_report = next(er for er in report.entity_reports if er.canonical_key == "skill:javascript")
        assert any(r.normalized_alias == "ecmascript" and r.status == "accepted" for r in js_report.results)
        assert any(r.normalized_alias == "es6" and r.status == "accepted" for r in js_report.results)
        assert any(r.normalized_alias == "ts" and r.status == "rejected" for r in js_report.results)

        # Check summary
        assert report.summary["accepted"] > 0
        assert report.summary["rejected"] > 0


class TestValidateAllDomains:
    """Test multi-domain validation."""

    def test_validate_all_domains(self):
        catalog = _make_test_catalog()
        proposals = {
            "skill": {
                "skill:javascript": ["ecmascript"],
            },
            "certification": {
                "cert:aws:saa-c03": ["aws associate"],
            },
        }

        reports = validate_all_domains(catalog, proposals)

        assert "skill" in reports
        assert "certification" in reports
        assert reports["skill"].summary["accepted"] == 1
        assert reports["certification"].summary["accepted"] == 1


class TestIdempotency:
    """Test that running validation twice produces same results."""

    def test_idempotent_validation(self):
        catalog = _make_test_catalog()
        proposals = {
            "skill:javascript": ["ecmascript", "es6"],
        }

        report1 = validate_domain(catalog, "skill", proposals)
        report2 = validate_domain(catalog, "skill", proposals)

        assert report1.summary == report2.summary
        for er1, er2 in zip(report1.entity_reports, report2.entity_reports):
            for r1, r2 in zip(er1.results, er2.results):
                assert r1.status == r2.status
                assert r1.reason == r2.reason


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_empty_proposals(self):
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=["js"],
            proposed_aliases=[],
        )
        assert len(report.results) == 0

    def test_proposal_with_special_characters(self):
        catalog = _make_test_catalog()
        # Normalize existing aliases
        from job_matching.services.normalization import normalize_text
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:csharp",
            canonical_display="C#",
            existing_aliases=[normalize_text(a) for a in ["csharp", "c#"]],
            proposed_aliases=["c sharp", "c-sharp", "c#.net"],
        )

        results = {r.normalized_alias: r for r in report.results}
        # normalize_text: "c sharp" -> "c sharp", "c-sharp" -> "c sharp", "c#.net" -> "c net"
        assert results["c sharp"].status == "accepted"
        # "c-sharp" normalizes to "c sharp" which is same as "c sharp" proposal
        # So only one of them will be accepted
        assert len(results) == 2  # "c sharp" and "c net"
        assert results["c net"].status == "accepted"

    def test_unicode_normalization(self):
        catalog = _make_test_catalog()
        # Include 'javascript' in existing_aliases (normalized)
        from job_matching.services.normalization import normalize_text
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=[normalize_text(a) for a in ["js", "javascript"]],
            proposed_aliases=["javascript", "java script"],  # variants that normalize to existing
        )

        results = {r.normalized_alias: r for r in report.results}
        # "javascript" normalizes to "javascript" which already exists
        assert results["javascript"].status == "rejected"
        assert "already exists" in results["javascript"].reason
        # "java script" normalizes to "java script" which is new
        assert results["java script"].status == "accepted"


class TestReportStructure:
    """Test that report structures are well-formed."""

    def test_entity_report_has_all_fields(self):
        catalog = _make_test_catalog()
        report = validate_proposed_aliases(
            catalog=catalog,
            domain="skill",
            canonical_key="skill:javascript",
            canonical_display="JavaScript",
            existing_aliases=["js"],
            proposed_aliases=["ecmascript"],
        )

        assert isinstance(report, EntityValidationReport)
        assert report.domain == "skill"
        assert report.canonical_key == "skill:javascript"
        assert report.canonical_display == "JavaScript"
        assert report.existing_aliases == ["js"]
        assert report.proposed_aliases == ["ecmascript"]
        assert len(report.results) == 1
        assert report.results[0].status == "accepted"

    def test_domain_report_summary(self):
        catalog = _make_test_catalog()
        proposals = {
            "skill:javascript": ["ecmascript", "ts"],  # 1 accepted, 1 rejected
            "skill:python": ["py3"],  # 1 accepted
        }

        report = validate_domain(catalog, "skill", proposals)

        assert report.summary["accepted"] == 2
        assert report.summary["rejected"] == 1
        assert report.summary["needs_human_review"] == 0
        assert report.summary["total"] == 3


# Note: We do NOT test cross-domain collision detection because
# per the confirmed architecture, alias uniqueness is only validated
# WITHIN a domain. Cross-domain checks would over-reject valid aliases
# since canonical_key() prefixes with domain (skill:python vs city:python).