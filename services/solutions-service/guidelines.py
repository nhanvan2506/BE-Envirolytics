# guidelines.py

from typing import Dict, List, Any


# =========================================================
# REFERENCE STANDARDS
# =========================================================
#
# Main sources used:
#
# 1. WHO (World Health Organization)
#    - WHO Global Air Quality Guidelines
#    - WHO Indoor Air Quality Guidelines
#
# 2. EPA (United States Environmental Protection Agency)
#    - Air Quality Index (AQI) Standards
#
# 3. CDC (Centers for Disease Control and Prevention)
#    - Respiratory Protection & Public Health Guidance
#
# 4. NOAA (National Oceanic and Atmospheric Administration)
#    - Heat Safety Recommendations
#
# 5. WMO (World Meteorological Organization)
#    - Extreme Weather Preparedness
#
# 6. Vietnam Ministry of Health / Local Public Health Practice
#
#
# NOTE:
# Improvement percentages are approximate practical estimates
# synthesized from public health guidance and common field studies.
# These are advisory values, not medical guarantees.
#
# =========================================================


# =========================================================
# AIR QUALITY GUIDELINES (AQI)
# =========================================================

AIR_QUALITY_GUIDELINES: List[Dict[str, Any]] = [
    {
        "min": 0,
        "max": 50,
        "level": "Good",
        "standard": "EPA AQI Standard",
        "solutions": [
            {
                "action": "Normal outdoor activities are safe",
                "impact": "No significant health risk for general population",
                "improvement": "No protective action needed",
                "reference": "EPA AQI Standard"
            }
        ]
    },

    {
        "min": 51,
        "max": 100,
        "level": "Moderate",
        "standard": "EPA AQI Standard",
        "solutions": [
            {
                "action": "Sensitive groups should reduce prolonged outdoor activity",
                "impact": "Reduces irritation risk for asthma patients and elderly",
                "improvement": "Can reduce symptom exposure by ~20–30%",
                "reference": "EPA + WHO"
            }
        ]
    },

    {
        "min": 101,
        "max": 150,
        "level": "Unhealthy for Sensitive Groups",
        "standard": "EPA AQI Standard",
        "solutions": [
            {
                "action": "Limit outdoor exercise",
                "impact": "Reduces inhalation of PM2.5 and ozone pollutants",
                "improvement": "Can reduce pollutant exposure by ~30–40%",
                "reference": "EPA Air Quality Guidance"
            },
            {
                "action": "Wear a quality face mask outdoors",
                "impact": "Helps reduce inhalation of harmful fine particles",
                "improvement": "Can reduce exposure by ~40–60%",
                "reference": "CDC Respiratory Protection Guide"
            }
        ]
    },

    {
        "min": 151,
        "max": 200,
        "level": "Unhealthy",
        "standard": "EPA AQI Standard",
        "solutions": [
            {
                "action": "Stay indoors and keep windows closed",
                "impact": "Reduces exposure to outdoor PM2.5 pollutants",
                "improvement": "Can reduce exposure by ~30–60%",
                "reference": "EPA AQI + WHO Indoor Air Quality"
            },
            {
                "action": "Use a HEPA air purifier indoors",
                "impact": "Improves indoor air quality significantly",
                "improvement": "Can reduce indoor PM2.5 by up to ~50%",
                "reference": "WHO Indoor Air Quality Guide"
            },
            {
                "action": "Wear an N95 mask if going outside",
                "impact": "Protects lungs from fine particle pollution",
                "improvement": "Can reduce inhaled PM2.5 by ~50–80%",
                "reference": "CDC Respiratory Protection Guide"
            }
        ]
    },

    {
        "min": 201,
        "max": 500,
        "level": "Very Unhealthy / Hazardous",
        "standard": "EPA AQI Standard",
        "solutions": [
            {
                "action": "Avoid outdoor activities completely if possible",
                "impact": "Strongly reduces severe pollutant exposure",
                "improvement": "Can reduce risk exposure by >70%",
                "reference": "EPA Hazardous AQI Guidance"
            },
            {
                "action": "Sensitive groups should remain indoors",
                "impact": "Protects children, elderly, and respiratory patients",
                "improvement": "Major reduction in acute health risk",
                "reference": "WHO + EPA"
            },
            {
                "action": "Use sealed indoor ventilation and purifier systems",
                "impact": "Maintains safer indoor breathing conditions",
                "improvement": "Can improve indoor air safety significantly",
                "reference": "WHO Indoor Air Guidelines"
            }
        ]
    }
]


# =========================================================
# TEMPERATURE GUIDELINES
# =========================================================

TEMPERATURE_GUIDELINES: List[Dict[str, Any]] = [
    {
        "min": -10,
        "max": 10,
        "level": "Cold Risk",
        "standard": "WHO Cold Exposure + WMO",
        "solutions": [
            {
                "action": "Wear layered warm clothing",
                "impact": "Prevents heat loss and hypothermia risk",
                "improvement": "Can reduce cold-related health risk by ~40%",
                "reference": "WHO Cold Exposure Guidance"
            },
            {
                "action": "Limit prolonged outdoor exposure",
                "impact": "Reduces cold stress on the body",
                "improvement": "Helps prevent hypothermia significantly",
                "reference": "WMO Cold Weather Safety"
            }
        ]
    },

    {
        "min": 35,
        "max": 39,
        "level": "Heat Warning",
        "standard": "NOAA Heat Safety + WHO",
        "solutions": [
            {
                "action": "Drink water regularly even if not thirsty",
                "impact": "Prevents dehydration and heat exhaustion",
                "improvement": "Can reduce heat illness risk by ~30–50%",
                "reference": "WHO Heat Safety Guidance"
            },
            {
                "action": "Avoid outdoor activity during midday",
                "impact": "Reduces direct heat exposure",
                "improvement": "Can lower heat stroke risk significantly",
                "reference": "NOAA Heat Advisory"
            },
            {
                "action": "Stay in shaded or air-conditioned places",
                "impact": "Helps body temperature remain stable",
                "improvement": "Can reduce severe heat stress by >50%",
                "reference": "WHO + NOAA"
            }
        ]
    },

    {
        "min": 40,
        "max": 60,
        "level": "Extreme Heat",
        "standard": "NOAA Extreme Heat Alert",
        "solutions": [
            {
                "action": "Avoid going outside unless necessary",
                "impact": "Strongly reduces heat stroke risk",
                "improvement": "Can reduce emergency heat incidents significantly",
                "reference": "NOAA Extreme Heat Guidance"
            },
            {
                "action": "Use cooling systems and fans properly",
                "impact": "Improves body cooling efficiency",
                "improvement": "Can reduce dangerous overheating by ~40–60%",
                "reference": "WHO Heat Protection"
            },
            {
                "action": "Check elderly and children frequently",
                "impact": "Protects high-risk groups from sudden heat illness",
                "improvement": "Major reduction in severe health events",
                "reference": "WHO Vulnerable Population Guidance"
            }
        ]
    }
]


# =========================================================
# RAIN PROBABILITY GUIDELINES
# =========================================================

RAIN_PROBABILITY_GUIDELINES: List[Dict[str, Any]] = [
    {
        "min": 60,
        "max": 79,
        "level": "High Rain Probability",
        "standard": "WMO + Local Flood Preparedness",
        "solutions": [
            {
                "action": "Carry rain protection and monitor forecasts",
                "impact": "Improves personal safety and travel planning",
                "improvement": "Reduces disruption risk significantly",
                "reference": "WMO Weather Preparedness"
            },
            {
                "action": "Avoid low-lying flood-prone roads",
                "impact": "Reduces accident and flood exposure risk",
                "improvement": "Can prevent major transportation hazards",
                "reference": "Local Disaster Preparedness Standard"
            }
        ]
    },

    {
        "min": 80,
        "max": 100,
        "level": "Very High Rain / Storm Risk",
        "standard": "WMO Severe Weather Alert",
        "solutions": [
            {
                "action": "Avoid unnecessary travel during storm periods",
                "impact": "Reduces accident and emergency risks",
                "improvement": "Major reduction in storm-related incidents",
                "reference": "WMO Severe Weather Safety"
            },
            {
                "action": "Secure windows, drainage, and outdoor items",
                "impact": "Prevents home damage and flooding",
                "improvement": "Can reduce property damage risk by ~30–50%",
                "reference": "Storm Preparedness Standard"
            },
            {
                "action": "Prepare backup power and emergency supplies",
                "impact": "Improves resilience during severe weather",
                "improvement": "Strongly improves emergency response readiness",
                "reference": "Disaster Preparedness Guidance"
            }
        ]
    }
]


# =========================================================
# SELECTOR FUNCTIONS
# =========================================================

def get_air_quality_guideline(aqi: float):
    for rule in AIR_QUALITY_GUIDELINES:
        if rule["min"] <= aqi <= rule["max"]:
            return rule
    return None


def get_temperature_guideline(temp: float):
    for rule in TEMPERATURE_GUIDELINES:
        if rule["min"] <= temp <= rule["max"]:
            return rule
    return None


def get_rain_probability_guideline(rain: float):
    for rule in RAIN_PROBABILITY_GUIDELINES:
        if rule["min"] <= rain <= rule["max"]:
            return rule
    return None