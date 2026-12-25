#!/usr/bin/env python3
"""Optional OpenAI-compatible LLM-as-Judge audit for RAG evaluation captures.

This module supplements—never replaces—the deterministic substring gate in
``run_eval.py``. It computes two semantic diagnostics per evaluated case using
Python's standard library only:

1. **Faithfulness** (0.0–1.0) and ``grounded_claims``: whether every factual
   claim in the answer is supported by the cited source snippets.
2. **Semantic point equivalence**: whether each declared ``expected_answer_points``
   item is semantically satisfied even when phrasing differs from ``match_any``
   substrings (flagging ``likely_substring_false_negative``), as well as flagging
   ``potential_hallucination`` when a substring-passing answer adds unsupported
   claims.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

DEFAULT_FAITHFULNESS_THRESHOLD = 0.8

JUDGE_SYSTEM_PROMPT = (
    "You are a strict RAG evaluation auditor. Judge ONLY from the provided "
    "question, expected answer points, retrieved source snippets, and model answer. "
    "Do not use outside knowledge. Return a single valid JSON object matching the "
    "requested schema with no markdown commentary outside the JSON."
)


@dataclass(frozen=True)
class JudgeConfig:
    base_url: str = "http://127.0.0.1:1234/v1"
    model: str = ""
    api_key: str = ""
    response_format: str = "json_schema"
    reasoning_effort: str = ""
    timeout: float = 90.0
    scope: str = "answerable"
    faithfulness_threshold: float = DEFAULT_FAITHFULNESS_THRESHOLD


def judge_response_schema() -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "rag_eval_judgment",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "faithfulness": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "grounded_claims": {"type": "boolean"},
                    "unsupported_claims": {"type": "array", "items": {"type": "string"}},
                    "semantic_point_matches": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "matched": {"type": "boolean"},
                                "reason": {"type": "string"},
                            },
                            "required": ["id", "matched", "reason"],
                            "additionalProperties": False,
                        },
                    },
                    "rationale": {"type": "string"},
                },
                "required": [
                    "faithfulness",
                    "grounded_claims",
                    "unsupported_claims",
                    "semantic_point_matches",
                    "rationale",
                ],
                "additionalProperties": False,
            },
        },
    }


def build_judge_messages(case: dict[str, Any], response: dict[str, Any]) -> list[dict[str, str]]:
    sources = response.get("sources") if isinstance(response.get("sources"), list) else []
    evidence = []
    for idx, src in enumerate(sources, 1):
        if not isinstance(src, dict):
            continue
        evidence.append(
            {
                "index": idx,
                "filename": src.get("filename") or src.get("document") or "",
                "locator": src.get("locator") or "",
                "snippet": src.get("snippet") or src.get("content") or "",
            }
        )
    points = [
        {
            "id": point["id"],
            "description": point["description"],
            "reference_terms": point["match_any"],
        }
        for point in case.get("expected_answer_points", [])
    ]
    payload = {
        "case_id": case["id"],
        "expected_behavior": case["expected_behavior"],
        "question": case["question"],
        "expected_answer_points": points,
        "response": {
            "found": response.get("found"),
            "grounded": response.get("grounded"),
            "answer": response.get("answer", ""),
        },
        "retrieved_evidence": evidence,
        "instructions": (
            "1. Score faithfulness in [0.0, 1.0]: fraction of factual claims in response.answer "
            "supported by retrieved_evidence (if no evidence snippets are provided, judge whether "
            "the answer avoids fabricating unsupported specifics). "
            "2. Set grounded_claims=true only if unsupported_claims is empty. "
            "3. For EVERY expected_answer_points id, output one entry in semantic_point_matches "
            "indicating whether response.answer semantically covers that point (paraphrases count "
            "as matched if accurate). "
            "4. Keep rationale concise."
        ),
    }
    return [
        {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, indent=2)},
    ]


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"judge output is not valid JSON: {exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("judge output must be a JSON object")
    return parsed


def parse_judge_verdict(raw_text: str, expected_point_ids: list[str]) -> dict[str, Any]:
    data = _extract_json_object(raw_text)
    faithfulness = data.get("faithfulness")
    if isinstance(faithfulness, bool) or not isinstance(faithfulness, (int, float)):
        raise ValueError("faithfulness must be a number in [0.0, 1.0]")
    faithfulness_f = float(faithfulness)
    if not 0.0 <= faithfulness_f <= 1.0:
        raise ValueError("faithfulness must be between 0.0 and 1.0")

    grounded_claims = data.get("grounded_claims")
    if not isinstance(grounded_claims, bool):
        raise ValueError("grounded_claims must be boolean")

    unsupported = data.get("unsupported_claims")
    if not isinstance(unsupported, list) or not all(isinstance(item, str) for item in unsupported):
        raise ValueError("unsupported_claims must be a list of strings")

    raw_matches = data.get("semantic_point_matches")
    if not isinstance(raw_matches, list):
        raise ValueError("semantic_point_matches must be a list")

    expected_set = set(expected_point_ids)
    seen: dict[str, dict[str, Any]] = {}
    for entry in raw_matches:
        if not isinstance(entry, dict):
            raise ValueError("semantic_point_matches entries must be objects")
        pid = entry.get("id")
        matched = entry.get("matched")
        reason = entry.get("reason", "")
        if not isinstance(pid, str) or pid not in expected_set:
            raise ValueError(f"unexpected point id in semantic_point_matches: {pid!r}")
        if pid in seen:
            raise ValueError(f"duplicate point id in semantic_point_matches: {pid!r}")
        if not isinstance(matched, bool):
            raise ValueError(f"semantic_point_matches[{pid}].matched must be boolean")
        if not isinstance(reason, str):
            raise ValueError(f"semantic_point_matches[{pid}].reason must be a string")
        seen[pid] = {"id": pid, "matched": matched, "reason": reason.strip()}

    missing = [pid for pid in expected_point_ids if pid not in seen]
    if missing:
        raise ValueError(f"missing point ids in semantic_point_matches: {missing}")

    rationale = data.get("rationale", "")
    if not isinstance(rationale, str):
        raise ValueError("rationale must be a string")

    ordered_matches = [seen[pid] for pid in expected_point_ids]
    semantic_point_coverage = (
        round(sum(1 for item in ordered_matches if item["matched"]) / len(ordered_matches), 4)
        if ordered_matches
        else None
    )
    return {
        "faithfulness": round(faithfulness_f, 4),
        "grounded_claims": grounded_claims,
        "unsupported_claims": [item.strip() for item in unsupported if item.strip()],
        "semantic_point_matches": ordered_matches,
        "semantic_point_coverage": semantic_point_coverage,
        "rationale": rationale.strip(),
    }


def call_openai_compatible_judge(
    messages: list[dict[str, str]],
    config: JudgeConfig,
) -> str:
    if not config.model.strip():
        raise ValueError("judge model must be specified (--judge-model)")
    body: dict[str, Any] = {
        "model": config.model,
        "messages": messages,
        "temperature": 0.0,
    }
    mode = config.response_format.strip().lower()
    if mode == "json_object":
        body["response_format"] = {"type": "json_object"}
    elif mode == "json_schema":
        body["response_format"] = judge_response_schema()
    else:
        raise ValueError(f"unsupported judge response format: {config.response_format!r}")
    if config.reasoning_effort and config.reasoning_effort.strip():
        body["reasoning_effort"] = config.reasoning_effort.strip()

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"

    request = urllib.request.Request(
        f"{config.base_url.rstrip('/')}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=config.timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"judge endpoint returned HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(f"judge endpoint unreachable: {type(exc).__name__}") from None

    try:
        envelope = json.loads(raw)
        content = envelope["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("judge endpoint returned malformed completion") from exc
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("judge endpoint returned empty content")
    return content


def _only_missing_answer_points(deterministic_result: dict[str, Any]) -> bool:
    errors = deterministic_result.get("errors") or []
    return bool(errors) and all(str(err).startswith("missing answer points:") for err in errors)


def should_judge_case(
    case: dict[str, Any],
    deterministic_result: dict[str, Any],
    scope: str,
) -> bool:
    if scope == "all":
        return True
    if scope == "answerable":
        return case["expected_behavior"] == "ANSWER"
    if scope == "failed":
        return not deterministic_result.get("passed", False)
    raise ValueError(f"unsupported judge scope: {scope!r}")


JudgeCaller = Callable[[list[dict[str, str]], JudgeConfig], str]


def evaluate_with_judge(
    cases: list[dict[str, Any]],
    responses: list[dict[str, Any]],
    deterministic_eval: dict[str, Any],
    config: JudgeConfig,
    caller: JudgeCaller = call_openai_compatible_judge,
) -> dict[str, Any]:
    case_by_id = {case["id"]: case for case in cases}
    response_by_id = {
        resp["id"]: resp for resp in responses if isinstance(resp.get("id"), str)
    }
    det_by_id = {
        item["id"]: item
        for item in deterministic_eval.get("case_results", [])
        if isinstance(item.get("id"), str) and item["id"] in case_by_id
    }

    judgments: list[dict[str, Any]] = []
    for case_id in sorted(det_by_id):
        case = case_by_id[case_id]
        response = response_by_id.get(case_id)
        det = det_by_id[case_id]
        if response is None or not should_judge_case(case, det, config.scope):
            continue
        point_ids = [point["id"] for point in case.get("expected_answer_points", [])]
        messages = build_judge_messages(case, response)
        try:
            raw = caller(messages, config)
            parsed = parse_judge_verdict(raw, point_ids)
        except (RuntimeError, ValueError) as exc:
            judgments.append(
                {
                    "id": case_id,
                    "behavior": case["expected_behavior"],
                    "deterministic_passed": bool(det.get("passed")),
                    "judge_ok": False,
                    "judge_error": str(exc),
                    "likely_substring_false_negative": False,
                    "potential_hallucination": False,
                }
            )
            continue

        faithful = (
            parsed["grounded_claims"]
            and parsed["faithfulness"] >= config.faithfulness_threshold
        )
        cov = parsed["semantic_point_coverage"]
        semantic_passed = faithful and (cov is None or cov >= 1.0)
        likely_fn = (
            case["expected_behavior"] == "ANSWER"
            and not det.get("passed", False)
            and _only_missing_answer_points(det)
            and semantic_passed
        )
        potential_hallucination = (
            case["expected_behavior"] == "ANSWER"
            and bool(det.get("passed"))
            and not faithful
        )
        judgments.append(
            {
                "id": case_id,
                "behavior": case["expected_behavior"],
                "deterministic_passed": bool(det.get("passed")),
                "judge_ok": True,
                "semantic_passed": semantic_passed,
                "likely_substring_false_negative": likely_fn,
                "potential_hallucination": potential_hallucination,
                **parsed,
            }
        )

    ok_items = [item for item in judgments if item["judge_ok"]]
    answerable_ok = [item for item in ok_items if item["behavior"] == "ANSWER"]

    def avg(items: list[dict[str, Any]], key: str) -> float | None:
        values = [item[key] for item in items if item.get(key) is not None]
        return round(sum(values) / len(values), 4) if values else None

    return {
        "advisory_only": True,
        "judge_model": config.model,
        "judge_base_url": config.base_url,
        "scope": config.scope,
        "faithfulness_threshold": config.faithfulness_threshold,
        "cases_judged": len(judgments),
        "judge_error_count": sum(1 for item in judgments if not item["judge_ok"]),
        "mean_faithfulness": avg(ok_items, "faithfulness"),
        "grounded_claims_rate": (
            round(sum(1 for item in ok_items if item["grounded_claims"]) / len(ok_items), 4)
            if ok_items
            else None
        ),
        "mean_semantic_point_coverage": avg(answerable_ok, "semantic_point_coverage"),
        "semantic_answerable_pass_rate": (
            round(
                sum(1 for item in answerable_ok if item["semantic_passed"]) / len(answerable_ok),
                4,
            )
            if answerable_ok
            else None
        ),
        "likely_substring_false_negatives": [
            item["id"] for item in judgments if item["likely_substring_false_negative"]
        ],
        "potential_hallucinations": [
            item["id"] for item in judgments if item["potential_hallucination"]
        ],
        "case_judgments": judgments,
    }


def resolve_api_key(env_name: str) -> str:
    return os.environ.get(env_name, "").strip() if env_name else ""
