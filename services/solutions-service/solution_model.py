import os
import re
import json
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional

import requests
from dotenv import load_dotenv

from search import get_verified_sources_data
# from guidelines import (
#     get_air_quality_guideline,
#     get_temperature_guideline,
#     get_rain_probability_guideline,
# )

load_dotenv()

PROVINCE = "Ho Chi Minh"
FORECAST_TIME = "2026-04-04 13:00:00"
GENERATION_MODEL = os.getenv("GROQ_GENERATION_MODEL", "qwen/qwen3-32b")
BACKUP_MODEL = os.getenv(
    "GROQ_BACKUP_MODEL",
    "meta-llama/llama-4-scout-17b-16e-instruct",
)

WeatherMetric = Literal["temperature", "air_quality", "rain_probability"]
METRIC_UNIT: Dict[str, str] = {
    "temperature": "C",
    "air_quality": "AQI",
    "rain_probability": "%",
}

METRIC_TO_TYPE: Dict[str, str] = {
    "temperature": "Temperature",
    "air_quality": "Air Quality",
    "rain_probability": "Rain Probability",
}


def normalize_province_name(province_name: str) -> str:
    normalized = unicodedata.normalize("NFKD", province_name)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    return "".join(ch for ch in ascii_text.upper() if ch.isalnum())

# def get_guideline(metric: WeatherMetric, value: float) -> str:
#     if metric == "temperature":
#         return get_temperature_guideline(value)
#     elif metric == "air_quality":
#         return get_air_quality_guideline(value)
#     elif metric == "rain_probability":
#         return get_rain_probability_guideline(value)
#     else:
#         raise RuntimeError(f"Unsupported metric: {metric}")

def _bootstrap_django() -> None:
    if os.environ.get("DJANGO_SETTINGS_MODULE"):
        return

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

    import django

    django.setup()


def _query_dict(cursor) -> Optional[Dict[str, Any]]:
    row = cursor.fetchone()
    if row is None:
        return None

    columns = [col[0] for col in cursor.description]
    return dict(zip(columns, row))

def query_weather_context(
    province: str,
    forecast_time: Optional[str] = None,
    metric: WeatherMetric = "temperature",
) -> Dict[str, Any]:
    _bootstrap_django()
    from django.db import connection

    normalized_province = normalize_province_name(province)
    alert_type = METRIC_TO_TYPE[metric]
    parsed_time = None

    if forecast_time:
        parsed_time = datetime.fromisoformat(
            forecast_time.replace("Z", "+00:00")
        )

    print("normalized province =", normalized_province)
    print("alert_type =", alert_type)
    print("parsed_time =", parsed_time)

    with connection.cursor() as cursor:
        if parsed_time is None:
            cursor.execute(
                """
                SELECT id, province, type, severity,
                    alert_value, timestamp, date, description
                FROM hazard_alerts
                WHERE UPPER(REPLACE(province, ' ', '')) = %s
                AND type = %s
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                [normalized_province, alert_type],
            )
        else:
            cursor.execute(
                """
                SELECT id, province, type, severity,
                    alert_value, timestamp, date, description
                FROM hazard_alerts
                WHERE UPPER(REPLACE(province, ' ', '')) = %s
                AND type = %s
                AND timestamp = %s
                LIMIT 1
                """,
                [normalized_province, alert_type, parsed_time],
            )

        row = _query_dict(cursor)

        if row is None and parsed_time is not None:
            # Fallback for DBs/clients that disagree on seconds or timezone formatting.
            cursor.execute(
                """
                SELECT id, province, type, severity,
                    alert_value, timestamp, date, description
                FROM hazard_alerts
                WHERE UPPER(REPLACE(province, ' ', '')) = %s
                AND type = %s
                AND DATE(timestamp) = DATE(%s)
                ORDER BY ABS(EXTRACT(EPOCH FROM (timestamp - %s))) ASC
                LIMIT 1
                """,
                [normalized_province, alert_type, parsed_time, parsed_time],
            )
            row = _query_dict(cursor)

    print("Queried weather context:", row)

    if row is None:
        raise ValueError(
            f"No hazard alert found for province='{province}', "
            f"type='{alert_type}'"
            + (f" at '{forecast_time}'" if forecast_time else "")
        )

    return {
        "id":            row["id"],
        "province":      row["province"],
        "type":          row["type"],
        "severity":      row["severity"],
        "alert_value":   float(row["alert_value"]),
        "forecast_time": row["timestamp"],
        "date":          row["date"],
        "description":   row["description"],
    }

def get_groq_key(target: str = "civilian") -> str:
    if target == "government":
        api_key = os.getenv("GROQ_API_KEY") or os.getenv("GROQ_API_KEY_TEST2")
        if not api_key:
            raise ValueError("Missing GROQ_API_KEY or GROQ_API_KEY_TEST2.")
    else:
        api_key = os.getenv("GROQ_API_KEY") or os.getenv("GROQ_API_KEY_TEST")
        if not api_key:
            raise ValueError("Missing GROQ_API_KEY or GROQ_API_KEY_TEST.")
    return api_key


def format_prompt_time(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise TypeError("forecast_time must be a datetime or ISO-format string.")
    return dt.strftime("%H:%M on %d/%m/%Y")


def call_groq_chat(
    api_key: str,
    model: str,
    messages: List[Dict[str, str]],
    temperature: float = 0.2,
    max_tokens: int = 600,
) -> Dict[str, Any]:
    response = requests.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        },
        timeout=60,
    )
    try:
        response.raise_for_status()
    except requests.HTTPError as exc:
        raise requests.HTTPError(
            f"{exc}. Response: {response.text.strip()}",
            response=response,
        ) from exc

    data = response.json()
    if "choices" not in data:
        raise ValueError(f"Unexpected Groq response: {data}")
    return data


def split_solutions(raw_text: str) -> List[str]:
    cleaned_text = raw_text.strip()
    cleaned_text = re.sub(
        r"<think>.*?</think>",
        "",
        cleaned_text,
        flags=re.IGNORECASE | re.DOTALL,
    ).strip()

    if "</think>" in cleaned_text:
        cleaned_text = cleaned_text.split("</think>", 1)[-1].strip()

    lines = []
    for line in cleaned_text.splitlines():
        cleaned = line.strip()
        if not cleaned:
            continue
        if cleaned.startswith("<") and cleaned.endswith(">"):
            continue
        cleaned = re.sub(r"^\d+[\).\-\s]+", "", cleaned).strip()
        cleaned = re.sub(r"^[-*]\s+", "", cleaned).strip()
        cleaned = re.sub(
            r"^(solution|item)\s+\d+[:.\-\s]+",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip()
        if cleaned:
            lines.append(cleaned)
    if len(lines) >= 3:
        return lines[:3]

    blocks = [
        block.strip(" \n\r\t-*")
        for block in re.split(r"\n\s*\n", cleaned_text)
        if block.strip()
    ]
    return (lines or blocks)[:3]


def extract_first_url(value: str) -> str:
    match = re.search(r"https?://[^\s)>\]}]+", value or "")
    return match.group(0).rstrip(".,;:") if match else ""


def _normalize_solution_item(item: Dict[str, Any], index: int) -> Dict[str, str]:
    reference = str(
        item.get("reference")
        or item.get("reference_source")
        or item.get("source")
        or ""
    ).strip()
    reference_url = str(
        item.get("reference_url")
        or item.get("source_url")
        or item.get("url")
        or ""
    ).strip()
    if not reference_url:
        reference_url = extract_first_url(reference)

    return {
        "id": index,
        "action": str(item.get("action") or "").strip(),
        "impact": str(
            item.get("impact")
            or item.get("why_it_helps")
            or item.get("why")
            or item.get("reason")
            or ""
        ).strip(),
        "improvement": str(
            item.get("improvement")
            or item.get("expected_improvement")
            or item.get("expectedOutcome")
            or ""
        ).strip(),
        "confidence": str(
            item.get("confidence")
            or item.get("evidence_confidence")
            or ""
        ).strip(),
        "reference": reference,
        "reference_url": reference_url,
    }


def parse_solutions(raw_text: str) -> List[Dict[str, str]]:
    cleaned_text = raw_text.strip()
    cleaned_text = re.sub(
        r"<think>.*?</think>",
        "",
        cleaned_text,
        flags=re.IGNORECASE | re.DOTALL,
    ).strip()
    cleaned_text = re.sub(
        r"^```(?:json)?\s*|\s*```$",
        "",
        cleaned_text,
        flags=re.IGNORECASE | re.DOTALL,
    ).strip()

    try:
        parsed = json.loads(cleaned_text)
        if isinstance(parsed, dict):
            parsed = parsed.get("solutions") or parsed.get("recommendations") or []
        if isinstance(parsed, list):
            normalized = [
                _normalize_solution_item(item, index)
                for index, item in enumerate(parsed[:3], start=1)
                if isinstance(item, dict)
            ]
            complete_items = [
                item for item in normalized if item["action"] and item["impact"]
            ]
            if complete_items:
                return complete_items
    except json.JSONDecodeError:
        pass

    section_matches = re.split(
        r"(?im)^\s*(?:solution|recommendation)\s*\d+\s*:?\s*$",
        cleaned_text,
    )
    section_blocks = [block.strip() for block in section_matches if block.strip()]

    parsed_items: List[Dict[str, str]] = []
    for index, block in enumerate(section_blocks, start=1):
        lines = [line.strip("-* \t") for line in block.splitlines() if line.strip()]
        fields: Dict[str, str] = {
            "id": str(index),
            "action": "",
            "impact": "",
            "improvement": "",
            "confidence": "",
            "reference": "",
            "reference_url": "",
        }

        current_field = ""
        for line in lines:
            normalized_line = re.sub(r"^\d+[\).\s-]*", "", line).strip()
            if ":" in normalized_line:
                key, value = normalized_line.split(":", 1)
                normalized_key = key.strip().lower().replace(" ", "_")
                value = value.strip()

                if normalized_key == "action":
                    current_field = "action"
                    fields["action"] = value
                    continue
                if normalized_key in {"impact", "why_it_helps", "why", "reason"}:
                    current_field = "impact"
                    fields["impact"] = value
                    continue
                if normalized_key in {"improvement", "expected_improvement"}:
                    current_field = "improvement"
                    fields["improvement"] = value
                    continue
                if normalized_key in {"confidence", "evidence_confidence"}:
                    current_field = "confidence"
                    fields["confidence"] = value
                    continue
                if normalized_key in {"reference", "reference_source", "source"}:
                    current_field = "reference"
                    fields["reference"] = value
                    continue
                if normalized_key in {"reference_url", "source_url", "url"}:
                    current_field = "reference_url"
                    fields["reference_url"] = value
                    continue

            if current_field and normalized_line:
                fields[current_field] = (
                    f"{fields[current_field]} {normalized_line}".strip()
                )

        if not fields["reference_url"]:
            fields["reference_url"] = extract_first_url(fields["reference"])

        if fields["action"] and fields["impact"]:
            parsed_items.append(fields)
        if len(parsed_items) == 3:
            return parsed_items

    blocks = [
        block.strip()
        for block in re.split(r"\n\s*\n", cleaned_text)
        if block.strip()
    ]

    parsed_items = []
    for index, block in enumerate(blocks, start=1):
        lines = [line.strip("-* \t") for line in block.splitlines() if line.strip()]
        fields: Dict[str, str] = {
            "id": str(index),
            "action": "",
            "impact": "",
            "improvement": "",
            "confidence": "",
            "reference": "",
            "reference_url": "",
        }

        for line in lines:
            normalized_line = re.sub(r"^\d+[\).\s-]*", "", line).strip()
            if ":" not in normalized_line:
                continue
            key, value = normalized_line.split(":", 1)
            value = value.strip()
            normalized_key = key.strip().lower().replace(" ", "_")

            if normalized_key == "action":
                fields["action"] = value
            elif normalized_key in {"impact", "why_it_helps", "why", "reason"}:
                fields["impact"] = value
            elif normalized_key in {"improvement", "expected_improvement"}:
                fields["improvement"] = value
            elif normalized_key in {"confidence", "evidence_confidence"}:
                fields["confidence"] = value
            elif normalized_key in {"reference", "reference_source", "source"}:
                fields["reference"] = value
            elif normalized_key in {"reference_url", "source_url", "url"}:
                fields["reference_url"] = value

        if not fields["reference_url"]:
            fields["reference_url"] = extract_first_url(fields["reference"])

        if fields["action"] and fields["impact"]:
            parsed_items.append(fields)
        if len(parsed_items) == 3:
            break

    if parsed_items:
        return parsed_items

    fallback_items = []
    for index, item in enumerate(split_solutions(cleaned_text), start=1):
        fallback_items.append(
            {
                "id": index,
                "action": item,
                "impact": "Generated recommendation summary.",
                "improvement": "See detailed recommendation text in the raw response.",
                "confidence": "Not specified",
                "reference": "Not specified",
                "reference_url": "",
            }
        )
    return fallback_items


def build_prompt(
    province: str,
    forecast_time: Any,
    metric: WeatherMetric,
    value: float,
    online_guidance: str,
    verified_sources: str,
) -> str:
    time_label = format_prompt_time(forecast_time)

    return f"""
Location: {province}, Vietnam
Time: {time_label}

Metric: {metric}
Current Value: {value} {METRIC_UNIT[metric]}

Online Guidance Context:
{online_guidance}

Verified Online References:
{verified_sources}

Task:
Based ONLY on the online guidance context and verified references above,
generate EXACTLY 3 practical recommendations for the general public.

Return ONLY plain text in this exact format:

SOLUTION 1
Action: [What the person should do — be specific]
Impact: [Why this helps — describe the health or safety mechanism]
Improvement: [Quantified expected benefit CITED from the sources above — e.g. "Wearing an N95 mask reduces personal PM2.5 exposure by up to 95% (WHO, epa.gov)" or "Staying indoors reduces AQI exposure by 40–60% compared to outdoor activity (EPA)". Must include a number and a source name.]
Confidence: [High / Medium / Low — based on strength of evidence in the references]
Reference: [Name of the source organisation or document title]
Reference URL: [Direct https:// link from the verified references above]

SOLUTION 2
Action: ...
Impact: ...
Improvement: ...
Confidence: ...
Reference: ...
Reference URL: ...

SOLUTION 3
Action: ...
Impact: ...
Improvement: ...
Confidence: ...
Reference: ...
Reference URL: ...

Rules:
- No generic advice — every Action must be specific and immediately actionable
- No hallucinated sources or numbers — all figures in Improvement must come from the verified references above
- Improvement MUST contain: a percentage or measurable number + the source name it came from
- No intro text or closing remarks
- No <think> tags
- Every field must be a non-empty string
- Every Reference URL must be a direct https:// link from the verified references above
- Keep each recommendation inside its own SOLUTION block
""".strip()


def generate_solutions(
    province: str,
    forecast_time: Optional[str],
    metric: WeatherMetric,
    alert_value: Optional[float] = None,
    severity: Optional[str] = None,
    description: Optional[str] = None,
    alert_type: Optional[str] = None,
) -> Dict[str, Any]:
    api_key = get_groq_key("civilian")

    print(
        f"Querying '{metric}' for {province} at "
        f"{forecast_time or 'latest available time'}..."
    )

    if (
        alert_value is not None
        and forecast_time
        and severity
        and description
    ):
        weather = {
            "id": None,
            "province": province,
            "type": alert_type or METRIC_TO_TYPE[metric],
            "severity": severity,
            "alert_value": float(alert_value),
            "forecast_time": forecast_time,
            "date": (
                datetime.fromisoformat(forecast_time.replace("Z", "+00:00")).strftime("%b %d, %Y")
                if isinstance(forecast_time, str)
                else ""
            ),
            "description": description,
        }
        print("Using hazard context from request:", weather)
    else:
        weather = query_weather_context(province, forecast_time, metric)

    resolved_time = weather["forecast_time"]
    value = weather["alert_value"]  
    # local_guideline = get_guideline(metric, value)
    source_bundle = get_verified_sources_data(metric, value)
    verified_sources = source_bundle["formatted_sources"]
    online_guidance = verified_sources

    print(f"  -> {metric}: {value} {METRIC_UNIT[metric]}")
    prompt = build_prompt(
    weather["province"],
    resolved_time,
    metric,
    value,
    online_guidance,
    verified_sources,
)

    resp = None
    model_used = GENERATION_MODEL
    for model in (GENERATION_MODEL, BACKUP_MODEL):
        try:
            print(f"Generating 3 solutions with {model}...")
            resp = call_groq_chat(
                api_key,
                model,
                [
                    {
                        "role": "system",
                        "content": (
                            "Return only the final answer. Do not reveal chain-of-thought, "
                            "analysis, or <think> tags."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
            )
            model_used = model
            break
        except Exception as exc:
            print(f"  x {model} failed: {exc}")
            if model == BACKUP_MODEL:
                raise RuntimeError("Both main and backup models failed.") from exc
            print(f"  -> Falling back to {BACKUP_MODEL}...")

    raw = resp["choices"][0]["message"]["content"].strip()
    solutions = parse_solutions(raw)

    return {
        "metric":        metric,
        "value":         value,
        "unit":          METRIC_UNIT[metric],
        "province":      weather["province"],
        "forecast_time": (
            resolved_time.isoformat()
            if isinstance(resolved_time, datetime)
            else resolved_time
        ),
        "severity":      weather["severity"],    
        "description":   weather["description"], 
        "weather": {
            "type": weather["type"],
            "severity": weather["severity"],
            "alert_value": value,
            "description": weather["description"],
        },
        "model":         model_used,
        "is_backup":     model_used == BACKUP_MODEL,  
        "guideline_used": online_guidance,
        "verified_sources": verified_sources,
        "verified_sources_list": source_bundle["results"],
        "raw_solution":  raw,
        "solutions":     solutions,
    }

GOVERNMENT_METRIC_CONTEXT: Dict[str, str] = {
    "air_quality": (
        "Air Quality Index (AQI). "
        "AQI 0-50 = Good, 51-100 = Moderate, 101-150 = Unhealthy for Sensitive Groups, "
        "151-200 = Unhealthy, 201-300 = Very Unhealthy, 301+ = Hazardous."
    ),
    "temperature": (
        "Ambient temperature in °C. "
        "Extreme heat (>35°C) or extreme cold (<15°C) may trigger public health emergencies."
    ),
    "rain_probability": (
        "Probability of rainfall in %. "
        "High values (>70%) indicate flood or waterlogging risk. "
        "Very low values over extended periods indicate drought risk."
    ),
}
 
GOVERNMENT_POLICY_TYPES: Dict[str, List[str]] = {
    "air_quality": [
        "Emission regulation",
        "Urban greening",
        "Traffic management",
        "Industrial permit",
        "Public awareness campaign",
        "Renewable energy incentive",
    ],
    "temperature": [
        "Urban heat island mitigation",
        "Public cooling/warming center",
        "Green infrastructure",
        "Building energy code",
        "Emergency response protocol",
        "Climate adaptation plan",
    ],
    "rain_probability": [
        "Flood early warning system",
        "Drainage infrastructure",
        "Watershed management",
        "Emergency evacuation plan",
        "Water conservation policy",
        "Drought contingency plan",
    ],
}
 
 
def build_government_prompt(
    province: str,
    forecast_time: Any,
    metric: WeatherMetric,
    value: float,
    severity: str,
    description: str,
    online_guidance: str,
    verified_sources: str,
) -> str:
    time_label = format_prompt_time(forecast_time)
    metric_context = GOVERNMENT_METRIC_CONTEXT.get(metric, "")
    policy_types = ", ".join(GOVERNMENT_POLICY_TYPES.get(metric, []))
 
    return f"""
You are an environmental policy advisor generating actionable government recommendations.
 
Location: {province}, Vietnam
Time: {time_label}
 
Environmental Metric: {METRIC_TO_TYPE[metric]} ({metric_context})
Current Value: {value} {METRIC_UNIT[metric]}
Severity Level: {severity}
Situation Summary: {description}
 
Online Guidance Context:
{online_guidance}
 
Verified Online References:
{verified_sources}
 
Task:
Based ONLY on the online guidance context and verified references above, generate EXACTLY 3
government-level policy recommendations that authorities in {province} can realistically implement
to improve the environmental situation.
 
Target audience: Government officials, city planners, and policymakers.
Recommended policy types to consider (choose the most relevant): {policy_types}
 
Each recommendation must be:
- A concrete government ACTION (e.g. pass a regulation, launch a program, deploy infrastructure)
- Backed by evidence from the verified references above
- Specific to the current severity level ({severity}) and location ({province}, Vietnam)
- Actionable within a short-term (≤3 months) or medium-term (3–12 months) timeframe
 
Return ONLY plain text in this exact format (no extra text, no preamble):
 
SOLUTION 1
Action: [Specific government action — who does what, e.g. "City government bans diesel trucks from city center 7–9 AM and 5–7 PM on weekdays"]
Impact: [Why this action reduces the problem — cite the mechanism]
Improvement: [Expected measurable improvement, e.g. "Estimated 15–20% AQI reduction in city center within 3 months"]
Policy Type: [One of: {policy_types}]
Timeline: [short-term (≤3 months) or medium-term (3–12 months)]
Confidence: [High / Medium / Low — based on strength of evidence in the references]
Reference: [Name of the source document or organisation]
Reference URL: [Direct https:// link from the verified references above]
 
SOLUTION 2
Action: ...
Impact: ...
Improvement: ...
Policy Type: ...
Timeline: ...
Confidence: ...
Reference: ...
Reference URL: ...
 
SOLUTION 3
Action: ...
Impact: ...
Improvement: ...
Policy Type: ...
Timeline: ...
Confidence: ...
Reference: ...
Reference URL: ...
 
Strict rules:
- No generic advice (e.g. "raise awareness" alone is not enough — add specifics)
- No hallucinated sources or URLs
- No intro text or closing remarks
- No <think> tags
- Every field must be a non-empty string
- Every Reference URL must be a direct https:// link taken from the verified references above
- Keep each recommendation inside its own SOLUTION block
""".strip()
 
 
def _normalize_government_solution_item(item: Dict[str, Any], index: int) -> Dict[str, str]:
    """Extends _normalize_solution_item with extra government fields."""
    base = _normalize_solution_item(item, index)
    base["policy_type"] = str(
        item.get("policy_type") or item.get("policyType") or item.get("type") or ""
    ).strip()
    base["timeline"] = str(
        item.get("timeline") or item.get("timeframe") or ""
    ).strip()
    return base
 
 
def parse_government_solutions(raw_text: str) -> List[Dict[str, str]]:
    """
    Parses the government prompt output.
    Handles the extra Policy Type and Timeline fields on top of parse_solutions.
    """
    cleaned_text = raw_text.strip()
    cleaned_text = re.sub(
        r"<think>.*?</think>", "", cleaned_text, flags=re.IGNORECASE | re.DOTALL
    ).strip()
    cleaned_text = re.sub(
        r"^```(?:json)?\s*|\s*```$", "", cleaned_text, flags=re.IGNORECASE | re.DOTALL
    ).strip()
 
    # ── Try JSON first ──────────────────────────────────────────
    try:
        parsed = json.loads(cleaned_text)
        if isinstance(parsed, dict):
            parsed = parsed.get("solutions") or parsed.get("recommendations") or []
        if isinstance(parsed, list):
            normalized = [
                _normalize_government_solution_item(item, idx)
                for idx, item in enumerate(parsed[:3], start=1)
                if isinstance(item, dict)
            ]
            complete = [i for i in normalized if i["action"] and i["impact"]]
            if complete:
                return complete
    except json.JSONDecodeError:
        pass
 
    # ── Parse SOLUTION N blocks ─────────────────────────────────
    section_blocks = [
        block.strip()
        for block in re.split(
            r"(?im)^\s*(?:solution|recommendation)\s*\d+\s*:?\s*$", cleaned_text
        )
        if block.strip()
    ]
 
    parsed_items: List[Dict[str, str]] = []
    for index, block in enumerate(section_blocks, start=1):
        lines = [line.strip("-* \t") for line in block.splitlines() if line.strip()]
        fields: Dict[str, str] = {
            "id": str(index),
            "action": "",
            "impact": "",
            "improvement": "",
            "policy_type": "",
            "timeline": "",
            "confidence": "",
            "reference": "",
            "reference_url": "",
        }
 
        current_field = ""
        for line in lines:
            normalized_line = re.sub(r"^\d+[\).\s-]*", "", line).strip()
            if ":" not in normalized_line:
                if current_field and normalized_line:
                    fields[current_field] = f"{fields[current_field]} {normalized_line}".strip()
                continue
 
            key, value = normalized_line.split(":", 1)
            normalized_key = key.strip().lower().replace(" ", "_")
            value = value.strip()
 
            if normalized_key == "action":
                current_field = "action"; fields["action"] = value
            elif normalized_key in {"impact", "why_it_helps", "why", "reason"}:
                current_field = "impact"; fields["impact"] = value
            elif normalized_key in {"improvement", "expected_improvement"}:
                current_field = "improvement"; fields["improvement"] = value
            elif normalized_key in {"policy_type", "policytype", "type", "policy"}:
                current_field = "policy_type"; fields["policy_type"] = value
            elif normalized_key in {"timeline", "timeframe"}:
                current_field = "timeline"; fields["timeline"] = value
            elif normalized_key in {"confidence", "evidence_confidence"}:
                current_field = "confidence"; fields["confidence"] = value
            elif normalized_key in {"reference", "reference_source", "source"}:
                current_field = "reference"; fields["reference"] = value
            elif normalized_key in {"reference_url", "source_url", "url"}:
                current_field = "reference_url"; fields["reference_url"] = value
 
        if not fields["reference_url"]:
            fields["reference_url"] = extract_first_url(fields["reference"])
 
        if fields["action"] and fields["impact"]:
            parsed_items.append(fields)
        if len(parsed_items) == 3:
            break
 
    if parsed_items:
        return parsed_items
 
    # ── Fallback: reuse base parse_solutions ────────────────────
    base = parse_solutions(raw_text)
    for item in base:
        item.setdefault("policy_type", "")
        item.setdefault("timeline", "")
    return base
 
 
def generate_government_solutions(
    province: str,
    forecast_time: Optional[str],
    metric: WeatherMetric,
    alert_value: Optional[float] = None,
    severity: Optional[str] = None,
    description: Optional[str] = None,
    alert_type: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Identical pipeline to generate_solutions() but builds a government-targeted
    prompt that returns policy actions instead of general public advice.
    """
    api_key = get_groq_key("government")
 
    print(
        f"[GOV] Querying '{metric}' for {province} at "
        f"{forecast_time or 'latest available time'}..."
    )
 
    # ── Resolve weather context ─────────────────────────────────
    if alert_value is not None and forecast_time and severity and description:
        weather = {
            "id": None,
            "province": province,
            "type": alert_type or METRIC_TO_TYPE[metric],
            "severity": severity,
            "alert_value": float(alert_value),
            "forecast_time": forecast_time,
            "date": (
                datetime.fromisoformat(forecast_time.replace("Z", "+00:00")).strftime("%b %d, %Y")
                if isinstance(forecast_time, str)
                else ""
            ),
            "description": description,
        }
        print("[GOV] Using hazard context from request:", weather)
    else:
        weather = query_weather_context(province, forecast_time, metric)
 
    resolved_time = weather["forecast_time"]
    value = weather["alert_value"]
 
    # ── Fetch verified online sources (same as generate_solutions) ──
    source_bundle = get_verified_sources_data(metric, value)
    verified_sources = source_bundle["formatted_sources"]
    online_guidance = verified_sources
 
    print(f"[GOV]  -> {metric}: {value} {METRIC_UNIT[metric]}")
 
    # ── Build government-specific prompt ────────────────────────
    prompt = build_government_prompt(
        province=weather["province"],
        forecast_time=resolved_time,
        metric=metric,
        value=value,
        severity=weather["severity"],
        description=weather["description"],
        online_guidance=online_guidance,
        verified_sources=verified_sources,
    )
 
    # ── Call Groq with main + backup model fallback ─────────────
    resp = None
    model_used = GENERATION_MODEL
    for model in (GENERATION_MODEL, BACKUP_MODEL):
        try:
            print(f"[GOV] Generating 3 government solutions with {model}...")
            resp = call_groq_chat(
                api_key,
                model,
                [
                    {
                        "role": "system",
                        "content": (
                            "You are a senior environmental policy advisor to the Vietnamese government. "
                            "Return only the final answer. Do not reveal chain-of-thought, "
                            "analysis, or <think> tags."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0.3,   # slightly higher than 0.2 for richer policy diversity
                max_tokens=900,    # government actions need a bit more room
            )
            model_used = model
            break
        except Exception as exc:
            print(f"[GOV]   x {model} failed: {exc}")
            if model == BACKUP_MODEL:
                raise RuntimeError("[GOV] Both main and backup models failed.") from exc
            print(f"[GOV]   -> Falling back to {BACKUP_MODEL}...")
 
    raw = resp["choices"][0]["message"]["content"].strip()
    solutions = parse_government_solutions(raw)
 
    return {
        "metric":        metric,
        "value":         value,
        "unit":          METRIC_UNIT[metric],
        "province":      weather["province"],
        "forecast_time": (
            resolved_time.isoformat()
            if isinstance(resolved_time, datetime)
            else resolved_time
        ),
        "severity":      weather["severity"],
        "description":   weather["description"],
        "weather": {
            "type":        weather["type"],
            "severity":    weather["severity"],
            "alert_value": value,
            "description": weather["description"],
        },
        "model":          model_used,
        "is_backup":      model_used == BACKUP_MODEL,
        "guideline_used": online_guidance,
        "verified_sources": verified_sources,
        "verified_sources_list": source_bundle["results"],
        "raw_solution":   raw,
        "solutions":      solutions,          # list of dicts, each with policy_type + timeline
        "target_audience": "government",      # flag so the API consumer knows which mode was used
    }

if __name__ == "__main__":
    result = generate_solutions(PROVINCE, FORECAST_TIME, "temperature")

    print(f"\n{'=' * 50}")
    print(f"Metric : {result['metric']} = {result['value']} {result['unit']}")
    print(f"Province: {result['province']}  |  Time: {result['forecast_time']}")
    main_or_backup = "(backup)" if result["model"] == BACKUP_MODEL else "(main)"
    print(f"Model   : {result['model']} {main_or_backup}")
    print("=" * 50)
    for i, sol in enumerate(result["solutions"], 1):
        print(f"  {i}. {sol}")
    print()

    result = generate_government_solutions(PROVINCE, FORECAST_TIME, "air_quality")
 
    print(f"\n{'=' * 60}")
    print(f"[GOV] Metric : {result['metric']} = {result['value']} {result['unit']}")
    print(f"[GOV] Province: {result['province']}  |  Time: {result['forecast_time']}")
    print(f"[GOV] Severity: {result['severity']}")
    main_or_backup = "(backup)" if result["is_backup"] else "(main)"
    print(f"[GOV] Model   : {result['model']} {main_or_backup}")
    print("=" * 60)
    for i, sol in enumerate(result["solutions"], 1):
        print(f"\n  {i}. {sol['action']}")
        print(f"     Policy Type : {sol['policy_type']}")
        print(f"     Timeline    : {sol['timeline']}")
        print(f"     Impact      : {sol['impact']}")
        print(f"     Improvement : {sol['improvement']}")
        print(f"     Confidence  : {sol['confidence']}")
        print(f"     Reference   : {sol['reference']}")
        print(f"     URL         : {sol['reference_url']}")
    print()
