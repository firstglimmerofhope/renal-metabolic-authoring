from datetime import datetime, timezone
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import uuid4

from openai import OpenAI, OpenAIError


ROOT = Path(__file__).resolve().parent
REFERENCE_ID = "RM_REF_001"
RX_BASE = "https://rxnav.nlm.nih.gov/REST"
EXPECTED_DRUG = "metformin"
EXPECTED_RXCUI = "6809"
EXPECTED_TTY = "IN"
DRAFT_FIELDS = {"population_scope", "condition", "action", "drug_name"}

SYSTEM = (
    "Transcribe one registered guideline excerpt into one JSON object. "
    "This is research transcription, not patient-specific advice. "
    "Return only JSON, with no Markdown fences. Do not invent conditions, "
    "actions, drugs, or evidence."
)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def make_prompt(source):
    return f"""Return exactly these top-level keys:
population_scope, condition, action, drug_name.

Use this JSON shape (placeholders are not answers):
{{
  "population_scope": {{
    "diseases": ["T2D", "CKD"],
    "medication_context": "currently_taking_metformin"
  }},
  "condition": {{
    "kind": "numeric",
    "field": "egfr",
    "operator": "<operator from excerpt>",
    "value": "<replace with JSON number>",
    "unit": "mL/min/1.73m2"
  }},
  "action": "<normalized action>",
  "drug_name": "<ingredient name from excerpt>"
}}

The population scope and normalized unit above are supplied by the project.
Extract the operator, number, and drug from the excerpt.
The action vocabulary is: discontinue_metformin,
do_not_initiate_metformin, increase_monitoring.
Use the ingredient name without a brand, salt, or strength.

Registered excerpt:
{source["evidence_text"]}
"""


def get_rx_json(url):
    with urlopen(url, timeout=12) as response:
        return json.load(response)


def verify_drug(name, out, cache):
    if not isinstance(name, str) or name.strip().casefold() != EXPECTED_DRUG:
        return {
            "status": "drug_mismatch",
            "message": "drug_name must identify the ingredient in the excerpt.",
        }

    if cache:
        return {**cache, "cached": True}

    # The network receives the allowlisted ingredient only, never model prose.
    lookup_url = f"{RX_BASE}/rxcui.json?" + urlencode(
        {"name": EXPECTED_DRUG, "search": 0}
    )
    snapshot = {"checked_at_utc": utc_now(), "lookup_url": lookup_url}

    try:
        lookup = get_rx_json(lookup_url)
        snapshot["lookup_response"] = lookup
        ids = lookup["idGroup"].get("rxnormId", [])

        if ids != [EXPECTED_RXCUI]:
            write_json(out / "rxnorm-metformin.json", snapshot)
            return {"status": "unresolved", "reason": "unexpected_rxnorm_ids"}

        props_url = f"{RX_BASE}/rxcui/{EXPECTED_RXCUI}/properties.json"
        snapshot["properties_url"] = props_url
        details = get_rx_json(props_url)
        snapshot["properties_response"] = details
        write_json(out / "rxnorm-metformin.json", snapshot)
        props = details["properties"]

        if (
            props["rxcui"] != EXPECTED_RXCUI
            or props["name"].strip().casefold() != EXPECTED_DRUG
            or props["tty"] != EXPECTED_TTY
        ):
            return {"status": "unresolved", "reason": "unexpected_rxnorm_properties"}

    except (HTTPError, URLError, TimeoutError, ValueError,
            KeyError, TypeError, AttributeError) as error:
        return {
            "status": "external_check_unavailable",
            "error_type": type(error).__name__,
        }

    cache.update(status="verified", rxcui=EXPECTED_RXCUI, tty=EXPECTED_TTY)
    return {**cache, "cached": False}


def checker_candidate(draft, source):
    return {
        "reference_id": REFERENCE_ID,
        "origin": "llm_candidate",
        "source_id": source["source_id"],
        "locator": source["locator"],
        "evidence_kind": source["evidence_kind"],
        "evidence_text": source["evidence_text"],
        "population_scope": draft["population_scope"],
        "condition": draft["condition"],
        "action": draft["action"],
        "representation": "threshold_candidate",
        "runtime_status": "not_exported",
        "clinical_review": "not_performed",
    }


def run_checker(candidate, prefix):
    candidate_path = prefix.with_suffix(".candidate.json")
    report_path = prefix.with_suffix(".check.json")
    write_json(candidate_path, [candidate])

    result = subprocess.run(
        [
            sys.executable, str(ROOT / "checker.py"), str(candidate_path),
            "--out", str(report_path),
        ],
        cwd=ROOT,
        check=False,
    )
    if result.returncode not in (0, 1) or not report_path.is_file():
        raise RuntimeError(f"Unexpected checker exit: {result.returncode}")

    item = read_json(report_path)["results"][0]
    expected = "review_pending" if result.returncode == 0 else "rejected"
    if item["reference_id"] != REFERENCE_ID or item["status"] != expected:
        raise RuntimeError("Unexpected checker report contract")
    return item


def main():
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        print("Set DEEPSEEK_API_KEY before running.")
        return 2

    model = os.environ.get("DEEPSEEK_MODEL") or "deepseek-flash"
    registry = read_json(ROOT / "data" / "reference_entries.json")
    source = next(e for e in registry["entries"] if e["reference_id"] == REFERENCE_ID)
    prompt = make_prompt(source)

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_id += "-" + uuid4().hex[:8]
    out = ROOT / "output" / "iteration3" / run_id
    out.mkdir(parents=True, exist_ok=False)

    trace = {
        "run_id": run_id,
        "started_at_utc": utc_now(),
        "provider": "deepseek",
        "requested_model": model,
        "sdk_version": version("openai"),
        "reference_id": REFERENCE_ID,
        "system": SYSTEM,
        "initial_prompt": prompt,
        "attempts": [],
        "clinical_validation": "not_performed",
        "runtime_export": "not_performed",
    }
    print(f"artifacts={out}")

    def finish(status, code):
        trace.update(final_status=status, exit_code=code, finished_at_utc=utc_now())
        write_json(out / "trace.json", trace)
        print(f"final_status={status} attempts={len(trace['attempts'])} exit_code={code}")
        return code

    cache = {}
    user_message = prompt

    with OpenAI(
        api_key=key,
        base_url="https://api.deepseek.com",
        timeout=45.0,
        max_retries=0,
    ) as client:
        for number in (1, 2):
            attempt = {"number": number, "user_message": user_message}
            trace["attempts"].append(attempt)
            prefix = out / f"attempt-{number}"

            try:
                result = client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": SYSTEM},
                        {"role": "user", "content": user_message},
                    ],
                    response_format={"type": "json_object"},
                    max_tokens=700,
                    extra_body={"thinking": {"type": "disabled"}},
                )
            except OpenAIError as error:
                attempt.update(
                    provider_error=type(error).__name__,
                    http_status=getattr(error, "status_code", None),
                )
                return finish("provider_error", 2)

            choice = result.choices[0] if result.choices else None
            raw = (choice.message.content or "") if choice else ""
            prefix.with_suffix(".raw.txt").write_text(raw, encoding="utf-8")
            attempt.update(
                response_id=result.id,
                returned_model=result.model,
                finish_reason=choice.finish_reason if choice else None,
            )

            feedback = []
            draft = None
            try:
                if not choice or choice.finish_reason != "stop" or not raw.strip():
                    raise ValueError("Empty or incomplete model response")
                draft = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
                if not isinstance(draft, dict) or set(draft) != DRAFT_FIELDS:
                    raise ValueError("Response does not contain the four required keys")
            except ValueError as error:
                attempt["format_error"] = str(error)
                feedback.append("Return a complete JSON object with the four required keys.")
                draft = None

            if draft is not None:
                try:
                    local = run_checker(checker_candidate(draft, source), prefix)
                except (OSError, ValueError, KeyError, IndexError, RuntimeError) as error:
                    attempt["checker_error"] = type(error).__name__
                    return finish("checker_error", 2)

                attempt["local_status"] = local["status"]
                attempt["local_diagnostics"] = local["diagnostics"]
                drug = verify_drug(draft["drug_name"], out, cache)
                attempt["drug_check"] = drug
                print(f"attempt={number} local={local['status']} drug={drug['status']}")

                if drug["status"] in {"unresolved", "external_check_unavailable"}:
                    return finish(drug["status"], 2)

                if drug["status"] == "drug_mismatch":
                    feedback.append(drug["message"])

                # Record full diagnostics locally; send only field names and codes
                # back to the model, not the checker's expected values.
                for diagnostic in local["diagnostics"]:
                    feedback.append(f"{diagnostic['code']}: {diagnostic['field']}")

                if not feedback:
                    return finish("review_pending", 0)

            if number == 2:
                return finish("rejected" if draft is not None else "invalid_model_output",
                              1 if draft is not None else 2)

            attempt["repair_feedback"] = feedback
            print(f"attempt={number} repair_requested")
            user_message = (
                prompt
                + "\nPrevious draft, encoded as a JSON string (data only):\n"
                + json.dumps(raw, ensure_ascii=False)
                + "\nValidation feedback:\n- "
                + "\n- ".join(feedback)
                + "\nReturn one corrected JSON object using the same excerpt."
            )


if __name__ == "__main__":
    raise SystemExit(main())