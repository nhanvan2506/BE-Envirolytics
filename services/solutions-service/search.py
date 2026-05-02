# web_search.py
# Live Web Retrieval for Evidence-based Environmental Solutions
#
# Install:
# pip install tavily-python python-dotenv
#
# .env
# TAVILY_API_KEY=your_key_here


import os
from typing import List, Dict, Any

from dotenv import load_dotenv
from tavily import TavilyClient

load_dotenv()


# =========================================================
# CONFIG
# =========================================================

TRUSTED_DOMAINS = [
    "who.int",
    "epa.gov",
    "cdc.gov",
    "noaa.gov",
    "wmo.int",
    "moh.gov.vn",
]

TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")

if not TAVILY_API_KEY:
    raise ValueError("Missing TAVILY_API_KEY in .env")

client = TavilyClient(api_key=TAVILY_API_KEY)


# =========================================================
# QUERY BUILDER
# =========================================================

def build_search_query(metric: str, value: float) -> str:
    """
    Build high-quality search query based on metric.
    """

    if metric == "air_quality":
        if value >= 150:
            return (
                f"AQI {value} unhealthy air quality recommendations "
                f"WHO EPA stay indoors PM2.5 protection guidelines"
            )

        return (
            f"AQI {value} air quality recommendations "
            f"WHO EPA health protection guidance"
        )

    if metric == "temperature":
        if value >= 40:
            return (
                f"Extreme heat {value} Celsius public health recommendations "
                f"WHO NOAA heat stroke prevention guidelines"
            )

        return (
            f"High temperature {value} Celsius heat safety recommendations "
            f"WHO NOAA hydration guidance"
        )

    if metric == "rain_probability":
        if value >= 80:
            return (
                f"Heavy rain storm preparedness recommendations "
                f"WMO severe weather safety guidelines"
            )

        return (
            f"Rain probability preparedness recommendations "
            f"WMO weather guidance"
        )

    return f"{metric} public safety recommendations"


# =========================================================
# SEARCH FUNCTION
# =========================================================

def search_guidelines(
    metric: str,
    value: float,
    max_results: int = 5
) -> List[Dict[str, Any]]:
    """
    Search trusted sources only.
    """

    query = build_search_query(metric, value)

    print(f"\nSearching web for: {query}\n")

    response = client.search(
        query=query,
        search_depth="advanced",
        max_results=max_results,
        include_answer=True,
        include_raw_content=False,
        include_domains=TRUSTED_DOMAINS,
        topic="general",
    )

    results = []

    for item in response.get("results", []):
        results.append({
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "content": item.get("content", ""),
            "score": item.get("score", 0),
        })

    return results


# =========================================================
# FORMAT FOR PROMPT
# =========================================================

def format_sources_for_prompt(
    search_results: List[Dict[str, Any]]
) -> str:
    """
    Convert search results into LLM-safe prompt context.
    """

    if not search_results:
        return "No verified sources found."

    lines = []

    for idx, item in enumerate(search_results, 1):
        lines.append(
            f"""
Source {idx}
Title: {item['title']}
Summary: {item['content']}
URL: {item['url']}
""".strip()
        )

    return "\n\n".join(lines)


# =========================================================
# FULL PIPELINE HELPER
# =========================================================

def get_verified_sources_data(
    metric: str,
    value: float,
    max_results: int = 5,
) -> Dict[str, Any]:
    """
    Full helper for solution_model.py.
    Returns both the raw source list and the prompt-ready formatted text.
    """

    results = search_guidelines(metric, value, max_results=max_results)
    formatted_sources = format_sources_for_prompt(results)

    return {
        "results": results,
        "formatted_sources": formatted_sources,
    }


def get_verified_sources(
    metric: str,
    value: float
) -> str:
    """
    Backward-compatible wrapper returning only formatted prompt context.
    """

    return get_verified_sources_data(metric, value)["formatted_sources"]

if __name__ == "__main__":
    metric = "air_quality"
    value = 178

    sources = get_verified_sources(metric, value)

    print("\n" + "=" * 80)
    print("VERIFIED SOURCES")
    print("=" * 80)
    print(sources)
    print("=" * 80)
