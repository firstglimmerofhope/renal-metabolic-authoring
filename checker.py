import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REFERENCE_PATH = ROOT / "data" / "reference_entries.json"

FIELDS = (
    "source_id",
    "locator",
    "evidence_kind",
    "evidence_text",
    "population_scope",
    "condition",
    "action",
    "representation",
    "runtime_status",
    "clinical_review",
)

ALLOWED_FIELDS = set(FIELDS) | {"reference_id", "origin"}
ALLOWED_ORIGINS = {"manual_reference_fixture", "llm_candidate"}


def load_json(path):
    with Path(path).open(encoding="utf-8-sig") as handle:
        return json.load(handle)


def exact_equal(left, right):
    return json.dumps(left, sort_keys=True) == json.dumps(
        right, sort_keys=True
    )


def build_registry(document):
    if not isinstance(document, dict):
        raise ValueError("Reference document must be an object.")

    sources = document.get("sources")
    entries = document.get("entries")

    if not isinstance(sources, dict) or not sources:
        raise ValueError("Reference sources must be a non-empty object.")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Reference entries must be a non-empty list.")

    registry = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Each reference must be an object.")

        reference_id = entry.get("reference_id")
        if not isinstance(reference_id, str) or not reference_id:
            raise ValueError("Invalid reference_id in registry.")
        if reference_id in registry:
            raise ValueError(f"Duplicate registry ID: {reference_id}")

        missing = set(FIELDS) - set(entry)
        if missing:
            raise ValueError(
                f"{reference_id}: missing reference fields {sorted(missing)}"
            )

        source_id = entry["source_id"]
        if not isinstance(source_id, str) or source_id not in sources:
            raise ValueError(f"{reference_id}: unregistered source")

        if entry["runtime_status"] != "not_exported":
            raise ValueError("Baseline references must remain not_exported.")
        if entry["clinical_review"] != "not_performed":
            raise ValueError("Baseline clinical review must be not_performed.")

        registry[reference_id] = entry

    return registry, sources


def check_candidates(candidates, document):
    registry, sources = build_registry(document)

    if not isinstance(candidates, list) or not candidates:
        raise ValueError("Candidates must be a non-empty JSON list.")

    results = []
    seen = set()

    for index, candidate in enumerate(candidates):
        diagnostics = []

        def add(code, field, expected=None, actual=None):
            diagnostics.append({
                "code": code,
                "field": field,
                "expected": expected,
                "actual": actual,
            })

        reference_id = None

        if not isinstance(candidate, dict):
            add("INVALID_CANDIDATE", "$", "object", candidate)
        else:
            reference_id = candidate.get("reference_id")

            for field in sorted(set(candidate) - ALLOWED_FIELDS):
                add("UNEXPECTED_FIELD", field, "absent", candidate[field])

            if candidate.get("origin") not in ALLOWED_ORIGINS:
                add(
                    "INVALID_ORIGIN",
                    "origin",
                    sorted(ALLOWED_ORIGINS),
                    candidate.get("origin"),
                )

            if not isinstance(reference_id, str):
                add("INVALID_REFERENCE_ID", "reference_id",
                    "string", reference_id)
            else:
                if reference_id in seen:
                    add("DUPLICATE_REFERENCE_ID", "reference_id",
                        "unique in input", reference_id)
                seen.add(reference_id)

                reference = registry.get(reference_id)
                if reference is None:
                    add("UNKNOWN_REFERENCE_ID", "reference_id",
                        "registered ID", reference_id)
                else:
                    source_id = candidate.get("source_id")
                    if (
                        not isinstance(source_id, str)
                        or source_id not in sources
                    ):
                        add("UNREGISTERED_SOURCE", "source_id",
                            "registered source ID", source_id)

                    for field in FIELDS:
                        if field not in candidate:
                            add("MISSING_FIELD", field, reference[field])
                        elif not exact_equal(
                            candidate[field], reference[field]
                        ):
                            add(
                                "FIELD_MISMATCH",
                                field,
                                reference[field],
                                candidate[field],
                            )

        results.append({
            "index": index,
            "reference_id": reference_id,
            "status": "rejected" if diagnostics else "review_pending",
            "diagnostics": diagnostics,
        })

    diagnostic_count = sum(
        len(result["diagnostics"]) for result in results
    )

    return {
        "schema_version": "0.1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "check_type": "finite_registered_reference_comparison",
        "candidate_count": len(candidates),
        "diagnostic_count": diagnostic_count,
        "ok": diagnostic_count == 0,
        "clinical_validation": "not_performed",
        "runtime_export": "not_performed",
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Compare candidates with registered manual references."
    )
    parser.add_argument("candidates", type=Path)
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT / "output" / "check-report.json",
    )
    args = parser.parse_args()

    try:
        report = check_candidates(
            load_json(args.candidates),
            load_json(REFERENCE_PATH),
        )
    except (OSError, ValueError) as error:
        print(f"INPUT_ERROR: {error}")
        return 2

    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except OSError as error:
        print(f"OUTPUT_ERROR: {error}")
        return 2

    for result in report["results"]:
        print(
            f"{result['reference_id']}: {result['status']} "
            f"({len(result['diagnostics'])} diagnostics)"
        )
        for diagnostic in result["diagnostics"]:
            print(
                f"  {diagnostic['code']}: {diagnostic['field']}"
            )

    print(
        f"Candidates: {report['candidate_count']} | "
        f"Diagnostics: {report['diagnostic_count']}"
    )
    print(f"Report: {args.out.resolve()}")
    print("Clinical review: not_performed | Runtime export: not_performed")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())