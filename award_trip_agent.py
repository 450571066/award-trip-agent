#!/usr/bin/env python3
"""Free multi-city award-flight planner backed by Flightpoints MCP."""

from __future__ import annotations

import argparse
import html
import itertools
import json
import math
import re
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

MCP_URL = "https://mcp.flightpoints.com/mcp"
FUNDING_STATUS_RANK = {
    "funded": 0,
    "not_checked": 1,
    "manual_split_required": 2,
    "ratio_unconfirmed": 3,
    "insufficient": 4,
}
CABINS = {"economy", "premium_economy", "business", "first"}
RULES_PATH = Path(__file__).with_name("reward_rules.json")
REPORTS_PATH = Path(__file__).with_name("reports")
KOREA_AIRPORTS = {
    "CJU",
    "CJJ",
    "GMP",
    "HIN",
    "ICN",
    "KPO",
    "KUV",
    "KWJ",
    "MWX",
    "PUS",
    "RSU",
    "TAE",
    "USN",
    "WJU",
    "YNY",
}
KOREA_AIRLINES = {"7C", "BX", "KE", "LJ", "OZ", "RF", "RS", "TW", "YP", "ZE"}
AIRPORTS = {
    "AMS": ("Amsterdam Airport Schiphol", "Amsterdam", "Netherlands"),
    "CDG": ("Paris Charles de Gaulle Airport", "Paris", "France"),
    "DOH": ("Hamad International Airport", "Doha", "Qatar"),
    "DXB": ("Dubai International Airport", "Dubai", "United Arab Emirates"),
    "FRA": ("Frankfurt Airport", "Frankfurt", "Germany"),
    "HKG": ("Hong Kong International Airport", "Hong Kong", "China"),
    "HND": ("Tokyo Haneda Airport", "Tokyo", "Japan"),
    "ICN": ("Incheon International Airport", "Seoul", "South Korea"),
    "IST": ("Istanbul Airport", "Istanbul", "Türkiye"),
    "KIX": ("Kansai International Airport", "Osaka", "Japan"),
    "LAX": ("Los Angeles International Airport", "Los Angeles", "United States"),
    "LHR": ("London Heathrow Airport", "London", "United Kingdom"),
    "MNL": ("Ninoy Aquino International Airport", "Manila", "Philippines"),
    "NRT": ("Narita International Airport", "Tokyo", "Japan"),
    "PEK": ("Beijing Capital International Airport", "Beijing", "China"),
    "SEA": ("Seattle–Tacoma International Airport", "Seattle", "United States"),
    "SFO": ("San Francisco International Airport", "San Francisco", "United States"),
    "SIN": ("Singapore Changi Airport", "Singapore", "Singapore"),
    "TPE": ("Taiwan Taoyuan International Airport", "Taipei", "Taiwan"),
    "YVR": ("Vancouver International Airport", "Vancouver", "Canada"),
    "YYZ": ("Toronto Pearson International Airport", "Toronto", "Canada"),
}
BANK_ALIASES = {
    "american_express": "amex",
    "american express": "amex",
    "mr": "amex",
    "ultimate_rewards": "chase",
    "ultimate rewards": "chase",
    "ur": "chase",
    "capital one": "capital_one",
    "capitalone": "capital_one",
    "venture": "capital_one",
    "thankyou": "citi",
    "thankyou_points": "citi",
    "bilt rewards": "bilt",
}


class FlightpointsError(RuntimeError):
    pass


class FlightpointsClient:
    def __init__(self, timeout: int = 90, retries: int = 3):
        self.timeout = timeout
        self.retries = retries
        self.request_id = 0

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.request_id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self.request_id,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        body = json.dumps(payload)

        for attempt in range(self.retries):
            process = subprocess.run(
                [
                    "curl",
                    "--fail-with-body",
                    "--silent",
                    "--show-error",
                    "--max-time",
                    str(self.timeout),
                    MCP_URL,
                    "-H",
                    "Accept: application/json, text/event-stream",
                    "-H",
                    "Content-Type: application/json",
                    "-H",
                    "User-Agent: award-trip-agent/0.3.0",
                    "--data-binary",
                    "@-",
                ],
                input=body,
                text=True,
                capture_output=True,
                check=False,
            )
            if process.returncode == 0:
                try:
                    message = parse_mcp_response(process.stdout)
                except (json.JSONDecodeError, KeyError) as exc:
                    raise FlightpointsError("Invalid Flightpoints response") from exc
                if "error" in message:
                    raise FlightpointsError(
                        message["error"].get("message", "MCP error")
                    )
                result = message.get("result", {})
                if result.get("isError"):
                    text = result.get("content", [{}])[0].get(
                        "text", "Tool call failed"
                    )
                    raise FlightpointsError(text)
                structured = result.get("structuredContent")
                if not isinstance(structured, dict):
                    raise FlightpointsError("Flightpoints returned no structured data")
                return structured
            if attempt + 1 == self.retries:
                error = process.stderr.strip() or f"curl exit {process.returncode}"
                raise FlightpointsError(
                    f"Cannot reach Flightpoints after {self.retries} attempts: {error}"
                )
            time.sleep(2**attempt)
        raise AssertionError("unreachable")


def parse_mcp_response(raw: str) -> dict[str, Any]:
    if raw.lstrip().startswith("{"):
        return json.loads(raw)
    messages = []
    for line in raw.splitlines():
        if line.startswith("data:"):
            messages.append(json.loads(line[5:].strip()))
    if not messages:
        raise FlightpointsError("Flightpoints returned an invalid MCP/SSE response")
    return messages[-1]


def load_reward_rules() -> dict[str, Any]:
    try:
        rules = json.loads(RULES_PATH.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot load reward rules: {exc}") from exc
    if not isinstance(rules.get("banks"), dict) or not isinstance(
        rules.get("stopovers"), dict
    ):
        raise TypeError("reward_rules.json is missing banks or stopovers")
    return rules


def normalize_banks(value: Any, rules: dict[str, Any]) -> list[str]:
    if isinstance(value, str):
        value = [item for item in re.split(r"[,]+", value) if item.strip()]
    if not isinstance(value, list):
        raise TypeError("banks must be a list or comma-separated string")
    banks = []
    for item in value:
        name = str(item).strip().lower().replace("-", "_")
        name = BANK_ALIASES.get(name, name.replace(" ", "_"))
        if name not in rules["banks"]:
            choices = ", ".join(sorted(rules["banks"]))
            raise ValueError(f"unknown bank '{item}'; available banks: {choices}")
        if name not in banks:
            banks.append(name)
    return banks


def normalize_bank_balances(value: Any, rules: dict[str, Any]) -> dict[str, int]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TypeError("bank_balances must be an object")
    balances = {}
    for raw_bank, raw_points in value.items():
        bank = normalize_banks([raw_bank], rules)[0]
        if bank in balances:
            raise ValueError(f"duplicate bank balance for {bank}")
        if (
            isinstance(raw_points, bool)
            or not isinstance(raw_points, (int, float))
            or not math.isfinite(raw_points)
            or raw_points < 0
            or int(raw_points) != raw_points
        ):
            raise ValueError(f"balance for {bank} must be a non-negative integer")
        balances[bank] = int(raw_points)
    return balances


def validate_query(
    query: dict[str, Any], rules: dict[str, Any] | None = None
) -> dict[str, Any]:
    rules = rules or load_reward_rules()
    segments = query.get("segments")
    if not isinstance(segments, list) or not segments:
        raise ValueError("segments must be a non-empty list")

    clean_segments = []
    previous_date = None
    for index, segment in enumerate(segments, 1):
        if not isinstance(segment, dict):
            raise TypeError(f"segment {index} must be an object")
        origin = str(segment.get("origin", "")).upper()
        destination = str(segment.get("destination", "")).upper()
        departure = str(segment.get("date", ""))
        if not re.fullmatch(r"[A-Z]{3}", origin) or not re.fullmatch(
            r"[A-Z]{3}", destination
        ):
            raise ValueError(f"segment {index} needs 3-letter airport codes")
        if origin == destination:
            raise ValueError(f"segment {index} origin and destination are identical")
        try:
            parsed_date = date.fromisoformat(departure)
        except ValueError as exc:
            raise ValueError(f"segment {index} date must be YYYY-MM-DD") from exc
        if previous_date and parsed_date < previous_date:
            raise ValueError("segment dates must be chronological")
        previous_date = parsed_date
        clean_segments.append(
            {"origin": origin, "destination": destination, "date": departure}
        )

    cabin = str(query.get("cabin", "business")).lower()
    if cabin not in CABINS:
        raise ValueError(f"cabin must be one of: {', '.join(sorted(CABINS))}")
    passengers = int(query.get("passengers", 1))
    delta = int(query.get("delta", 1))
    top_per_leg = int(query.get("top_per_leg", 3))
    max_plans = int(query.get("max_plans", 5))
    point_value_cents = float(query.get("point_value_cents", 1.5))
    exclude_korea = query.get("exclude_korea", True)
    if not 1 <= passengers <= 9:
        raise ValueError("passengers must be between 1 and 9")
    if not 0 <= delta <= 180:
        raise ValueError("delta must be between 0 and 180")
    if not 1 <= top_per_leg <= 8 or not 1 <= max_plans <= 20:
        raise ValueError("top_per_leg must be 1-8 and max_plans must be 1-20")
    if not math.isfinite(point_value_cents) or not 0 < point_value_cents <= 10:
        raise ValueError("point_value_cents must be greater than 0 and at most 10")
    if not isinstance(exclude_korea, bool):
        raise TypeError("exclude_korea must be a boolean")

    programmes = query.get("programmes", [])
    if isinstance(programmes, str):
        programmes = [item for item in re.split(r"[\s,]+", programmes) if item]
    if not isinstance(programmes, list):
        raise TypeError("programmes must be a list or comma-separated string")
    banks = normalize_banks(query.get("banks", []), rules)
    bank_balances = normalize_bank_balances(query.get("bank_balances"), rules)
    banks.extend(bank for bank in bank_balances if bank not in banks)
    explicit_programmes = [str(item).upper() for item in programmes]
    bank_programmes = {
        programme for bank in banks for programme in rules["banks"][bank]["programmes"]
    }
    if explicit_programmes and banks:
        allowed_programmes = sorted(set(explicit_programmes) & bank_programmes)
        if not allowed_programmes:
            raise ValueError(
                "none of the selected programmes accept the selected bank points"
            )
    else:
        allowed_programmes = explicit_programmes or sorted(bank_programmes)

    return {
        "segments": clean_segments,
        "cabin": cabin,
        "passengers": passengers,
        "delta": delta,
        "programmes": explicit_programmes,
        "banks": banks,
        "bank_balances": bank_balances,
        "allowed_programmes": allowed_programmes,
        "top_per_leg": top_per_leg,
        "max_plans": max_plans,
        "point_value_cents": point_value_cents,
        "exclude_korea": exclude_korea,
    }


def transfer_options(
    programme: str,
    airline_miles: float,
    banks: list[str],
    rules: dict[str, Any],
) -> list[dict[str, Any]]:
    options = []
    for bank in banks:
        bank_rule = rules["banks"][bank]
        if programme not in bank_rule["programmes"]:
            continue
        ratio = bank_rule["programmes"][programme]
        increment = bank_rule.get("increments", {}).get(programme, 1000)
        bank_points = (
            math.ceil((airline_miles / ratio) / increment) * increment
            if ratio
            else None
        )
        options.append(
            {
                "bank": bank,
                "bank_name": bank_rule["name"],
                "ratio": ratio,
                "increment": increment,
                "bank_points": bank_points,
                "source": bank_rule["source"],
                "note": bank_rule.get("note"),
            }
        )
    return options


def decorate_transfers(
    candidate: dict[str, Any], banks: list[str], rules: dict[str, Any]
) -> dict[str, Any]:
    candidate = dict(candidate)
    candidate["transfer_options"] = transfer_options(
        candidate["program"], candidate["miles"], banks, rules
    )
    known = [
        option["bank_points"]
        for option in candidate["transfer_options"]
        if option["bank_points"] is not None
    ]
    candidate["best_flexible_points"] = min(known) if known else None
    return candidate


def candidate_cost(candidate: dict[str, Any], point_value_cents: float) -> tuple:
    points = candidate.get("best_flexible_points") or candidate["miles"]
    return (
        points * point_value_cents / 100 + candidate["tax"],
        candidate["stops"],
        points,
    )


def is_korea_related(candidate: dict[str, Any]) -> bool:
    airports = {candidate.get("origin"), candidate.get("destination")}
    airlines = {str(code).upper() for code in candidate.get("operating_airlines", [])}
    for segment in candidate.get("segments", []):
        airports.update({segment.get("origin"), segment.get("destination")})
        airlines.add(str(segment.get("airline_code", "")).upper())
    return bool((airports & KOREA_AIRPORTS) or (airlines & KOREA_AIRLINES))


def search_leg(
    client: FlightpointsClient,
    segment: dict[str, str],
    cabin: str,
    passengers: int,
    delta: int,
    programmes: list[str],
    top_per_leg: int,
    point_value_cents: float,
    banks: list[str],
    rules: dict[str, Any],
    exclude_korea: bool,
) -> list[dict[str, Any]]:
    result = client.call(
        "search-flights",
        {
            "origin": segment["origin"],
            "destination": segment["destination"],
            "departure_date": segment["date"],
            "passengers": passengers,
            "cabin_class": cabin,
            "delta": delta,
            "minimum_seats": passengers,
        },
    )
    for _ in range(5):
        if result.get("is_complete", True):
            break
        search_key = result.get("search_key")
        if not search_key:
            raise FlightpointsError("Incomplete search returned no polling key")
        time.sleep(1)
        result = client.call("search-flights", {"search_key": search_key})
    if not result.get("is_complete", True):
        raise FlightpointsError("Flightpoints search did not finish in time")

    miles_key = f"{cabin}_miles"
    tax_key = f"{cabin}_tax"
    seats_key = f"{cabin}_seats"
    stops_key = f"{cabin}_stops"
    airlines_key = f"{cabin}_airlines_codes"
    allowed = set(programmes)
    candidates = []
    for flight in result.get("flights", []):
        if flight.get(miles_key) is None or (flight.get(seats_key) or 0) < passengers:
            continue
        if allowed and str(flight.get("program", "")).upper() not in allowed:
            continue
        candidate = {
            "program": flight.get("program"),
            "program_name": flight.get("program_name"),
            "airline": flight.get("airline"),
            "origin": flight.get("origin"),
            "destination": flight.get("destination"),
            "date": flight.get("departure_date"),
            "miles": flight.get(miles_key),
            "tax": flight.get(tax_key) or 0,
            "seats": flight.get(seats_key),
            "stops": flight.get(stops_key) or 0,
            "operating_airlines": flight.get(airlines_key) or [],
            "last_seen": flight.get("last_seen"),
            "booking_url": None,
            "segments": [],
            "warnings": [],
        }
        if exclude_korea and is_korea_related(candidate):
            continue
        candidates.append(decorate_transfers(candidate, banks, rules))
    candidates.sort(key=lambda item: candidate_cost(item, point_value_cents))

    detailed = []
    for candidate in candidates:
        try:
            details = client.call(
                "get-flight-details",
                {
                    "departure_date": candidate["date"],
                    "program": candidate["program"],
                    "origin": candidate["origin"],
                    "destination": candidate["destination"],
                    "direct_flight_only": False,
                },
            )
            detail = best_detail(
                details.get("flights", []), cabin, passengers, point_value_cents
            )
            candidate = merge_detail(candidate, detail, cabin) if detail else candidate
            if not detail:
                candidate["warnings"].append("No matching detailed itinerary returned")
        except FlightpointsError as exc:
            candidate["warnings"].append(f"Detail lookup failed: {exc}")
        if exclude_korea and is_korea_related(candidate):
            continue
        detailed.append(decorate_transfers(candidate, banks, rules))
        if len(detailed) == top_per_leg:
            break
    detailed.sort(key=lambda item: candidate_cost(item, point_value_cents))
    return detailed


def best_detail(
    flights: list[dict[str, Any]],
    cabin: str,
    passengers: int,
    point_value_cents: float = 1.5,
) -> dict[str, Any] | None:
    miles_key = f"{cabin}_miles"
    seats_key = f"{cabin}_seats_available"
    eligible = [
        flight
        for flight in flights
        if flight.get(miles_key) is not None
        and (flight.get(seats_key) or 0) >= passengers
    ]
    if not eligible:
        return None
    return min(
        eligible,
        key=lambda flight: (
            flight[miles_key] * point_value_cents / 100
            + parse_money(flight.get(f"{cabin}_cash")),
            flight.get("stops", 99),
            flight.get("duration_minutes", 99999),
        ),
    )


def parse_money(value: Any) -> float:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return float(value)
    match = re.search(r"-?\d+(?:,\d{3})*(?:\.\d+)?", str(value))
    return float(match.group().replace(",", "")) if match else 0


def merge_detail(
    candidate: dict[str, Any], detail: dict[str, Any], cabin: str
) -> dict[str, Any]:
    merged = dict(candidate)
    merged.update(
        {
            "miles": detail.get(f"{cabin}_miles", candidate["miles"]),
            "tax": parse_money(detail.get(f"{cabin}_cash")) or candidate["tax"],
            "seats": detail.get(f"{cabin}_seats_available", candidate["seats"]),
            "stops": detail.get("stops", candidate["stops"]),
            "last_seen": detail.get("last_seen", candidate["last_seen"]),
            "booking_url": detail.get("booking_url"),
            "departure_time": detail.get("departure_time"),
            "arrival_date": detail.get("arrival_date"),
            "arrival_time": detail.get("arrival_time"),
            "duration_minutes": detail.get("duration_minutes"),
            "segments": detail.get("segments", []),
        }
    )
    return merged


def build_program_requirements(
    options: tuple[dict[str, Any], ...],
    banks: list[str],
    rules: dict[str, Any],
) -> tuple[list[dict[str, Any]], float | None]:
    totals: dict[str, float] = {}
    for option in options:
        totals[option["program"]] = totals.get(option["program"], 0) + option["miles"]
    requirements = []
    all_known = True
    total_flexible = 0
    for programme, airline_miles in totals.items():
        transfers = transfer_options(programme, airline_miles, banks, rules)
        known = [option for option in transfers if option["bank_points"] is not None]
        best = min(known, key=lambda option: option["bank_points"]) if known else None
        if banks and not best:
            all_known = False
        if best:
            total_flexible += best["bank_points"]
        requirements.append(
            {
                "program": programme,
                "airline_miles": airline_miles,
                "best_transfer": best,
                "transfer_options": transfers,
            }
        )
    return requirements, total_flexible if banks and all_known else None


def allocate_bank_balances(
    requirements: list[dict[str, Any]], balances: dict[str, int]
) -> dict[str, Any]:
    if not balances:
        return {
            "status": "not_checked",
            "balances": {},
            "allocation": [],
            "total_bank_points": None,
        }

    choices = []
    ratio_unknown = False
    for requirement in requirements:
        options = [
            option
            for option in requirement["transfer_options"]
            if option["bank"] in balances and option["bank_points"] is not None
        ]
        if not options:
            ratio_unknown = any(
                option["bank"] in balances and option["ratio"] is None
                for option in requirement["transfer_options"]
            )
            status = "ratio_unconfirmed" if ratio_unknown else "insufficient"
            return {
                "status": status,
                "balances": balances,
                "allocation": [],
                "total_bank_points": None,
            }
        choices.append((requirement["program"], options))

    minimum_required = sum(
        min(option["bank_points"] for option in options) for _, options in choices
    )
    if minimum_required > sum(balances.values()):
        return {
            "status": "insufficient",
            "balances": balances,
            "allocation": [],
            "total_bank_points": None,
            "minimum_required": minimum_required,
        }

    choices.sort(key=lambda item: len(item[1]))
    best: tuple[int, list[dict[str, Any]]] | None = None

    def search(
        index: int, used: dict[str, int], allocation: list[dict[str, Any]]
    ) -> None:
        nonlocal best
        total_used = sum(used.values())
        if best and total_used >= best[0]:
            return
        if index == len(choices):
            best = (total_used, list(allocation))
            return
        programme, options = choices[index]
        for option in sorted(options, key=lambda item: item["bank_points"]):
            bank = option["bank"]
            points = option["bank_points"]
            if used.get(bank, 0) + points > balances[bank]:
                continue
            used[bank] = used.get(bank, 0) + points
            allocation.append(
                {
                    "program": programme,
                    "bank": bank,
                    "bank_name": option["bank_name"],
                    "bank_points": points,
                }
            )
            search(index + 1, used, allocation)
            allocation.pop()
            used[bank] -= points

    search(0, {}, [])
    if best:
        spent = {
            bank: sum(item["bank_points"] for item in best[1] if item["bank"] == bank)
            for bank in balances
        }
        return {
            "status": "funded",
            "balances": balances,
            "allocation": best[1],
            "spent_by_bank": spent,
            "remaining_by_bank": {
                bank: balances[bank] - spent[bank] for bank in balances
            },
            "total_bank_points": best[0],
        }

    # ponytail: a programme may need points split across banks; report uncertainty
    # instead of adding a generalized-flow solver or falsely calling it impossible.
    status = "insufficient" if len(balances) == 1 else "manual_split_required"
    return {
        "status": status,
        "balances": balances,
        "allocation": [],
        "total_bank_points": None,
    }


def plan_sort_key(plan: dict[str, Any]) -> tuple[Any, ...]:
    return (
        FUNDING_STATUS_RANK[plan["funding"]["status"]],
        plan["estimated_cost_usd"],
        plan["total_stops"],
        plan["total_points"],
        len(plan["programs"]),
    )


def find_stopover_checks(
    options: tuple[dict[str, Any], ...], rules: dict[str, Any]
) -> list[dict[str, Any]]:
    checks = []
    for current, following in itertools.pairwise(options):
        if current["program"] != following["program"]:
            continue
        rule = rules["stopovers"].get(current["program"])
        if not rule:
            continue
        if rule.get("requires_roundtrip") and (
            options[0]["origin"] != options[-1]["destination"]
        ):
            continue
        arrival = date.fromisoformat(current.get("arrival_date") or current["date"])
        departure = date.fromisoformat(following["date"])
        days = (departure - arrival).days
        if days < 2 or days > rule.get("max_days", 10**9):
            continue
        checks.append(
            {
                "program": current["program"],
                "program_name": rule["name"],
                "city": current["destination"],
                "approximate_days": days,
                "summary": rule["summary"],
                "source": rule["source"],
                "pricing_included": False,
            }
        )
    return checks


def plan_trip(
    query: dict[str, Any], client: FlightpointsClient | None = None
) -> dict[str, Any]:
    rules = load_reward_rules()
    query = validate_query(query, rules)
    client = client or FlightpointsClient()
    legs = []
    for segment in query["segments"]:
        options = search_leg(
            client,
            segment,
            query["cabin"],
            query["passengers"],
            query["delta"],
            query["allowed_programmes"],
            query["top_per_leg"],
            query["point_value_cents"],
            query["banks"],
            rules,
            query["exclude_korea"],
        )
        legs.append({"segment": segment, "options": options})

    combinations = []
    if all(leg["options"] for leg in legs):
        for options in itertools.product(*(leg["options"] for leg in legs)):
            if not is_chronological(options):
                continue
            programs = list(dict.fromkeys(option["program"] for option in options))
            total_points = sum(option["miles"] for option in options)
            total_tax = round(sum(option["tax"] for option in options), 2)
            requirements, flexible_points = build_program_requirements(
                options, query["banks"], rules
            )
            funding = allocate_bank_balances(requirements, query["bank_balances"])
            ranking_points = (
                funding["total_bank_points"]
                if funding["status"] == "funded"
                else flexible_points or total_points
            )
            combinations.append(
                {
                    "total_points": total_points,
                    "total_flexible_points": flexible_points,
                    "total_tax_usd": total_tax,
                    "estimated_cost_usd": round(
                        ranking_points * query["point_value_cents"] / 100 + total_tax,
                        2,
                    ),
                    "total_stops": sum(option["stops"] for option in options),
                    "programs": programs,
                    "program_requirements": requirements,
                    "funding": funding,
                    "stopover_checks": find_stopover_checks(options, rules),
                    "ticketing_assumption": "separate_awards",
                    "legs": list(options),
                }
            )
    combinations.sort(key=plan_sort_key)
    unavailable = [leg["segment"] for leg in legs if not leg["options"]]
    verified = date.fromisoformat(rules["last_verified"])
    rules_age_days = (datetime.now(timezone.utc).date() - verified).days
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": {
            "name": "Flightpoints MCP",
            "url": MCP_URL,
            "live": False,
            "warning": (
                "Cached discovery data. Verify seats on the airline site before "
                "transferring points."
            ),
        },
        "reward_rules": {
            "last_verified": rules.get("last_verified"),
            "age_days": rules_age_days,
            "stale": rules_age_days > 60,
            "selected_banks": query["banks"],
        },
        "query": query,
        "unavailable_legs": unavailable,
        "legs": legs,
        "plans": combinations[: query["max_plans"]],
    }


def compare_routes(
    query: dict[str, Any], client: FlightpointsClient | None = None
) -> dict[str, Any]:
    routes = query.get("routes")
    if not isinstance(routes, list) or not 1 <= len(routes) <= 6:
        raise ValueError("routes must contain between 1 and 6 route options")
    max_plans = int(query.get("max_plans", 5))
    if not 1 <= max_plans <= 20:
        raise ValueError("max_plans must be between 1 and 20")
    common = {key: value for key, value in query.items() if key != "routes"}
    client = client or FlightpointsClient()
    route_results = []
    combined_plans = []
    for index, route in enumerate(routes, 1):
        if not isinstance(route, dict) or not route.get("segments"):
            raise ValueError(f"route {index} needs a name and segments")
        name = str(route.get("name") or f"Route {index}")
        try:
            result = plan_trip(
                {**common, "segments": route["segments"]},
                client,
            )
            route_results.append({"name": name, "result": result, "error": None})
            for plan in result["plans"]:
                combined_plans.append(
                    {**plan, "route_name": name, "route_index": index}
                )
        except (FlightpointsError, TypeError, ValueError) as exc:
            route_results.append({"name": name, "result": None, "error": str(exc)})
    combined_plans.sort(key=plan_sort_key)
    selected = []
    for plan in combined_plans:
        if not any(item["route_index"] == plan["route_index"] for item in selected):
            selected.append(plan)
        if len(selected) == max_plans:
            break
    for plan in combined_plans:
        if len(selected) == max_plans:
            break
        if plan not in selected:
            selected.append(plan)
    selected.sort(key=plan_sort_key)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "route_results": route_results,
        "plans": selected,
        "failed_routes": [
            {"name": route["name"], "error": route["error"]}
            for route in route_results
            if route["error"]
        ],
    }


def is_chronological(options: tuple[dict[str, Any], ...]) -> bool:
    for current, following in itertools.pairwise(options):
        current_arrival = current.get("arrival_date") or current["date"]
        if date.fromisoformat(current_arrival) > date.fromisoformat(following["date"]):
            return False
    return True


def format_plan(result: dict[str, Any]) -> str:
    query = result["query"]
    lines = [
        f"Award trip: {query['cabin']} · {query['passengers']} passenger(s)",
        "Source: Flightpoints cached discovery data — verify before transferring points.",
        "",
    ]
    if query["banks"]:
        lines.insert(
            1,
            "Transfer ecosystems: "
            + ", ".join(query["banks"])
            + f" · rules checked {result['reward_rules']['last_verified']}",
        )
        if result["reward_rules"]["stale"]:
            lines.insert(
                2,
                "Warning: transfer-partner rules are over 60 days old; confirm "
                "current partners before relying on the filter.",
            )
    if not result["plans"]:
        lines.append("No complete itinerary found.")
        for segment in result["unavailable_legs"]:
            lines.append(
                f"- No matching result: {segment['origin']} → "
                f"{segment['destination']} around {segment['date']}"
            )
        return "\n".join(lines)

    for number, plan in enumerate(result["plans"], 1):
        programs = " + ".join(plan["programs"])
        flexible = (
            f" · {plan['total_flexible_points']:,.0f} transferable points"
            if plan["total_flexible_points"] is not None
            else ""
        )
        lines.append(
            f"#{number}: {plan['total_points']:,.0f} airline miles{flexible} + "
            f"${plan['total_tax_usd']:,.2f} · estimated value "
            f"${plan['estimated_cost_usd']:,.2f} · programs: {programs}"
        )
        for index, leg in enumerate(plan["legs"], 1):
            lines.append(
                f"  {index}. {leg['origin']} → {leg['destination']} {leg['date']} · "
                f"{leg['program_name'] or leg['program']} · "
                f"{leg['miles']:,.0f} + ${leg['tax']:,.2f} · "
                f"{leg['seats']} seat(s) · {leg['stops']} stop(s)"
            )
            if leg.get("booking_url"):
                lines.append(f"     Verify: {leg['booking_url']}")
            if leg.get("last_seen"):
                lines.append(f"     Last seen: {leg['last_seen']}")
            for warning in leg.get("warnings", []):
                lines.append(f"     Warning: {warning}")
        funding = plan["funding"]
        allocated = {item["program"]: item for item in funding.get("allocation", [])}
        for requirement in plan["program_requirements"]:
            assignment = allocated.get(requirement["program"])
            best = requirement["best_transfer"]
            if assignment:
                lines.append(
                    f"  Fund: {assignment['bank_name']} → "
                    f"{assignment['program']}: {assignment['bank_points']:,.0f} "
                    "bank points"
                )
            elif best:
                lines.append(
                    f"  Transfer: {best['bank_name']} → {requirement['program']}: "
                    f"about {best['bank_points']:,.0f} bank points for "
                    f"{requirement['airline_miles']:,.0f} miles "
                    f"(1 bank point = {best['ratio']:g} airline miles)"
                )
            elif query["banks"]:
                lines.append(
                    f"  Transfer: confirm the card-specific ratio for "
                    f"{requirement['program']} before ranking."
                )
        if funding["status"] == "funded":
            remaining = ", ".join(
                f"{bank} {points:,}"
                for bank, points in funding["remaining_by_bank"].items()
            )
            lines.append(f"  Balance check: funded · remaining: {remaining}")
        elif funding["status"] == "insufficient":
            lines.append("  Balance check: insufficient transferable points")
        elif funding["status"] == "manual_split_required":
            lines.append(
                "  Balance check: may require splitting one programme across "
                "multiple bank ecosystems; confirm manually"
            )
        elif funding["status"] == "ratio_unconfirmed":
            lines.append(
                "  Balance check: cannot confirm because a selected transfer "
                "ratio is card-dependent"
            )
        for check in plan["stopover_checks"]:
            lines.append(
                f"  Stopover check: {check['program_name']} at {check['city']} "
                f"(~{check['approximate_days']} days) may price as one award; "
                "the displayed total still assumes separate tickets."
            )
        lines.append("")
    lines.append(
        f"Ranking values points at {query['point_value_cents']:.1f} cents each, "
        "then includes taxes and stops. Transfer amounts are rounded up using "
        "known issuer increments. Stopover pricing is advisory until confirmed in the "
        "airline multi-city search."
    )
    return "\n".join(lines)


def format_route_comparison(result: dict[str, Any]) -> str:
    lines = ["Award route comparison", ""]
    if not result["plans"]:
        lines.append("No complete route option was found.")
    for number, plan in enumerate(result["plans"], 1):
        funding = plan["funding"]["status"]
        lines.append(
            f"#{number} {plan['route_name']}: {plan['total_points']:,.0f} airline "
            f"miles + ${plan['total_tax_usd']:,.2f} · estimated cost "
            f"${plan['estimated_cost_usd']:,.2f} · balance: {funding}"
        )
        for leg in plan["legs"]:
            lines.append(
                f"  {leg['origin']} → {leg['destination']} {leg['date']} · "
                f"{leg['program_name'] or leg['program']} · "
                f"{leg['miles']:,.0f} + ${leg['tax']:,.2f}"
            )
    for failed in result["failed_routes"]:
        lines.append(f"Warning: {failed['name']} failed: {failed['error']}")
    lines.extend(
        [
            "",
            (
                "Cached discovery only. Open each airline verification link in the "
                "structured result before transferring points."
            ),
        ]
    )
    return "\n".join(lines)


def write_html_report(
    result: dict[str, Any], output_dir: Path = REPORTS_PATH, mode: str = "plan"
) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    formatter = format_route_comparison if mode == "compare" else format_plan
    query = result.get("query", {})
    plans = result.get("plans", [])
    sections = []
    for number, plan in enumerate(plans, 1):
        route_name = plan.get("route_name")
        heading = f"#{number}" + (f" · {route_name}" if route_name else "")
        legs = []
        for leg in plan.get("legs", []):
            origin = airport_label(leg.get("origin", ""))
            destination = airport_label(leg.get("destination", ""))
            segments = []
            for segment in leg.get("segments", []):
                flight = " ".join(
                    item
                    for item in (
                        segment.get("airline_name") or segment.get("airline_code"),
                        segment.get("flight_number"),
                    )
                    if item
                )
                details = " · ".join(
                    item
                    for item in (
                        flight,
                        segment.get("aircraft"),
                        duration_label(segment.get("travel_minutes")),
                    )
                    if item
                )
                segments.append(
                    "<li>"
                    f"{html.escape(airport_label(segment.get('origin', '')))} → "
                    f"{html.escape(airport_label(segment.get('destination', '')))}"
                    f"<br><small>{html.escape(details)}</small></li>"
                )
            product = (
                "<h4>商务舱产品预估</h4><ul>" + "".join(segments) + "</ul>"
                if segments
                else "<p>详细执飞机型尚未返回，请在航空公司页面核验。</p>"
            )
            verify = leg.get("booking_url")
            verify_link = (
                f'<p><a href="{html.escape(verify, quote=True)}" '
                'target="_blank" rel="noopener noreferrer">航空公司验票</a></p>'
                if verify
                else ""
            )
            legs.append(
                '<section class="leg">'
                f"<h3>{html.escape(origin)} → {html.escape(destination)}</h3>"
                f"<p>{html.escape(str(leg.get('date', '')))} · "
                f"{leg.get('miles', 0):,.0f} miles + "
                f"${leg.get('tax', 0):,.2f}</p>{product}{verify_link}</section>"
            )
        sections.append(
            f"<article><h2>{html.escape(heading)}</h2>{''.join(legs)}</article>"
        )
    korea_note = (
        '<p class="notice">韩国路线已过滤。</p>' if query.get("exclude_korea") else ""
    )
    report = f"""<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Award Trip Report</title>
<style>
body{{font:16px/1.55 system-ui,sans-serif;max-width:960px;margin:auto;padding:32px;color:#172033}}
article,.leg{{border:1px solid #d9e0ea;border-radius:12px;padding:16px;margin:16px 0}}
pre{{white-space:pre-wrap;background:#f5f7fa;padding:16px;border-radius:12px;overflow:auto}}
.notice{{background:#fff4cc;padding:12px;border-radius:8px}} small{{color:#526071}}
</style>
<h1>Award Trip Report</h1>
{korea_note}
{"".join(sections) if sections else "<p>没有找到完整行程。</p>"}
<h2>搜索摘要</h2>
<pre>{html.escape(formatter(result))}</pre>
<p><strong>重要：</strong>缓存结果不等于可出票库存；转点前请在航空公司页面核验。</p>
</html>
"""
    filename = f"award-trip-{mode}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.html"
    path = output_dir / filename
    path.write_text(report, encoding="utf-8")
    return path


def airport_label(code: str) -> str:
    airport = AIRPORTS.get(code)
    return f"{airport[0]} ({code}) · {airport[1]}, {airport[2]}" if airport else code


def duration_label(minutes: Any) -> str:
    if not isinstance(minutes, (int, float)) or minutes < 0:
        return ""
    hours, remainder = divmod(int(minutes), 60)
    return f"{hours}h {remainder}m"


TOOL_SCHEMA = {
    "name": "plan-award-trip",
    "description": (
        "Search and rank a multi-city award itinerary using free cached Flightpoints "
        "data and current US credit-card transfer partners. Each segment needs an "
        "airport pair and date. Results include transfer estimates, stopover checks, "
        "and airline verification links when Flightpoints provides them."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "segments": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "properties": {
                        "origin": {"type": "string"},
                        "destination": {"type": "string"},
                        "date": {"type": "string"},
                    },
                    "required": ["origin", "destination", "date"],
                    "additionalProperties": False,
                },
            },
            "cabin": {
                "type": "string",
                "enum": sorted(CABINS),
                "default": "business",
            },
            "passengers": {"type": "integer", "minimum": 1, "maximum": 9, "default": 1},
            "delta": {"type": "integer", "minimum": 0, "maximum": 180, "default": 1},
            "programmes": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional loyalty program-code allowlist, e.g. AC, AS, AF/KL.",
            },
            "banks": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": ["amex", "bilt", "capital_one", "chase", "citi"],
                },
                "description": (
                    "Optional US transferable-points ecosystems. Results are limited "
                    "to their airline partners and adjusted for known transfer ratios."
                ),
            },
            "bank_balances": {
                "type": "object",
                "additionalProperties": {
                    "type": "integer",
                    "minimum": 0,
                },
                "description": (
                    "Optional current transferable-point balances keyed by bank, "
                    "for example {'amex': 100000, 'chase': 50000}. Keys also "
                    "select those bank ecosystems."
                ),
            },
            "top_per_leg": {
                "type": "integer",
                "minimum": 1,
                "maximum": 8,
                "default": 3,
            },
            "max_plans": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "default": 5,
            },
            "point_value_cents": {
                "type": "number",
                "exclusiveMinimum": 0,
                "maximum": 10,
                "default": 1.5,
                "description": "Point valuation used to balance miles against cash fees.",
            },
            "exclude_korea": {
                "type": "boolean",
                "default": True,
                "description": (
                    "Exclude South Korean airports and operating airlines. "
                    "Enabled by default for this traveler."
                ),
            },
        },
        "required": ["segments"],
        "additionalProperties": False,
    },
}

COMPARE_TOOL_SCHEMA = {
    "name": "compare-award-routes",
    "description": (
        "Compare up to six direct or multi-city award route options with the same "
        "cabin, passenger, date-flexibility, and credit-card transfer constraints. "
        "Use this when the traveler is deciding between stopover cities or routings."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            **{
                key: value
                for key, value in TOOL_SCHEMA["inputSchema"]["properties"].items()
                if key != "segments"
            },
            "routes": {
                "type": "array",
                "minItems": 1,
                "maxItems": 6,
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "segments": TOOL_SCHEMA["inputSchema"]["properties"][
                            "segments"
                        ],
                    },
                    "required": ["name", "segments"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["routes"],
        "additionalProperties": False,
    },
}
TOOL_SCHEMAS = [TOOL_SCHEMA, COMPARE_TOOL_SCHEMA]


def run_mcp_server() -> None:
    for raw in sys.stdin:
        request = {}
        try:
            request = json.loads(raw)
            method = request.get("method")
            if "id" not in request:
                continue
            if method == "initialize":
                result = {
                    "protocolVersion": request.get("params", {}).get(
                        "protocolVersion", "2025-03-26"
                    ),
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "award-trip-agent", "version": "0.3.0"},
                }
            elif method == "tools/list":
                result = {"tools": TOOL_SCHEMAS}
            elif method == "tools/call":
                params = request.get("params", {})
                if params.get("name") == TOOL_SCHEMA["name"]:
                    planned = plan_trip(params.get("arguments", {}))
                    text = format_plan(planned)
                elif params.get("name") == COMPARE_TOOL_SCHEMA["name"]:
                    planned = compare_routes(params.get("arguments", {}))
                    text = format_route_comparison(planned)
                else:
                    raise ValueError(f"unknown tool: {params.get('name')}")
                report_path = write_html_report(
                    planned,
                    REPORTS_PATH,
                    "compare"
                    if params.get("name") == COMPARE_TOOL_SCHEMA["name"]
                    else "plan",
                )
                result = {
                    "content": [
                        {"type": "text", "text": text},
                        {
                            "type": "resource_link",
                            "uri": report_path.resolve().as_uri(),
                            "name": "Award trip HTML report",
                            "mimeType": "text/html",
                        },
                    ],
                    "structuredContent": planned,
                    "isError": False,
                }
            elif method == "ping":
                result = {}
            else:
                raise ValueError(f"unsupported method: {method}")
            response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        # MCP boundary: one malformed request must not terminate the stdio server.
        except Exception as exc:  # noqa: BLE001
            response = {
                "jsonrpc": "2.0",
                "id": request.get("id"),
                "error": {"code": -32603, "message": str(exc)},
            }
        print(json.dumps(response, ensure_ascii=False), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    plan_parser = subparsers.add_parser("plan", help="plan a trip from a JSON file")
    plan_parser.add_argument("config", type=Path)
    plan_parser.add_argument("--output", type=Path, help="also save full JSON results")
    compare_parser = subparsers.add_parser(
        "compare", help="compare route options from a JSON file"
    )
    compare_parser.add_argument("config", type=Path)
    compare_parser.add_argument(
        "--output", type=Path, help="also save full JSON results"
    )
    subparsers.add_parser("mcp", help="run as a local stdio MCP server")
    args = parser.parse_args()

    if args.command == "mcp":
        run_mcp_server()
        return 0
    try:
        query = json.loads(args.config.read_text())
        if args.command == "compare":
            result = compare_routes(query)
            print(format_route_comparison(result))
        else:
            result = plan_trip(query)
            print(format_plan(result))
        if args.output:
            args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False))
    except (
        OSError,
        TypeError,
        json.JSONDecodeError,
        ValueError,
        FlightpointsError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
