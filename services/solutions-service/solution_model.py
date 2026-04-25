import os
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional

import requests
from dotenv import load_dotenv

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

def get_groq_key() -> str:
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


def build_prompt(
    province: str,
    forecast_time: Any,
    metric: WeatherMetric,
    value: Any,
) -> str:
    unit = METRIC_UNIT[metric]
    time_label = format_prompt_time(forecast_time)
    label = metric.replace("_", " ").title()

    context_lines = {
        "temperature": (
            f"Current {label}: {value}{unit}\n"
            "This may indicate extreme heat or cold conditions."
        ),
        "air_quality": (
            f"Current {label}: {value} {unit}\n"
            "Higher AQI values indicate more polluted air and greater health risk."
        ),
    }

    return f"""
In {province}, Vietnam at {time_label}
{context_lines[metric]}

Generate EXACTLY 3 practical solutions for civilians to respond to this condition.
Do not include reasoning, analysis, explanation, intro text, or <think> tags.
Return plain text only as a numbered list with exactly 3 short items.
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
    api_key = get_groq_key()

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

    print(f"  -> {metric}: {value} {METRIC_UNIT[metric]}")
    prompt = build_prompt(weather["province"], resolved_time, metric, value)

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
    solutions = split_solutions(raw)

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
        "model":         model_used,
        "is_backup":     model_used == BACKUP_MODEL,  
        "raw_solution":  raw,
        "solutions":     solutions,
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
