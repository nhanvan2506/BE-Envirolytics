# search.py
# Live Web Retrieval for Evidence-based Environmental Solutions
#
# Install:
# pip install tavily-python python-dotenv
#
# .env
# TAVILY_API_KEY_TEST=your_civilian_key_here
# TAVILY_API_KEY_TEST2=your_government_key_here

import os
from typing import List, Dict, Any, Literal

from dotenv import load_dotenv
from tavily import TavilyClient

load_dotenv()


# =========================================================
# CONFIG
# =========================================================

SearchTarget = Literal["civilian", "government"]

TRUSTED_DOMAINS = [
    "who.int",
    "epa.gov",
    "cdc.gov",
    "noaa.gov",
    "wmo.int",
    "moh.gov.vn",
]

# Extra domains relevant for government policy evidence
GOVERNMENT_TRUSTED_DOMAINS = [
    *TRUSTED_DOMAINS,
    "unep.org",
    "worldbank.org",
    "oecd.org",
    "iea.org",
    "c40.org",
    "ipcc.ch",
    "monre.gov.vn",       # Vietnam Ministry of Natural Resources & Environment
    "mpi.gov.vn",         # Vietnam Ministry of Planning & Investment
]


def _get_tavily_client(target: SearchTarget = "civilian") -> TavilyClient:
    if target == "government":
        api_key = os.getenv("TAVILY_API_KEY") or os.getenv("TAVILY_API_KEY_TEST2")
        if not api_key:
            raise ValueError("Missing TAVILY_API_KEY or TAVILY_API_KEY_TEST2 in .env")
    else:
        api_key = os.getenv("TAVILY_API_KEY") or os.getenv("TAVILY_API_KEY_TEST")
        if not api_key:
            raise ValueError("Missing TAVILY_API_KEY or TAVILY_API_KEY_TEST in .env")
    return TavilyClient(api_key=api_key)


# =========================================================
# QUERY BUILDER — CIVILIAN
# =========================================================

def build_search_query(metric: str, value: float) -> str:
    """
    Build a high-quality civilian-focused search query.
    Adds quantified outcome terms so the model can cite real numbers.
    """
    if metric == "air_quality":
        if value >= 201:
            return (
                f"AQI {value} very unhealthy hazardous air quality "
                f"WHO EPA PM2.5 health effects protect yourself stay indoors "
                f"N95 mask air purifier effectiveness percentage reduction"
            )
        if value >= 151:
            return (
                f"AQI {value} unhealthy air quality recommendations "
                f"WHO EPA PM2.5 health risks outdoor activity reduction "
                f"mask effectiveness indoor air purifier guidelines"
            )
        return (
            f"AQI {value} moderate air quality health recommendations "
            f"WHO EPA sensitive groups outdoor activity guidance"
        )

    if metric == "temperature":
        if value >= 40:
            return (
                f"extreme heat {value} Celsius heatstroke prevention "
                f"WHO NOAA cooling strategies hydration effectiveness "
                f"mortality risk reduction public health guidelines"
            )
        if value >= 35:
            return (
                f"high temperature {value} Celsius heat exhaustion prevention "
                f"WHO NOAA heat safety recommendations cooling centers "
                f"hydration guidelines effectiveness"
            )
        return (
            f"temperature {value} Celsius heat safety recommendations "
            f"WHO NOAA hydration outdoor activity guidance"
        )

    if metric == "rain_probability":
        if value >= 80:
            return (
                f"heavy rain flood preparedness safety recommendations "
                f"WMO severe weather evacuation guidelines flood risk "
                f"drainage effectiveness percentage damage reduction"
            )
        if value >= 50:
            return (
                f"moderate rain probability storm preparedness "
                f"WMO weather safety guidelines flood prevention measures"
            )
        return (
            f"rain preparedness safety recommendations "
            f"WMO weather guidance flood prevention"
        )

    return f"{metric} public safety health recommendations evidence guidelines"


# =========================================================
# QUERY BUILDER — GOVERNMENT
# =========================================================

def build_government_search_query(metric: str, value: float) -> List[str]:
    """
    Returns MULTIPLE focused queries for government policy search.
    Multiple queries give the LLM richer, more diverse evidence to cite.
    """
    if metric == "air_quality":
        if value >= 151:
            return [
                (
                    f"government policy reduce AQI {value} air pollution "
                    f"vehicle emission restriction effectiveness percentage WHO EPA"
                ),
                (
                    f"urban tree planting air quality improvement AQI reduction "
                    f"evidence study percentage city policy results"
                ),
                (
                    f"industrial emission regulation air quality improvement "
                    f"policy effectiveness case study UNEP World Bank"
                ),
            ]
        return [
            (
                f"city government air quality improvement policy "
                f"AQI {value} traffic management green infrastructure effectiveness"
            ),
            (
                f"renewable energy transition air pollution reduction "
                f"percentage AQI improvement evidence IPCC IEA"
            ),
        ]

    if metric == "temperature":
        if value >= 38:
            return [
                (
                    f"government extreme heat {value} Celsius urban heat island "
                    f"mitigation policy cooling center effectiveness evidence"
                ),
                (
                    f"green roof cool pavement urban heat reduction "
                    f"temperature decrease percentage city policy study"
                ),
                (
                    f"heat emergency response government protocol "
                    f"mortality reduction effectiveness WHO NOAA"
                ),
            ]
        return [
            (
                f"urban heat mitigation government policy {value} Celsius "
                f"green infrastructure effectiveness evidence"
            ),
            (
                f"city cooling strategy heat island reduction "
                f"percentage temperature decrease policy results"
            ),
        ]

    if metric == "rain_probability":
        if value >= 70:
            return [
                (
                    f"flood early warning system effectiveness government policy "
                    f"damage reduction percentage evidence WMO World Bank"
                ),
                (
                    f"urban drainage infrastructure investment flood prevention "
                    f"effectiveness study city policy results"
                ),
                (
                    f"watershed management flood risk reduction "
                    f"government policy evidence percentage improvement"
                ),
            ]
        return [
            (
                f"water management government policy rain probability "
                f"flood prevention effectiveness evidence"
            ),
            (
                f"drought water conservation policy effectiveness "
                f"percentage improvement evidence study"
            ),
        ]

    return [f"{metric} government environmental policy effectiveness evidence study"]


# =========================================================
# SEARCH FUNCTIONS
# =========================================================

def search_guidelines(
    metric: str,
    value: float,
    max_results: int = 5,
    target: SearchTarget = "civilian",
) -> List[Dict[str, Any]]:
    """Search trusted sources for the given metric and target audience."""
    tavily = _get_tavily_client(target)
    trusted = GOVERNMENT_TRUSTED_DOMAINS if target == "government" else TRUSTED_DOMAINS
    query = build_search_query(metric, value)

    print(f"\n[{target.upper()}] Searching web for: {query}\n")

    response = tavily.search(
        query=query,
        search_depth="advanced",
        max_results=max_results,
        include_answer=True,
        include_raw_content=False,
        include_domains=trusted,
        topic="general",
    )

    return [
        {
            "title":   item.get("title", ""),
            "url":     item.get("url", ""),
            "content": item.get("content", ""),
            "score":   item.get("score", 0),
        }
        for item in response.get("results", [])
    ]


def search_government_guidelines(
    metric: str,
    value: float,
    max_results: int = 4,
) -> List[Dict[str, Any]]:
    """
    Runs MULTIPLE focused queries for richer government policy evidence.
    Deduplicates by URL and returns the top results by relevance score.
    """
    tavily = _get_tavily_client("government")
    queries = build_government_search_query(metric, value)

    seen_urls: set = set()
    all_results: List[Dict[str, Any]] = []

    for query in queries:
        print(f"\n[GOVERNMENT] Searching web for: {query}\n")
        try:
            response = tavily.search(
                query=query,
                search_depth="advanced",
                max_results=max_results,
                include_answer=True,
                include_raw_content=False,
                include_domains=GOVERNMENT_TRUSTED_DOMAINS,
                topic="general",
            )
            for item in response.get("results", []):
                url = item.get("url", "")
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    all_results.append({
                        "title":   item.get("title", ""),
                        "url":     url,
                        "content": item.get("content", ""),
                        "score":   item.get("score", 0),
                    })
        except Exception as exc:
            print(f"[GOVERNMENT] Query failed: {exc}")
            continue

    # Return top results sorted by relevance score
    all_results.sort(key=lambda x: x["score"], reverse=True)
    return all_results[:max_results * 2]   # give the LLM more sources to pick from


# =========================================================
# FORMAT FOR PROMPT
# =========================================================

def format_sources_for_prompt(
    search_results: List[Dict[str, Any]]
) -> str:
    """Convert search results into LLM-safe prompt context."""
    if not search_results:
        return "No verified sources found."

    lines = []
    for idx, item in enumerate(search_results, 1):
        lines.append(
            f"Source {idx}\n"
            f"Title: {item['title']}\n"
            f"Summary: {item['content']}\n"
            f"URL: {item['url']}"
        )

    return "\n\n".join(lines)


# =========================================================
# FULL PIPELINE HELPERS
# =========================================================

def get_verified_sources_data(
    metric: str,
    value: float,
    max_results: int = 5,
    target: SearchTarget = "civilian",
) -> Dict[str, Any]:
    """
    Full helper for solution_model.py.
    Returns both the raw source list and the prompt-ready formatted text.
    Pass target='government' to use the government Tavily key + richer multi-query search.
    """
    if target == "government":
        results = search_government_guidelines(metric, value, max_results=max_results)
    else:
        results = search_guidelines(metric, value, max_results=max_results, target="civilian")

    formatted_sources = format_sources_for_prompt(results)
    return {
        "results": results,
        "formatted_sources": formatted_sources,
    }


def get_verified_sources(
    metric: str,
    value: float,
    target: SearchTarget = "civilian",
) -> str:
    """Backward-compatible wrapper returning only formatted prompt context."""
    return get_verified_sources_data(metric, value, target=target)["formatted_sources"]


# =========================================================
# SMOKE TEST
# =========================================================

if __name__ == "__main__":
    print("\n--- CIVILIAN TEST ---")
    civilian = get_verified_sources("air_quality", 178, target="civilian")
    print(civilian)

    print("\n--- GOVERNMENT TEST ---")
    government = get_verified_sources("air_quality", 178, target="government")
    print(government)