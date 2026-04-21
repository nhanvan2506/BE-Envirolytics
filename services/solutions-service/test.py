import json
import os
import re
import time
import unicodedata
from datetime import datetime
from typing import Any, Dict, List
import sqlalchemy
import requests
from dotenv import load_dotenv

load_dotenv()


def normalize_province_name(province_name: str) -> str:
    """Convert province names like 'Ho Chi Minh' to 'HOCHIMINH'."""
    normalized = unicodedata.normalize("NFKD", province_name)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    return "".join(char for char in ascii_text.upper() if char.isalnum())


def get_groq_key() -> str:
    env_key = "GROQ_API_KEY"
    api_key = os.getenv(env_key) or os.getenv("GROQ_API_KEY_TEST")

    if not api_key:
        raise ValueError(
            f"Missing Groq API key. Expected `{env_key}` or fallback `GROQ_API_KEY_TEST`."
        )

    return api_key


def format_prompt_time(value: Any) -> str:
    """Format a DB timestamp or datetime for the prompt."""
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
    max_tokens: int = 800,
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
        details = response.text.strip()
        raise requests.HTTPError(
            f"{exc}. Response from Groq: {details}",
            response=response,
        ) from exc

    data = response.json()
    if "choices" not in data:
        raise ValueError(f"Unexpected Groq response for model `{model}`: {data}")

    return data


def split_solutions(raw_text: str) -> List[str]:
    lines = []
    for line in raw_text.splitlines():
        cleaned = line.strip()
        if not cleaned:
            continue
        cleaned = re.sub(r"^\d+[\).\-\s]+", "", cleaned).strip()
        cleaned = re.sub(r"^[-*]\s+", "", cleaned).strip()
        if cleaned:
            lines.append(cleaned)

    if len(lines) >= 5:
        return lines[:5]

    blocks = [
        block.strip(" \n\r\t-*")
        for block in re.split(r"\n\s*\n", raw_text)
        if block.strip()
    ]
    if len(blocks) >= 5:
        return blocks[:5]

    return lines or blocks


def generate_solutions_from_model(
    api_key: str,
    model: str,
    prompt: str,
) -> Dict[str, Any]:
    max_tokens = 256 if "prompt-guard" in model else 800
    result = call_groq_chat(
        api_key=api_key,
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.2,
        max_tokens=max_tokens,
    )
    raw_solution = result["choices"][0]["message"]["content"].strip()
    if not raw_solution:
        raise ValueError(f"Model `{model}` returned an empty response.")

    solutions = split_solutions(raw_solution)
    if not solutions:
        raise ValueError(f"Model `{model}` returned no parseable solutions.")

    return {
        "model": model,
        "raw_solution": raw_solution,
        "solutions": solutions,
    }


def extract_json_from_text(text: str) -> Any:
    """Extract JSON from text, handling incomplete or malformed JSON."""
    if text is None:
        return None

    try:
        return json.loads(text)
    except Exception:
        pass

    for start_char, end_char in (("{", "}"), ("[", "]")):
        start_index = text.find(start_char)
        end_index = text.rfind(end_char)
        if start_index != -1 and end_index != -1 and end_index > start_index:
            try:
                return json.loads(text[start_index : end_index + 1])
            except Exception:
                pass

    json_pattern = r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}"
    matches = re.findall(json_pattern, text, re.DOTALL)
    for match in matches:
        try:
            return json.loads(match)
        except Exception:
            pass

    return None


def parse_judge_plaintext(text: str) -> Dict[str, Any]:
    parsed: Dict[str, Any] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        parsed[key.strip().lower().replace(" ", "_")] = value.strip()
    return parsed


def llm_judge_solution(
    api_key: str,
    solution_text: str,
    weather: Dict[str, Any],
    model: str,
    max_retries: int = 2,
) -> Any:
    """Use a Groq-hosted LLM as judge to evaluate a candidate solution set."""
    if "prompt-guard" in model:
        raise ValueError(
            f"Model `{model}` is a Prompt Guard safety classifier with a 512-token window, "
            "so it is not suitable for this scoring/judging prompt."
        )

    system = "You are an evaluator for civilian weather-response solutions. Return only the requested evaluation."

    user = f"""Weather context:
Temperature: {weather['temperature']} C
Rain Probability: {weather['rain_probability']}%

Candidate solutions:
{solution_text}

Rubric and output format:
- Score each criterion on integer scale 1-10 (higher is better).
  * Impact: positive effect on safety/wellbeing.
  * Feasibility: how feasible for civilians (resources, skills).
  * Cost: 1=very expensive, 10=very low cost (higher means cheaper/easier).
  * Coverage: how many affected people/groups this applies to.
  * Urgency: how time-sensitive the action is.

- Compute overall_score (0-100) as weighted sum:
  overall = 0.4*Impact + 0.2*Feasibility + 0.2*Urgency + 0.1*Coverage + 0.1*(10-Cost)
- Priority: "High" if overall_score >=75, "Medium" if >=50 else "Low".

Return the evaluation as plain text using this exact layout:
Impact: <1-10>
Feasibility: <1-10>
Cost: <1-10>
Coverage: <1-10>
Urgency: <1-10>
Overall Score: <0-100>
Priority: <High/Medium/Low>
Rationale: <one sentence, max 30 words>
"""

    for attempt in range(max_retries + 1):
        try:
            resp_data = call_groq_chat(
                api_key=api_key,
                model=model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=0.0,
                max_tokens=400,
            )
            text = resp_data["choices"][0]["message"]["content"].strip()
        except Exception as exc:
            text = str(exc)

        parsed = extract_json_from_text(text)
        if parsed is not None:
            return parsed

        if text:
            parsed_text = parse_judge_plaintext(text)
            return parsed_text if parsed_text else text

        if attempt < max_retries:
            print(f"  [Attempt {attempt + 1}] Empty judge response, retrying...")
        time.sleep(0.5 * (attempt + 1))

    print("LLM judge failed to return usable output")
    return None


FEATURE_KEYWORDS = {
    "hydration": [
        "drink",
        "water",
        "hydrate",
        "fluid",
        "fluid replacement",
        "hydration",
    ],
    "cooling": [
        "air conditioning",
        "ac",
        "fan",
        "cooling center",
        "cool shower",
        "cold shower",
        "cooling",
        "cool water",
        "air conditioner",
        "mist",
    ],
    "avoid_heat": [
        "stay indoors",
        "avoid sun",
        "seek shade",
        "limit outdoor",
        "avoid heat",
        "sun exposure",
        "peak heat",
        "stay inside",
        "indoors",
    ],
    "protection": [
        "hat",
        "umbrella",
        "light clothing",
        "protective clothing",
        "sunscreen",
        "cover skin",
        "long sleeves",
    ],
    "social": [
        "check on",
        "vulnerable",
        "elderly",
        "children",
        "neighbors",
        "community",
        "family",
        "help others",
    ],
}

HIGH_COST_KEYWORDS = [
    "air conditioning",
    "ac",
    "cooling center",
    "generator",
    "buy",
    "purchase",
    "install",
]
MEDIUM_COST_KEYWORDS = ["fan", "electricity", "cooler", "powered", "air cooler"]
LOW_COST_KEYWORDS = [
    "water",
    "drink",
    "rest",
    "shade",
    "light clothing",
    "hat",
    "umbrella",
    "indoors",
    "stay inside",
    "cold shower",
    "wet towel",
    "hydration",
]

GENERAL_ACTION_KEYWORDS = [
    "drink",
    "water",
    "humidity",
    "stay indoors",
    "avoid sun",
    "shade",
    "rest",
]


def text_contains_any(text: str, keywords: List[str]) -> bool:
    return any(keyword in text for keyword in keywords)


def extract_features(solution: str) -> Dict[str, Any]:
    text = solution.lower()

    features = {
        "hydration": text_contains_any(text, FEATURE_KEYWORDS["hydration"]),
        "cooling": text_contains_any(text, FEATURE_KEYWORDS["cooling"]),
        "avoid_heat": text_contains_any(text, FEATURE_KEYWORDS["avoid_heat"]),
        "protection": text_contains_any(text, FEATURE_KEYWORDS["protection"]),
        "social": text_contains_any(text, FEATURE_KEYWORDS["social"]),
        "general_action": text_contains_any(text, GENERAL_ACTION_KEYWORDS),
        "high_cost": text_contains_any(text, HIGH_COST_KEYWORDS),
        "medium_cost": text_contains_any(text, MEDIUM_COST_KEYWORDS),
        "low_cost": text_contains_any(text, LOW_COST_KEYWORDS),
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


def score_by_features(features: Dict[str, Any], temp: int) -> Dict[str, int]:
    impact = 4
    if features["hydration"]:
        impact += 3
    if features["cooling"]:
        impact += 3
    if features["avoid_heat"]:
        impact += 2
    if features["protection"]:
        impact += 1
    if features["social"]:
        impact += 1
    impact = min(10, impact)

    feasibility = 4
    if features["general_action"]:
        feasibility += 2
    if features["hydration"] or features["avoid_heat"]:
        feasibility += 2
    if features["protection"] or features["social"]:
        feasibility += 1
    if features["high_cost"]:
        feasibility -= 2
    elif features["low_cost"]:
        feasibility += 1
    feasibility = max(1, min(10, feasibility))

    if features["high_cost"]:
        cost = 8
    elif features["medium_cost"]:
        cost = 5
    elif features["low_cost"]:
        cost = 2
    else:
        cost = 4

    coverage = 5
    if features["hydration"] or features["avoid_heat"]:
        coverage += 3
    if features["cooling"]:
        coverage += 2
    if features["protection"]:
        coverage += 1
    if features["social"]:
        coverage += 1
    coverage = min(10, coverage)

    if temp >= 40:
        urgency = 10
    elif temp >= 35:
        urgency = 8
    else:
        urgency = 6

    return {
        "impact": impact,
        "feasibility": feasibility,
        "cost": cost,
        "coverage": coverage,
        "urgency": urgency,
    }


def compute_score(scores: Dict[str, Any]) -> float:
    cost_adj = 10 - scores["cost"]
    score = (
        0.4 * scores["impact"]
        + 0.2 * scores["feasibility"]
        + 0.2 * scores["urgency"]
        + 0.1 * scores["coverage"]
        + 0.1 * cost_adj
    )
    return round(score * 10, 2)


def assign_priority(score: float) -> str:
    if score >= 75:
        return "High"
    if score >= 50:
        return "Medium"
    return "Low"


def get_final_score(result: Dict[str, Any]) -> float:
    llm_score = result.get("score_llm")
    if isinstance(llm_score, (int, float)) and llm_score > 0:
        return float(llm_score)
    return float(result["score"])


current_province = "Ho Chi Minh"
forecast_time = "2026-04-04 13:00:00"
groq_api_key = get_groq_key()

generation_models = [
    "moonshotai/kimi-k2-instruct-0905",
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "moonshotai/kimi-k2-instruct",
]
judge_model = os.getenv("GROQ_JUDGE_MODEL", "llama-3.1-8b-instant")
USE_LLM_JUDGE = True

weather = {
    "temperature": 2,
    "rain_probability": 5,
}

prompt = f"""
In {current_province}, Vietnam at {format_prompt_time(forecast_time)}
Temperature: {weather['temperature']}C
Rain Probability: {weather['rain_probability']}%

Generate EXACTLY 5 solutions for civilians.

Return plain text only as a numbered list with exactly 5 items.
""".strip()

solution_sets = []
for generation_model in generation_models:
    print(f"Generating solutions with {generation_model}...", flush=True)
    try:
        solution_sets.append(
            generate_solutions_from_model(groq_api_key, generation_model, prompt)
        )
    except Exception as exc:
        print(f"Generation failed for {generation_model}: {exc}")

if not solution_sets:
    raise RuntimeError("All generation models failed. No solutions to evaluate.")

results = []

for index, solution_set in enumerate(solution_sets, start=1):
    text = solution_set["raw_solution"]
    features = extract_features(text)
    scores = score_by_features(features, weather["temperature"])

    result = {
        "generator_model": solution_set["model"],
        "solution": text,
        "solutions": solution_set["solutions"],
        "category": features["category"],
        "features": {
            "hydration": features["hydration"],
            "cooling": features["cooling"],
            "avoid_heat": features["avoid_heat"],
            "protection": features["protection"],
            "social": features["social"],
            "general_action": features["general_action"],
            "high_cost": features["high_cost"],
            "medium_cost": features["medium_cost"],
            "low_cost": features["low_cost"],
        },
        **scores,
    }

    result["score"] = compute_score(result)
    result["priority"] = assign_priority(result["score"])

    if USE_LLM_JUDGE:
        print(
            f"Judging solution set {index}/{len(solution_sets)} with {judge_model}...",
            flush=True,
        )
        judge = llm_judge_solution(
            groq_api_key,
            text,
            weather,
            judge_model,
        )
        if judge:
            result["llm_judge"] = judge
            if isinstance(judge, dict):
                try:
                    result["score_llm"] = float(
                        judge.get("overall_score")
                        or judge.get("overallscore")
                        or 0
                    )
                except Exception:
                    result["score_llm"] = 0
                result["priority_llm"] = judge.get("priority", "Low")
            else:
                result["score_llm"] = None
                result["priority_llm"] = None
        else:
            result["score_llm"] = None
            result["priority_llm"] = None

    results.append(result)

if USE_LLM_JUDGE:
    results = sorted(results, key=get_final_score, reverse=True)
else:
    results = sorted(results, key=get_final_score, reverse=True)

for rank, result in enumerate(results, start=1):
    result["rank"] = rank
    result["final_score"] = get_final_score(result)

model_ranking = [
    {
        "rank": result["rank"],
        "model": result["generator_model"],
        "final_score": result["final_score"],
        "rule_based_score": result["score"],
        "llm_judge_score": result.get("score_llm"),
        "priority": result.get("priority_llm") or result["priority"],
    }
    for result in results
]

print("\n" + "=" * 50)
print("EVALUATION RESULTS")
print(f"Evaluation Mode: {'LLM Judge' if USE_LLM_JUDGE else 'Rule-Based Scoring'}")
print(f"Generator Models: {', '.join(generation_models)}")
print(f"Judge Model: {judge_model}")
print("=" * 50 + "\n")
print("MODEL RANKING")
print(json.dumps(model_ranking, indent=2, ensure_ascii=False))
print()
print(json.dumps(results, indent=2, ensure_ascii=False))
