# Renal–Metabolic Authoring: Local Baseline

## Purpose

An isolated, offline baseline for evidence-linked rule authoring.

This iteration contains:

- Three manually registered reference fixtures.
- Three manually prepared candidate examples.
- A deterministic exact-field checker.
- Eight regression tests.
- A persisted JSON report.

## Run

From this directory:

    python checker.py examples/candidates.manual.json
    python -m unittest discover -s tests -v

On Windows, `py -3` may be used instead of `python`.

## Acceptance criteria

- Candidate count: 3.
- All three candidate statuses: review_pending.
- Total diagnostic count: 0.
- Eight tests pass.
- output/check-report.json exists.
- All runtime statuses remain not_exported.
- All clinical-review statuses remain not_performed.

## Meaning of review_pending

The supplied candidate matched its registered manual reference
under this prototype's checks.

It does not mean clinical approval or execution eligibility.

A review-only or unsupported-temporal entry can pass reference
comparison while remaining unsuitable for runtime export.

## Limitations

- Examples are manual fixtures, not LLM-generated rules.
- Quotes are manually registered text, not PDF-extracted evidence.
- The checker does not retrieve or inspect source documents.
- Exact field equality is not semantic entailment.
- Source metadata does not freeze or hash the original documents.
- No ontology reasoning, RxNorm calls, LLM calls, repair loop,
  DSL execution, or runtime export is implemented.
- The original T2D knowledge base and NHANES results are unchanged.

## Progress reporting

Record actual local commands, results, and commit identifiers.
Do not report this baseline as locally verified until it has run.
