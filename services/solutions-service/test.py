# =========================
# INSTALL FIRST (if needed)
# pip install sentence-transformers python-dotenv requests
# =========================

import requests
import os
import json
import time
from typing import Any, Dict
from dotenv import load_dotenv

# =========================
# 1. LOAD API KEY
# =========================
load_dotenv()
api_key = os.getenv("OPEN_ROUTER_KEY_HOCHIMINH")

url = "https://openrouter.ai/api/v1/chat/completions"
headers = {
    "Authorization": f"Bearer {api_key}",
    "Content-Type": "application/json"
}

# =========================
# 2. WEATHER INPUT
# =========================
weather = {
    "temperature": 2,
    "humidity": 100
}

# =========================
# 3. LLM → GENERATE SOLUTIONS
# =========================
prompt = f"""
In Ho Chi Minh City, Vietnam
Temperature: {weather['temperature']}°C
Humidity: {weather['humidity']}%

Generate 3 practical solutions for civilians.

Return ONLY valid JSON. No explanation, no text outside JSON.

Format:
[
  {{"solution": "..."}},
  {{"solution": "..."}},
  {{"solution": "..."}}
]
"""

data = {
    "model": "qwen/qwen3.6-plus-preview:free",
    "messages": [{"role": "user", "content": prompt}]
}

response = requests.post(url, headers=headers, json=data)
result = response.json()

try:
    solutions = json.loads(result["choices"][0]["message"]["content"])
except Exception as e:
    print("Error parsing LLM output:", e)
    print(result)
    exit()

# =========================
# 3.5 LLM-AS-JUDGE (Optional Evaluation)
# =========================
USE_LLM_JUDGE = True  

def extract_json_from_text(text: str) -> Any:
    """Extract JSON from text, handling incomplete or malformed JSON."""
    if text is None:
        return None
    
    # First try: direct JSON parse
    try:
        return json.loads(text)
    except Exception:
        pass
    
    # Second try: find JSON object/array in text
    for start_char, end_char in (("{" , "}"), ("[", "]")):
        s = text.find(start_char)
        e = text.rfind(end_char)
        if s != -1 and e != -1 and e > s:
            try:
                return json.loads(text[s:e+1])
            except Exception:
                pass
    
    # Third try: regex extraction for JSON-like content
    import re
    # Try to find JSON object
    json_pattern = r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}'
    matches = re.findall(json_pattern, text, re.DOTALL)
    for match in matches:
        try:
            return json.loads(match)
        except Exception:
            pass
    
    return None


def llm_judge_solution(solution_text: str, weather: Dict[str, Any], model: str = None, max_retries: int = 2) -> Any:
    """Use LLM as judge to evaluate a solution.
    
    Scores the solution on: Impact, Feasibility, Cost, Coverage, Urgency
    Returns JSON with scores and priority, or None on failure.
    """
    if model is None:
        model = data.get("model")

    system = (
        "You are an objective, concise judge. Score the provided solution against the "
        "rubric and return ONLY valid JSON that adheres to the requested schema."
    )

    user = f"""Weather context:
Temperature: {weather['temperature']} C
Humidity: {weather['humidity']}%

Solution:
'{solution_text}'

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

Return ONLY this JSON object (no extra text):
{{
  "impact": int,
  "feasibility": int,
  "cost": int,
  "coverage": int,
  "urgency": int,
  "overall_score": float,
  "priority": "High|Medium|Low",
  "rationale": "one-sentence justification (max 40 words)"
}}
"""

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user}
        ],
        "temperature": 0.0,
        "max_tokens": 400,
    }

    for attempt in range(max_retries + 1):
        resp = None
        try:
            resp = requests.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            resp_data = resp.json()
            if "choices" in resp_data and len(resp_data["choices"]) > 0:
                text = resp_data["choices"][0].get("message", {}).get("content")
            else:
                text = str(resp_data)
        except Exception as e:
            text = resp.text if resp and hasattr(resp, 'text') else str(e)

        parsed = extract_json_from_text(text)
        if parsed is not None:
            return parsed
        
        # Debug: show what we got
        if attempt < max_retries:
            print(f"  [Attempt {attempt+1}] Failed to parse JSON, retrying...")
            print(f"  Response preview: {str(text)[:200]}...")

        time.sleep(0.5 * (attempt + 1))

    print(f"LLM judge failed to return JSON")
    return None

# =========================
# 4. FEATURE ENGINEERING
# =========================
FEATURE_KEYWORDS = {
    "hydration": [
        "drink", "water", "hydrate", "fluid", "fluid replacement", "hydration"
    ],
    "cooling": [
        "air conditioning", "ac", "fan", "cooling center", "cool shower", "cold shower",
        "cooling", "cool water", "air conditioner", "mist"
    ],
    "avoid_heat": [
        "stay indoors", "avoid sun", "seek shade", "limit outdoor",
        "avoid heat", "sun exposure", "peak heat", "stay inside", "indoors"
    ],
    "protection": [
        "hat", "umbrella", "light clothing", "protective clothing", "sunscreen",
        "cover skin", "long sleeves"
    ],
    "social": [
        "check on", "vulnerable", "elderly", "children", "neighbors", "community",
        "family", "help others"
    ]
}

HIGH_COST_KEYWORDS = [
    "air conditioning", "ac", "cooling center", "generator", "buy", "purchase", "install"
]
MEDIUM_COST_KEYWORDS = [
    "fan", "electricity", "cooler", "powered", "air cooler"
]
LOW_COST_KEYWORDS = [
    "water", "drink", "rest", "shade", "light clothing", "hat", "umbrella",
    "indoors", "stay inside", "cold shower", "wet towel", "hydration"
]

GENERAL_ACTION_KEYWORDS = [
    "drink", "water", "humidity", "stay indoors", "avoid sun", "shade", "rest"
]


def text_contains_any(text, keywords):
    return any(keyword in text for keyword in keywords)


def extract_features(solution):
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


# =========================
# 5. FEATURE-BASED SCORING
# =========================
def score_by_features(features, temp):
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

    scores = {
        "impact": impact,
        "feasibility": feasibility,
        "cost": cost,
        "coverage": coverage,
        "urgency": urgency,
    }
    return scores


# =========================
# 6. MCDM SCORING
# =========================
def compute_score(s):
    cost_adj = 10 - s["cost"]

    score = (
        0.4 * s["impact"] +
        0.2 * s["feasibility"] +
        0.2 * s["urgency"] +
        0.1 * s["coverage"] +
        0.1 * cost_adj
    )
    return round(score * 10, 2)


def assign_priority(score):
    if score >= 75:
        return "High"
    elif score >= 50:
        return "Medium"
    return "Low"


# =========================
# 7. FULL PIPELINE
# =========================
results = []

for s in solutions:
    text = s.get("solution", "")
    features = extract_features(text)
    scores = score_by_features(features, weather["temperature"])

    result = {
        "solution": text,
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
        **scores
    }

    result["score"] = compute_score(result)
    result["priority"] = assign_priority(result["score"])

    # LLM-as-judge evaluation (optional)
    if USE_LLM_JUDGE:
        print(f"Judging solution {len(results) + 1}/3...", flush=True)
        judge = llm_judge_solution(text, weather)
        if judge:
            result["llm_judge"] = judge
            try:
                result["score_llm"] = float(judge.get("overall_score", 0))
            except Exception:
                result["score_llm"] = 0
            result["priority_llm"] = judge.get("priority", "Low")
        else:
            result["score_llm"] = None
            result["priority_llm"] = None

    results.append(result)

# Sort best → worst using LLM score if available, else rule-based score
if USE_LLM_JUDGE:
    results = sorted(results, key=lambda x: (x.get("score_llm") or 0), reverse=True)
else:
    results = sorted(results, key=lambda x: x["score"], reverse=True)

print("\n" + "="*50)
print("EVALUATION RESULTS")
print(f"Evaluation Mode: {'LLM Judge' if USE_LLM_JUDGE else 'Rule-Based Scoring'}")
print("="*50 + "\n")
print(json.dumps(results, indent=2, ensure_ascii=False))