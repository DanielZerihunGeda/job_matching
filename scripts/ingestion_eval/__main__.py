"""Evaluate CV parsing and entity resolution on invented CVs.

  documents DIR   write the CVs as PDFs, for uploading through the API or Bruno
  ideal           run a perfect model's answers through the code after it. Free
  run FILE        call the configured LLM once per CV and trial, then score. PAID
  score FILE      score a saved run again. Free

Document processing is held constant: a run stops unless every PDF yields its exact
text. FILE holds model answers for invented people only. Embeddings, Project merging
and the Neo4j write are not covered here. Run by hand from the repository root.
"""

import argparse
import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter
from uuid import uuid5

from job_matching.core.config import ExtractionSettings, LLMSettings, Neo4jSettings
from job_matching.domain import IngestionError
from job_matching.schemas.extraction import to_parsed_profile
from job_matching.services.cv_validation import CVValidator, envelope_errors
from job_matching.services.extraction import PDFExtractor
from job_matching.services.parsing import HTTPStructuredResumeLLM, ResumeParsingService

from .resumes import PAIRS, RESUMES, Resume
from .score import (
    Check,
    candidate_id,
    collisions,
    ideal,
    report,
    resolve,
    score_flatten,
    score_parse,
    score_resolve,
)

SCHEMA = "candidate-profile-v2"


def write_documents(folder: Path) -> dict[str, Path]:
    # The renderer behind the committed ingestion fixtures.
    from tests.fixtures.candidate_ingestion.generate import _save_pdf

    folder.mkdir(parents=True, exist_ok=True)
    paths = {}
    for resume in RESUMES:
        paths[resume.id] = folder / f"{resume.id}.pdf"
        _save_pdf(paths[resume.id], resume.text.splitlines(), multi_page=True)
    return paths


def trusted_texts(folder: Path) -> dict[str, str]:
    texts = {}
    for name, path in write_documents(folder).items():
        texts[name] = (
            PDFExtractor(ExtractionSettings()).extract(path.read_bytes()).trusted_text
        )
    for resume in RESUMES:
        if "".join(texts[resume.id].split()) != "".join(resume.text.split()):
            raise RuntimeError(f"{resume.id}: extraction changed the text")
    return texts


async def evaluate(
    payloads: dict[str, dict],
) -> tuple[dict[str, list[Check]], list[str]]:
    results: dict[str, list[Check]] = {}
    profiles = {}
    for number, resume in enumerate(RESUMES, 1):
        if resume.id not in payloads:
            continue
        payload = payloads[resume.id]
        if errors := envelope_errors(payload, SCHEMA):
            results[resume.id] = [
                Check("parse", "answer.usable", "envelope", False, str(errors))
            ]
            continue
        cv = CVValidator().validate(payload)
        owner = candidate_id(resume)
        checks = [
            Check("parse", "answer.usable", "envelope", True),
            *score_parse(resume, cv),
        ]
        try:
            profile = to_parsed_profile(
                cv,
                candidate_id=owner,
                telegram_id=number,
                document_id=uuid5(owner, resume.id),
            )
        except ValueError as error:
            checks.append(Check("flatten", "profile.valid", "all", False, str(error)))
        else:
            checks += [
                Check("flatten", "profile.valid", "all", True),
                *score_flatten(cv, profile),
            ]
            profiles[resume.id] = profile
        results[resume.id] = checks
    placed = await resolve(profiles, Neo4jSettings().levenshtein_threshold)
    for owners, check in score_resolve(PAIRS, placed):
        # Report a pair once, under the CV that reached the graph second.
        results[max(owners)].append(check)
    return results, collisions(placed)


class Recorder:
    """Keep the raw answer. The service only returns the flattened profile."""

    def __init__(self, provider):
        self.provider = provider
        self.payload = None
        self.tokens = [0, 0]

    async def parse(self, trusted_text, schema, validation_categories):
        result = await self.provider.parse(trusted_text, schema, validation_categories)
        self.payload = result.payload
        self.tokens[0] += result.input_tokens or 0
        self.tokens[1] += result.output_tokens or 0
        return result


async def ask(settings: LLMSettings, resume: Resume, text: str, trial: int) -> dict:
    recorder = Recorder(HTTPStructuredResumeLLM(settings))
    owner = candidate_id(resume)
    row: dict = {"cv": resume.id, "trial": trial, "error": None}
    start = perf_counter()
    try:
        await ResumeParsingService(settings, recorder).parse(
            trusted_text=text,
            candidate_id=owner,
            telegram_id=1,
            document_id=uuid5(owner, resume.id),
        )
    except IngestionError as error:
        row["error"] = error.code.value
    row.update(
        seconds=round(perf_counter() - start, 3),
        tokens=recorder.tokens,
        payload=recorder.payload,
    )
    return row


def _git(*args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


async def run(output: Path, trials: int, concurrency: int, only: list[str]) -> None:
    settings = LLMSettings()
    unknown = set(only) - {resume.id for resume in RESUMES}
    if unknown:
        raise ValueError(f"Unknown CVs: {sorted(unknown)}")
    with tempfile.TemporaryDirectory() as folder:
        texts = trusted_texts(Path(folder))
    limit = asyncio.Semaphore(concurrency)
    # Refuse to overwrite: a failed run is worth keeping beside the next one.
    with output.open("x") as out:
        header = {
            "commit": _git("rev-parse", "HEAD"),
            "uncommitted_changes": bool(_git("status", "--porcelain", "--", "src")),
            "model": settings.model,
            "prompt_version": settings.prompt_version,
            "normalizer_version": Neo4jSettings().normalizer_version,
        }
        print(json.dumps({"run": header}), file=out, flush=True)

        async def one(resume: Resume, trial: int) -> None:
            async with limit:
                row = await ask(settings, resume, texts[resume.id], trial)
                print(json.dumps(row), file=out, flush=True)
                print(resume.id, trial, row["error"] or "answered", row["seconds"])

        await asyncio.gather(
            *(
                one(resume, trial)
                for trial in range(trials)
                for resume in RESUMES
                if not only or resume.id in only
            )
        )


async def score(path: Path) -> bool:
    header, *rows = map(json.loads, path.read_text().splitlines())
    print(json.dumps(header["run"], indent=2))
    clean = True
    for trial in sorted({row["trial"] for row in rows}):
        batch = [row for row in rows if row["trial"] == trial]
        print(f"\n=== Trial {trial} ===")
        payloads = {row["cv"]: row["payload"] for row in batch if not row["error"]}
        results, merged = await evaluate(payloads)
        for row in batch:
            if row["error"]:
                results[row["cv"]] = [
                    Check("parse", "answer.usable", "envelope", False, row["error"])
                ]
        clean &= report(dict(sorted(results.items())))
        _show(merged)
        tokens = [sum(row["tokens"][i] for row in batch) for i in (0, 1)]
        seconds = sum(row["seconds"] for row in batch) / len(batch)
        print(f"\n{tokens[0]} input, {tokens[1]} output tokens, {seconds:.1f} s mean")
    return clean


def _show(merged: list[str]) -> None:
    if merged:
        print("\nDifferent names sharing one node (review, not scored)")
        print("\n".join("  " + line for line in merged))


async def main(args: argparse.Namespace) -> bool:
    if args.command == "documents":
        print(f"Wrote {len(write_documents(args.path))} CVs to {args.path}")
        return True
    if args.command == "ideal":
        results, merged = await evaluate({r.id: ideal(r, SCHEMA) for r in RESUMES})
        clean = report(results)
        _show(merged)
        return clean
    if args.command == "run":
        await run(args.path, args.trials, args.concurrency, args.only)
    return await score(args.path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        prog="python -m scripts.ingestion_eval",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ideal")
    for name in ("documents", "score", "run"):
        command = commands.add_parser(name)
        command.add_argument("path", type=Path)
    command.add_argument("--trials", type=int, default=1)
    command.add_argument("--concurrency", type=int, default=4)
    command.add_argument("--only", nargs="*", default=[], metavar="CV")
    sys.exit(not asyncio.run(main(parser.parse_args())))
