#!/usr/bin/env python3
"""Offline LLM-assisted alias enrichment pipeline for alias_catalog.v1.json.

This script:
1. Reads the alias catalog
2. Generates alias candidates via LLM (offline, batched)
3. Validates candidates against within-domain constraints
4. Produces a human-reviewable diff report (markdown/JSON)
5. Does NOT auto-write to catalog - requires human approval

Usage:
    python -m job_matching.services.alias_enrichment.enrichment_job --domain skill --dry-run
    python -m job_matching.services.alias_enrichment.enrichment_job --all-domains --output report.md
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from job_matching.services.aliases import AliasCatalog, AliasDomain, canonical_key
from job_matching.core.config import LLMSettings
from job_matching.services.alias_enrichment.llm_client import (
    AliasCandidateGenerator,
    GenerationResult,
    generate_candidates_all_domains,
    generate_candidates_for_domain,
)
from job_matching.services.alias_enrichment.validation import (
    DomainValidationReport,
    EntityValidationReport,
    ValidationResult,
    validate_all_domains,
    validate_domain,
)


@dataclass
class EnrichmentReport:
    """Complete enrichment run report."""
    catalog_version: str
    normalizer_version: str
    domain_reports: dict[str, DomainValidationReport]
    generation_results: dict[str, list[GenerationResult]]

    def to_json(self) -> str:
        """Serialize to JSON."""
        return json.dumps({
            "catalog_version": self.catalog_version,
            "normalizer_version": self.normalizer_version,
            "domain_reports": {
                domain: {
                    "domain": report.domain,
                    "entity_reports": [
                        {
                            "domain": er.domain,
                            "canonical_key": er.canonical_key,
                            "canonical_display": er.canonical_display,
                            "existing_aliases": er.existing_aliases,
                            "proposed_aliases": er.proposed_aliases,
                            "results": [
                                {
                                    "proposed_alias": r.proposed_alias,
                                    "normalized_alias": r.normalized_alias,
                                    "status": r.status,
                                    "reason": r.reason,
                                    "canonical_key": r.canonical_key,
                                }
                                for r in er.results
                            ],
                        }
                        for er in report.entity_reports
                    ],
                    "summary": report.summary,
                }
                for domain, report in self.domain_reports.items()
            },
            "generation_results": {
                domain: [
                    {
                        "domain": gr.domain,
                        "canonical_key": gr.canonical_key,
                        "canonical_name": gr.canonical_name,
                        "display_name": gr.display_name,
                        "existing_aliases": gr.existing_aliases,
                        "proposed_aliases": gr.proposed_aliases,
                        "error": gr.error,
                    }
                    for gr in results
                ]
                for domain, results in self.generation_results.items()
            },
        }, indent=2, ensure_ascii=False)

    def to_markdown(self) -> str:
        """Render as human-readable markdown diff report."""
        lines: list[str] = []
        lines.append("# Alias Enrichment Report")
        lines.append("")
        lines.append(f"**Catalog Version:** {self.catalog_version}")
        lines.append(f"**Normalizer Version:** {self.normalizer_version}")
        lines.append("")

        total_accepted = 0
        total_rejected = 0
        total_review = 0

        for domain, report in self.domain_reports.items():
            lines.append(f"## Domain: {domain}")
            lines.append("")
            lines.append(f"**Summary:** {report.summary['accepted']} accepted, "
                        f"{report.summary['rejected']} rejected, "
                        f"{report.summary['needs_human_review']} needs review")
            lines.append("")

            total_accepted += report.summary['accepted']
            total_rejected += report.summary['rejected']
            total_review += report.summary['needs_human_review']

            for entity_report in report.entity_reports:
                accepted = [r for r in entity_report.results if r.status == "accepted"]
                rejected = [r for r in entity_report.results if r.status == "rejected"]
                needs_review = [r for r in entity_report.results if r.status == "needs_human_review"]

                if not accepted and not rejected and not needs_review:
                    continue

                lines.append(f"### Entity: `{entity_report.canonical_key}` ({entity_report.canonical_display})")
                lines.append("")
                lines.append(f"**Existing Aliases:** {', '.join(entity_report.existing_aliases) if entity_report.existing_aliases else 'none'}")
                lines.append("")

                if accepted:
                    lines.append("#### ✅ Accepted")
                    lines.append("")
                    for r in accepted:
                        lines.append(f"- `{r.proposed_alias}` → `{r.normalized_alias}`")
                    lines.append("")

                if rejected:
                    lines.append("#### ❌ Rejected")
                    lines.append("")
                    for r in rejected:
                        lines.append(f"- `{r.proposed_alias}` → `{r.normalized_alias}` — *{r.reason}*")
                    lines.append("")

                if needs_review:
                    lines.append("#### ⚠️ Needs Human Review")
                    lines.append("")
                    for r in needs_review:
                        lines.append(f"- `{r.proposed_alias}` → `{r.normalized_alias}` — *{r.reason}*")
                    lines.append("")

        lines.append("---")
        lines.append(f"**Total:** {total_accepted} accepted, {total_rejected} rejected, {total_review} needs review")
        lines.append("")

        # Add generation errors if any
        for domain, results in self.generation_results.items():
            errors = [r for r in results if r.error]
            if errors:
                lines.append(f"## Generation Errors ({domain})")
                lines.append("")
                for r in errors:
                    lines.append(f"- `{r.canonical_key}`: {r.error}")
                lines.append("")

        return "\n".join(lines)


async def run_enrichment(
    catalog_path: Path,
    domain: str | None,
    all_domains: bool,
    limit_per_domain: int | None,
    dry_run: bool,
    output_path: Path | None,
    output_format: str,
) -> EnrichmentReport:
    """Run the full enrichment pipeline."""
    # Load catalog
    catalog = AliasCatalog.load(catalog_path)

    # Determine target domains
    if all_domains:
        target_domains = list(AliasDomain.__args__)
    elif domain:
        target_domains = [domain]
    else:
        target_domains = list(AliasDomain.__args__)  # default to all

    # Initialize LLM generator
    generator = AliasCandidateGenerator()

    # Generate candidates
    print(f"Generating candidates for domains: {target_domains}...", file=sys.stderr)
    generation_results = await generate_candidates_all_domains(
        catalog, generator, domains=target_domains, limit_per_domain=limit_per_domain
    )

    # Convert to proposals dict for validation
    proposals: dict[str, dict[str, list[str]]] = {}
    for domain, results in generation_results.items():
        proposals[domain] = {}
        for result in results:
            if result.proposed_aliases and not result.error:
                proposals[domain][result.canonical_key] = result.proposed_aliases

    # Validate
    print("Validating candidates...", file=sys.stderr)
    domain_reports = validate_all_domains(catalog, proposals)

    # Build report
    report = EnrichmentReport(
        catalog_version=catalog.catalog_version,
        normalizer_version=catalog.normalizer_version,
        domain_reports=domain_reports,
        generation_results=generation_results,
    )

    # Output
    if output_format == "json":
        content = report.to_json()
    else:
        content = report.to_markdown()

    if output_path:
        output_path.write_text(content, encoding="utf-8")
        print(f"Report written to {output_path}", file=sys.stderr)
    else:
        print(content)

    if dry_run:
        print("\n[DRY RUN] No changes made to catalog. Review the report above.", file=sys.stderr)

    return report


def create_next_version_catalog(
    catalog_path: Path,
    report: EnrichmentReport,
    output_path: Path,
) -> None:
    """Create a new catalog version with accepted aliases applied.

    This should only be called AFTER human review and approval.
    """
    catalog = AliasCatalog.load(catalog_path)

    # Apply accepted aliases
    for domain, domain_report in report.domain_reports.items():
        definition = catalog.domains[domain]

        # Build a map for quick lookup
        entries_by_key = {entry.key: entry for entry in definition.entries}

        for entity_report in domain_report.entity_reports:
            entry = entries_by_key.get(entity_report.canonical_key)
            if not entry:
                continue

            # Add accepted aliases
            for result in entity_report.results:
                if result.status == "accepted":
                    if result.normalized_alias not in entry.aliases:
                        entry.aliases.append(result.normalized_alias)

    # Increment catalog version
    # Extract numeric version and increment
    import re
    version_match = re.search(r'v(\d+)$', catalog.catalog_version)
    if version_match:
        next_num = int(version_match.group(1)) + 1
        new_version = re.sub(r'v\d+$', f'v{next_num}', catalog.catalog_version)
    else:
        new_version = f"{catalog.catalog_version}-v2"

    catalog.catalog_version = new_version

    # Write new catalog
    output_path.write_text(catalog.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
    print(f"New catalog version written to {output_path}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Offline LLM-assisted alias enrichment for alias_catalog.v1.json",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Dry run for skill domain only
  python -m job_matching.services.alias_enrichment.enrichment_job --domain skill --dry-run

  # Full run for all domains, output markdown report
  python -m job_matching.services.alias_enrichment.enrichment_job --all-domains --output report.md

  # Generate candidates only (no validation), limit 5 per domain
  python -m job_matching.services.alias_enrichment.enrichment_job --domain certification --limit 5 --output candidates.json

  # After human review, create new catalog version
  python -m job_matching.services.alias_enrichment.enrichment_job --apply-report report.json --output-catalog alias_catalog.v2.json
        """
    )

    parser.add_argument(
        "--catalog",
        type=Path,
        default=Path("src/job_matching/resources/alias_catalog.v1.json"),
        help="Path to alias catalog (default: src/job_matching/resources/alias_catalog.v1.json)",
    )
    parser.add_argument(
        "--domain",
        type=str,
        choices=list(AliasDomain.__args__),
        help="Single domain to process (e.g., skill, certification, city)",
    )
    parser.add_argument(
        "--all-domains",
        action="store_true",
        help="Process all domains",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit entities per domain (for testing)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Default: dry run (no catalog changes)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Output report file path (default: stdout)",
    )
    parser.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        help="Output format (default: markdown)",
    )
    parser.add_argument(
        "--apply-report",
        type=Path,
        default=None,
        help="Apply a previously generated JSON report to create new catalog version",
    )
    parser.add_argument(
        "--output-catalog",
        type=Path,
        default=None,
        help="Output path for new catalog version (required with --apply-report)",
    )

    args = parser.parse_args()

    # Handle --apply-report mode
    if args.apply_report:
        if not args.output_catalog:
            print("Error: --output-catalog required with --apply-report", file=sys.stderr)
            return 1

        # Load the JSON report
        report_data = json.loads(args.apply_report.read_text(encoding="utf-8"))
        # Reconstruct report (simplified - just apply accepted aliases)
        catalog = AliasCatalog.load(args.catalog)

        # Apply accepted aliases from report
        for domain, domain_data in report_data.get("domain_reports", {}).items():
            definition = catalog.domains[domain]
            entries_by_key = {entry.key: entry for entry in definition.entries}

            for entity_data in domain_data.get("entity_reports", []):
                entry = entries_by_key.get(entity_data["canonical_key"])
                if not entry:
                    continue

                for result_data in entity_data.get("results", []):
                    if result_data["status"] == "accepted":
                        if result_data["normalized_alias"] not in entry.aliases:
                            entry.aliases.append(result_data["normalized_alias"])

        # Increment version
        import re
        version_match = re.search(r'v(\d+)$', catalog.catalog_version)
        if version_match:
            next_num = int(version_match.group(1)) + 1
            new_version = re.sub(r'v\d+$', f'v{next_num}', catalog.catalog_version)
        else:
            new_version = f"{catalog.catalog_version}-v2"

        catalog.catalog_version = new_version
        args.output_catalog.write_text(catalog.model_dump_json(by_alias=True, indent=2), encoding="utf-8")
        print(f"New catalog version {new_version} written to {args.output_catalog}", file=sys.stderr)
        return 0

    # Validate arguments
    if not args.domain and not args.all_domains:
        print("Error: Either --domain or --all-domains required", file=sys.stderr)
        return 1

    # Run async enrichment
    import asyncio
    try:
        asyncio.run(run_enrichment(
            catalog_path=args.catalog,
            domain=args.domain,
            all_domains=args.all_domains,
            limit_per_domain=args.limit,
            dry_run=args.dry_run,
            output_path=args.output,
            output_format=args.format,
        ))
    except KeyboardInterrupt:
        print("\nInterrupted", file=sys.stderr)
        return 130
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())