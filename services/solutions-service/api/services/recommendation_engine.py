from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.utils import timezone

from api.models import RecommendationPriority, ScenarioType

FEATURE_KEYWORDS = {
    "hydration": ["drink", "water", "hydrate", "fluid", "hydration"],
    "cooling": ["air conditioning", "fan", "cooling", "cool shower", "shade"],
    "avoid_heat": ["stay indoors", "avoid sun", "limit outdoor", "peak heat"],
    "protection": ["mask", "hat", "umbrella", "protective", "sunscreen"],
    "social": ["check on", "elderly", "children", "neighbors", "community"],
}

GENERAL_ACTION_KEYWORDS = ["monitor", "protect", "stay indoors", "avoid", "prepare"]

SCENARIO_TEMPLATES = {
    ScenarioType.AIR_QUALITY: [
        {
            "title": "Reduce outdoor exposure during polluted hours",
            "summary": "Shift outdoor activities away from peak pollution windows and keep indoor spaces sealed when air quality worsens.",
            "category": "exposure_reduction",
            "actions": [
                "Limit outdoor activity during the worst air-quality periods",
                "Keep windows closed when particulate concentration rises",
                "Use approved masks if travel cannot be postponed",
            ],
        },
        {
            "title": "Protect vulnerable household members first",
            "summary": "Prioritize children, elderly residents, and people with respiratory conditions when pollution levels spike.",
            "category": "vulnerable_groups",
            "actions": [
                "Move high-risk family members to cleaner indoor rooms",
                "Prepare medication and symptom check routines",
                "Reduce strenuous activity for vulnerable groups",
            ],
        },
        {
            "title": "Improve indoor air handling",
            "summary": "Use filtration, fans, and cleaning routines that reduce dust and airborne particles indoors.",
            "category": "indoor_air_quality",
            "actions": [
                "Use air purifiers or clean filters where available",
                "Wet-clean surfaces instead of dry sweeping",
                "Track AQI before ventilating rooms",
            ],
        },
        {
            "title": "Coordinate travel and school routines",
            "summary": "Delay non-essential trips and switch to safer commuting windows when the projected AQI is elevated.",
            "category": "mobility_planning",
            "actions": [
                "Reschedule outdoor errands to lower-risk periods",
                "Prepare alternative indoor activities for children",
                "Notify household members about travel changes",
            ],
        },
        {
            "title": "Monitor official alerts and trend changes",
            "summary": "Use verified forecast and air quality updates to adjust protective actions as conditions change.",
            "category": "situational_awareness",
            "actions": [
                "Refresh forecast dashboards regularly",
                "Escalate protection when AQI continues rising",
                "Document observed symptoms and response actions",
            ],
        },
    ],
    ScenarioType.RAINFALL: [
        {
            "title": "Avoid flood-prone roads and underpasses",
            "summary": "Heavy rainfall projections increase urban flooding risk, especially on low-lying routes.",
            "category": "mobility_safety",
            "actions": [
                "Reroute away from flood-prone streets",
                "Delay travel during peak rainfall windows",
                "Do not cross water-covered roads",
            ],
        },
        {
            "title": "Protect household drainage and entrances",
            "summary": "Prepare building access points before rainfall intensifies to reduce water ingress.",
            "category": "property_protection",
            "actions": [
                "Clear drains and gutters",
                "Use sandbags or barriers at low entrances",
                "Move valuables above ground level",
            ],
        },
        {
            "title": "Prepare rain-ready supplies",
            "summary": "Keep essential supplies ready for short disruptions in transport and power.",
            "category": "preparedness",
            "actions": [
                "Charge devices and backup batteries",
                "Prepare waterproof clothing and bags",
                "Store clean water and shelf-stable food",
            ],
        },
        {
            "title": "Use verified hydrometeorological alerts",
            "summary": "Coordinate decisions with the latest rainfall forecast and local warning channels.",
            "category": "situational_awareness",
            "actions": [
                "Track rainfall probability updates",
                "Share alerts with family members",
                "Escalate if localized flooding is reported nearby",
            ],
        },
        {
            "title": "Protect children and older adults during transit",
            "summary": "Travel disruption affects vulnerable residents first when streets become slippery or flooded.",
            "category": "vulnerable_groups",
            "actions": [
                "Arrange safer pickup plans",
                "Avoid unnecessary outdoor exposure",
                "Prepare dry clothing and medical essentials",
            ],
        },
    ],
    ScenarioType.TEMPERATURE: [
        {
            "title": "Hydrate frequently and reduce heat stress",
            "summary": "High temperature projections require steady hydration and workload reduction across the day.",
            "category": "heat_health",
            "actions": [
                "Drink water regularly even before feeling thirsty",
                "Pause strenuous activities during peak heat",
                "Monitor early heat-stress symptoms",
            ],
        },
        {
            "title": "Move activities out of peak heat windows",
            "summary": "Rescheduling outdoor work lowers exposure during the most dangerous periods.",
            "category": "schedule_planning",
            "actions": [
                "Work outdoors in early morning or evening",
                "Use shaded routes and rest stations",
                "Cancel non-essential midday trips",
            ],
        },
        {
            "title": "Improve cooling and ventilation indoors",
            "summary": "Cooler indoor conditions reduce cumulative heat exposure for households.",
            "category": "indoor_cooling",
            "actions": [
                "Use fans or cooling devices safely",
                "Close curtains against direct sunlight",
                "Take cool showers or use wet towels",
            ],
        },
        {
            "title": "Check on vulnerable neighbors and relatives",
            "summary": "Heat emergencies often escalate when elderly people or children remain unsupported.",
            "category": "community_support",
            "actions": [
                "Check on elderly residents during heat peaks",
                "Prepare emergency contacts for rapid support",
                "Prioritize children and people with chronic illness",
            ],
        },
        {
            "title": "Track heat-related warnings closely",
            "summary": "Real-time alerting supports faster escalation when heat intensity increases unexpectedly.",
            "category": "situational_awareness",
            "actions": [
                "Monitor the latest forecast updates",
                "Escalate protection if temperatures keep rising",
                "Document symptoms requiring medical attention",
            ],
        },
    ],
    ScenarioType.WIND_SPEED: [
        {
            "title": "Secure loose objects around homes and streets",
            "summary": "High wind projections can turn unsecured objects into hazards in dense urban areas.",
            "category": "property_protection",
            "actions": [
                "Bring loose outdoor items indoors",
                "Reinforce temporary structures and signage",
                "Keep balconies and rooftops clear",
            ],
        },
        {
            "title": "Avoid trees, scaffolding, and unstable structures",
            "summary": "Exposure near fragile structures becomes riskier as gust intensity increases.",
            "category": "personal_safety",
            "actions": [
                "Choose sheltered walking routes",
                "Delay non-essential travel during strong gusts",
                "Stay away from damaged utility poles and trees",
            ],
        },
        {
            "title": "Prepare for short power or transport disruptions",
            "summary": "Wind events can interrupt travel and local infrastructure with limited warning.",
            "category": "preparedness",
            "actions": [
                "Charge phones and emergency lights",
                "Keep backup communication options ready",
                "Review indoor shelter plans",
            ],
        },
        {
            "title": "Adjust vehicle and motorcycle travel behavior",
            "summary": "Two-wheel and high-profile vehicles are more exposed to sudden lateral gusts.",
            "category": "mobility_safety",
            "actions": [
                "Reduce speed on open roads and bridges",
                "Avoid carrying unstable cargo",
                "Postpone travel if gusts intensify quickly",
            ],
        },
        {
            "title": "Track escalating gust alerts",
            "summary": "Wind-speed updates help households react before local conditions become unsafe.",
            "category": "situational_awareness",
            "actions": [
                "Monitor wind and gust updates closely",
                "Escalate shelter plans when gusts strengthen",
                "Share official alerts with household members",
            ],
        },
    ],
}


def _coerce_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def text_contains_any(text: str, keywords: list[str]) -> bool:
    return any(keyword in text for keyword in keywords)


def extract_features(solution_text: str) -> dict[str, Any]:
    text = solution_text.lower()
    features = {
        "hydration": text_contains_any(text, FEATURE_KEYWORDS["hydration"]),
        "cooling": text_contains_any(text, FEATURE_KEYWORDS["cooling"]),
        "avoid_heat": text_contains_any(text, FEATURE_KEYWORDS["avoid_heat"]),
        "protection": text_contains_any(text, FEATURE_KEYWORDS["protection"]),
        "social": text_contains_any(text, FEATURE_KEYWORDS["social"]),
        "general_action": text_contains_any(text, GENERAL_ACTION_KEYWORDS),
    }
    category_scores = {
        category: sum(text.count(keyword) for keyword in keywords)
        for category, keywords in FEATURE_KEYWORDS.items()
    }
    best_category = max(category_scores, key=category_scores.get)
    if category_scores[best_category] == 0:
        best_category = "general"
    features["category"] = best_category
    return features


def score_by_features(features: dict[str, Any], temperature: float) -> dict[str, int]:
    impact = 4
    if features["hydration"]:
        impact += 2
    if features["cooling"]:
        impact += 2
    if features["avoid_heat"]:
        impact += 2
    if features["protection"]:
        impact += 1
    if features["social"]:
        impact += 1

    feasibility = 5 + (1 if features["general_action"] else 0) + (1 if features["protection"] else 0)
    coverage = 5 + (2 if features["social"] else 0) + (1 if features["protection"] else 0)
    urgency = 6
    if temperature >= 40:
        urgency = 10
    elif temperature >= 35:
        urgency = 8
    return {
        "impact": min(10, impact),
        "feasibility": min(10, feasibility),
        "cost": 3,
        "coverage": min(10, coverage),
        "urgency": urgency,
    }


def compute_score(scores: dict[str, Any]) -> float:
    cost_adjusted = 10 - scores["cost"]
    score = (
        0.4 * scores["impact"]
        + 0.2 * scores["feasibility"]
        + 0.2 * scores["urgency"]
        + 0.1 * scores["coverage"]
        + 0.1 * cost_adjusted
    )
    return round(score * 10, 2)


def assign_priority(score: float) -> str:
    if score >= 75:
        return RecommendationPriority.HIGH
    if score >= 50:
        return RecommendationPriority.MEDIUM
    return RecommendationPriority.LOW


def _apply_percentage_override(current_value: Any, delta_pct: Any) -> float:
    base_value = _coerce_float(current_value)
    percentage = _coerce_float(delta_pct)
    return round(base_value * (1 + percentage / 100), 2)


def merge_forecast_inputs(
    scenario_type: str,
    forecast_payload: dict[str, Any],
    scenario_overrides: dict[str, Any],
) -> dict[str, Any]:
    merged = dict(forecast_payload)
    overrides = scenario_overrides or {}
    merged.update({key: value for key, value in overrides.items() if not key.endswith("_delta_pct")})

    if scenario_type == ScenarioType.AIR_QUALITY:
        if "pm25_delta_pct" in overrides and "pm25" in merged:
            merged["pm25_projected"] = _apply_percentage_override(merged.get("pm25"), overrides["pm25_delta_pct"])
        if "pm10_delta_pct" in overrides and "pm10" in merged:
            merged["pm10_projected"] = _apply_percentage_override(merged.get("pm10"), overrides["pm10_delta_pct"])
    elif scenario_type == ScenarioType.TEMPERATURE:
        if "temperature_delta_pct" in overrides and "temperature" in merged:
            merged["temperature_projected"] = _apply_percentage_override(merged.get("temperature"), overrides["temperature_delta_pct"])
    elif scenario_type == ScenarioType.RAINFALL:
        if "rainfall_delta_pct" in overrides and "rainfall_mm" in merged:
            merged["rainfall_projected"] = _apply_percentage_override(merged.get("rainfall_mm"), overrides["rainfall_delta_pct"])
    elif scenario_type == ScenarioType.WIND_SPEED:
        if "wind_speed_delta_pct" in overrides and "wind_speed" in merged:
            merged["wind_speed_projected"] = _apply_percentage_override(merged.get("wind_speed"), overrides["wind_speed_delta_pct"])

    return merged


def compute_severity(scenario_type: str, inputs_used: dict[str, Any]) -> float:
    if scenario_type == ScenarioType.AIR_QUALITY:
        pm25 = max(_coerce_float(inputs_used.get("pm25_projected", inputs_used.get("pm25"))), 0.0)
        pm10 = max(_coerce_float(inputs_used.get("pm10_projected", inputs_used.get("pm10"))), 0.0)
        aqi = max(_coerce_float(inputs_used.get("aqi")), 0.0)
        return min(1.0, max(pm25 / 180, pm10 / 250, aqi / 200))
    if scenario_type == ScenarioType.RAINFALL:
        rainfall_mm = max(_coerce_float(inputs_used.get("rainfall_projected", inputs_used.get("rainfall_mm"))), 0.0)
        rain_probability = max(_coerce_float(inputs_used.get("rain_probability")), 0.0)
        return min(1.0, max(rainfall_mm / 100, rain_probability / 100))
    if scenario_type == ScenarioType.WIND_SPEED:
        wind_speed = max(_coerce_float(inputs_used.get("wind_speed_projected", inputs_used.get("wind_speed"))), 0.0)
        wind_gust = max(_coerce_float(inputs_used.get("wind_gust")), 0.0)
        return min(1.0, max(wind_speed / 25, wind_gust / 35))
    temperature = max(_coerce_float(inputs_used.get("temperature_projected", inputs_used.get("temperature"))), 0.0)
    return min(1.0, temperature / 45)


def _build_rationale(summary: str, severity: float, score: float) -> str:
    if severity >= 0.8:
        return f"High-risk conditions increase the expected benefit of this action, supporting a priority score of {score}."
    if severity >= 0.5:
        return f"Projected conditions justify early preventive action with balanced feasibility and impact at score {score}."
    return f"This action remains useful as a low-cost preventive measure under moderate projected conditions, with score {score}."


def generate_recommendation_bundle(
    *,
    region_name: str,
    region_id: int,
    forecast_time,
    scenario_type: str,
    time_range: str,
    forecast_payload: dict[str, Any],
    scenario_overrides: dict[str, Any],
) -> dict[str, Any]:
    inputs_used = merge_forecast_inputs(scenario_type, forecast_payload, scenario_overrides)
    severity = compute_severity(scenario_type, inputs_used)
    temperature = _coerce_float(
        inputs_used.get("temperature_projected", inputs_used.get("temperature")),
        default=30.0,
    )
    cards = []

    for index, template in enumerate(SCENARIO_TEMPLATES[scenario_type], start=1):
        feature_text = " ".join([template["summary"], *template["actions"]])
        features = extract_features(feature_text)
        scores = score_by_features(features, temperature)
        base_score = compute_score(scores)
        tuned_score = round(min(99.0, max(35.0, base_score + severity * 15 - index * 1.5)), 2)
        cards.append(
            {
                "rank": index,
                "title": template["title"],
                "summary": template["summary"],
                "category": template["category"],
                "priority": assign_priority(tuned_score),
                "score": Decimal(str(tuned_score)),
                "rationale": _build_rationale(template["summary"], severity, tuned_score),
                "actions": template["actions"],
                "inputs_used": inputs_used,
                "trace": {
                    "generator_model": "rule-based-v1",
                    "judge_model": None,
                    "severity": round(severity, 4),
                    "scenario_type": scenario_type,
                },
            }
        )

    cards.sort(key=lambda item: (-float(item["score"]), item["rank"]))
    for new_rank, card in enumerate(cards, start=1):
        card["rank"] = new_rank

    return {
        "cards": cards,
        "traces": [
            {
                "trace_type": "GENERATOR",
                "provider_name": "internal",
                "model_name": "rule-based-v1",
                "status": "COMPLETED",
                "latency_ms": 0.0,
                "input_payload": {
                    "region_id": region_id,
                    "region_name": region_name,
                    "forecast_time": forecast_time.isoformat(),
                    "scenario_type": scenario_type,
                    "time_range": time_range,
                    "forecast_payload_keys": sorted(forecast_payload.keys()),
                    "override_keys": sorted((scenario_overrides or {}).keys()),
                },
                "output_payload": {
                    "card_count": len(cards),
                    "generated_at": timezone.now().isoformat(),
                },
                "error_message": "",
            }
        ],
        "generation_metadata": {
            "generator": "rule-based-v1",
            "severity": round(severity, 4),
            "card_count": len(cards),
            "scenario_type": scenario_type,
            "time_range": time_range,
            "generated_at": timezone.now().isoformat(),
        },
        "raw_response": {
            "region_id": region_id,
            "region_name": region_name,
            "forecast_time": forecast_time.isoformat(),
            "scenario_type": scenario_type,
            "time_range": time_range,
            "inputs_used": inputs_used,
            "cards": [
                {
                    "rank": card["rank"],
                    "title": card["title"],
                    "priority": card["priority"],
                    "score": float(card["score"]),
                }
                for card in cards
            ],
        },
    }
