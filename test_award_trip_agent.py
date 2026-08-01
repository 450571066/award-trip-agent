import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import award_trip_agent as agent


class FakeClient:
    def call(self, tool, arguments):
        if tool == "search-flights":
            origin = arguments["origin"]
            destination = arguments["destination"]
            departure = arguments["departure_date"]
            return {
                "is_complete": True,
                "flights": [
                    {
                        "program": "AC",
                        "program_name": "Aeroplan",
                        "airline": "Air Canada",
                        "origin": origin,
                        "destination": destination,
                        "departure_date": departure,
                        "business_miles": 75000,
                        "business_tax": 80,
                        "business_seats": 2,
                        "business_stops": 1,
                        "business_airlines_codes": ["NH"],
                        "last_seen": "2026-07-30T00:00:00Z",
                    },
                    {
                        "program": "UA",
                        "program_name": "MileagePlus",
                        "airline": "United",
                        "origin": origin,
                        "destination": destination,
                        "departure_date": departure,
                        "business_miles": 100000,
                        "business_tax": 6,
                        "business_seats": 2,
                        "business_stops": 0,
                        "business_airlines_codes": ["UA"],
                        "last_seen": "2026-07-30T00:00:00Z",
                    },
                ],
            }
        return {"flights": []}


class FeeAndFailureClient:
    def call(self, tool, arguments):
        if tool == "get-flight-details":
            raise agent.FlightpointsError("temporary detail outage")
        return {
            "is_complete": True,
            "flights": [
                {
                    "program": "EK",
                    "program_name": "Skywards",
                    "airline": "Emirates",
                    "origin": arguments["origin"],
                    "destination": arguments["destination"],
                    "departure_date": arguments["departure_date"],
                    "business_miles": 90000,
                    "business_tax": 1000,
                    "business_seats": 2,
                    "business_stops": 1,
                    "business_airlines_codes": ["EK"],
                },
                {
                    "program": "AC",
                    "program_name": "Aeroplan",
                    "airline": "Air Canada",
                    "origin": arguments["origin"],
                    "destination": arguments["destination"],
                    "departure_date": arguments["departure_date"],
                    "business_miles": 120000,
                    "business_tax": 50,
                    "business_seats": 2,
                    "business_stops": 1,
                    "business_airlines_codes": ["AC"],
                },
            ],
        }


class RecordingClient(FakeClient):
    def __init__(self):
        self.calls = []

    def call(self, tool, arguments):
        self.calls.append((tool, arguments))
        return super().call(tool, arguments)


class FundingRankingClient:
    def call(self, tool, arguments):
        if tool != "search-flights":
            return {"flights": []}
        funded = arguments["destination"] == "NRT"
        return {
            "is_complete": True,
            "flights": [
                {
                    "program": "AC" if funded else "EK",
                    "program_name": "Aeroplan" if funded else "Skywards",
                    "airline": "Air Canada" if funded else "Emirates",
                    "origin": arguments["origin"],
                    "destination": arguments["destination"],
                    "departure_date": arguments["departure_date"],
                    "business_miles": 75000 if funded else 61000,
                    "business_tax": 80 if funded else 0,
                    "business_seats": 2,
                    "business_stops": 0,
                    "business_airlines_codes": ["AC" if funded else "EK"],
                }
            ],
        }


class ExclusionFilterClient:
    def call(self, tool, arguments):
        if tool != "search-flights":
            return {"flights": []}
        return {
            "is_complete": True,
            "flights": [
                {
                    "program": "AC",
                    "program_name": "Aeroplan",
                    "airline": "Air Canada",
                    "origin": arguments["origin"],
                    "destination": arguments["destination"],
                    "departure_date": arguments["departure_date"],
                    "business_miles": 75000,
                    "business_tax": 20,
                    "business_seats": 2,
                    "business_stops": 1,
                    "business_airlines_codes": ["XX"],
                },
                {
                    "program": "NH",
                    "program_name": "ANA Mileage Club",
                    "airline": "ANA",
                    "origin": arguments["origin"],
                    "destination": arguments["destination"],
                    "departure_date": arguments["departure_date"],
                    "business_miles": 85000,
                    "business_tax": 80,
                    "business_seats": 1,
                    "business_stops": 1,
                    "business_airlines_codes": ["NH"],
                },
            ],
        }


class AwardTripAgentTest(unittest.TestCase):
    def test_route_exclusions_are_neutral_and_configurable(self):
        neutral = agent.validate_query(
            {
                "segments": [
                    {"origin": "SFO", "destination": "PEK", "date": "2026-10-20"}
                ]
            }
        )
        self.assertEqual(neutral["excluded_airports"], [])
        self.assertEqual(neutral["excluded_airlines"], [])
        result = agent.plan_trip(
            {
                "segments": [
                    {"origin": "SFO", "destination": "PEK", "date": "2026-10-20"}
                ],
                "top_per_leg": 2,
                "excluded_airlines": ["XX"],
            },
            ExclusionFilterClient(),
        )
        self.assertEqual([plan["programs"] for plan in result["plans"]], [["NH"]])

    def test_private_config_merges_defaults_without_overriding_request(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(
                json.dumps(
                    {
                        "agent_preferences": {"example_flag": True},
                        "cabin": "business",
                        "bank_balances": {"amex": 12345},
                        "excluded_airports": ["ICN"],
                    }
                )
            )
            config = agent.load_user_config(path)
        merged = agent.apply_user_config({"cabin": "first", "segments": []}, config)
        self.assertEqual(merged["cabin"], "first")
        self.assertEqual(merged["bank_balances"], {"amex": 12345})
        self.assertEqual(merged["excluded_airports"], ["ICN"])
        self.assertNotIn("agent_preferences", merged)

    def test_html_report_contains_flight_product_details(self):
        planned = {
            "generated_at": "2026-08-01T09:00:00+00:00",
            "source": {
                "name": "Flightpoints MCP",
                "warning": "Cached discovery data.",
            },
            "reward_rules": {
                "last_verified": "2026-07-30",
                "stale": False,
                "selected_banks": ["capital_one"],
            },
            "query": {
                "segments": [
                    {"origin": "SFO", "destination": "PEK", "date": "2026-10-20"}
                ],
                "cabin": "business",
                "passengers": 1,
                "delta": 3,
                "excluded_airports": ["ICN", "GMP"],
                "excluded_airlines": ["KE", "OZ"],
                "banks": ["capital_one"],
                "point_value_cents": 1.5,
            },
            "unavailable_legs": [],
            "plans": [
                {
                    "total_points": 85000,
                    "total_flexible_points": 85000,
                    "total_tax_usd": 82.01,
                    "estimated_cost_usd": 1357.01,
                    "total_stops": 1,
                    "programs": ["AC"],
                    "funding": {
                        "status": "funded",
                        "remaining_by_bank": {"capital_one": 195322},
                    },
                    "program_requirements": [],
                    "stopover_checks": [],
                    "legs": [
                        {
                            "origin": "SFO",
                            "destination": "PEK",
                            "date": "2026-10-20",
                            "program": "AC",
                            "program_name": "Aeroplan",
                            "miles": 85000,
                            "tax": 82.01,
                            "seats": 1,
                            "stops": 1,
                            "last_seen": "2026-07-28T09:06:24Z",
                            "booking_url": "https://example.com/verify",
                            "warnings": [],
                            "segments": [
                                {
                                    "origin": "SFO",
                                    "destination": "KIX",
                                    "flight_number": "UA35",
                                    "airline_code": "UA",
                                    "airline_name": "United Airlines",
                                    "aircraft": "Boeing 777-200/300",
                                    "travel_minutes": 725,
                                    "layover_time": 1120,
                                },
                                {
                                    "origin": "KIX",
                                    "destination": "PEK",
                                    "flight_number": "NH979",
                                    "airline_code": "NH",
                                    "airline_name": "ANA",
                                    "aircraft": "Airbus A320",
                                    "travel_minutes": 215,
                                    "layover_time": 0,
                                },
                            ],
                        }
                    ],
                }
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            report = agent.write_html_report(planned, Path(directory), "plan")
            html = report.read_text()
        self.assertIn("San Francisco International Airport", html)
        self.assertIn("Boeing 777-200/300", html)
        self.assertIn("商务舱产品预估", html)
        self.assertIn("个人排除规则已应用", html)

    def test_two_leg_plan_is_ranked_and_filtered(self):
        result = agent.plan_trip(
            {
                "segments": [
                    {"origin": "sfo", "destination": "nrt", "date": "2026-10-10"},
                    {"origin": "nrt", "destination": "pek", "date": "2026-10-16"},
                ],
                "programmes": ["AC"],
                "top_per_leg": 2,
            },
            FakeClient(),
        )
        self.assertEqual(result["plans"][0]["total_points"], 150000)
        self.assertEqual(result["plans"][0]["estimated_cost_usd"], 2410)
        self.assertEqual(result["plans"][0]["programs"], ["AC"])
        self.assertEqual(result["query"]["segments"][0]["origin"], "SFO")

    def test_invalid_date_order_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "chronological"):
            agent.validate_query(
                {
                    "segments": [
                        {"origin": "SFO", "destination": "NRT", "date": "2026-10-20"},
                        {"origin": "NRT", "destination": "PEK", "date": "2026-10-10"},
                    ]
                }
            )

    def test_sse_parser_ignores_widget_metadata(self):
        raw = 'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n'
        self.assertTrue(agent.parse_mcp_response(raw)["result"]["ok"])

    def test_reversed_flexible_dates_are_not_combined(self):
        self.assertFalse(
            agent.is_chronological(
                (
                    {"date": "2026-10-12", "arrival_date": "2026-10-13"},
                    {"date": "2026-10-12"},
                )
            )
        )

    def test_transfer_ratio_and_bank_filter(self):
        rules = agent.load_reward_rules()
        query = agent.validate_query(
            {
                "segments": [
                    {"origin": "SFO", "destination": "NRT", "date": "2026-10-10"}
                ],
                "banks": ["American Express"],
            },
            rules,
        )
        self.assertIn("AC", query["allowed_programmes"])
        self.assertNotIn("UA", query["allowed_programmes"])
        transfer = agent.transfer_options("EK", 201000, ["amex"], rules)[0]
        self.assertEqual(transfer["bank_points"], 252000)
        qantas = agent.transfer_options("QF", 76100, ["amex"], rules)[0]
        self.assertEqual(qantas["bank_points"], 76500)
        bilt_atmos = agent.transfer_options("AS", 130000, ["bilt"], rules)[0]
        self.assertEqual(bilt_atmos["bank_points"], 130000)

    def test_high_fee_candidate_is_not_preselected_and_detail_failure_degrades(self):
        result = agent.plan_trip(
            {
                "segments": [
                    {"origin": "SFO", "destination": "NRT", "date": "2026-10-10"}
                ],
                "banks": ["amex"],
                "top_per_leg": 1,
            },
            FeeAndFailureClient(),
        )
        leg = result["plans"][0]["legs"][0]
        self.assertEqual(leg["program"], "AC")
        self.assertIn("temporary detail outage", leg["warnings"][0])

    def test_stopover_check_never_changes_separate_ticket_price(self):
        rules = agent.load_reward_rules()
        options = (
            {
                "program": "AC",
                "destination": "NRT",
                "date": "2026-10-10",
                "arrival_date": "2026-10-11",
            },
            {"program": "AC", "date": "2026-10-16"},
        )
        check = agent.find_stopover_checks(options, rules)[0]
        self.assertEqual(check["city"], "NRT")
        self.assertFalse(check["pricing_included"])

    def test_route_comparison_isolates_an_invalid_route(self):
        result = agent.compare_routes(
            {
                "routes": [
                    {
                        "name": "Tokyo",
                        "segments": [
                            {
                                "origin": "SFO",
                                "destination": "NRT",
                                "date": "2026-10-10",
                            }
                        ],
                    },
                    {
                        "name": "Broken",
                        "segments": [
                            {
                                "origin": "SAN FRANCISCO",
                                "destination": "PEK",
                                "date": "2026-10-10",
                            }
                        ],
                    },
                ],
                "top_per_leg": 1,
            },
            FakeClient(),
        )
        self.assertEqual(result["plans"][0]["route_name"], "Tokyo")
        self.assertEqual(result["failed_routes"][0]["name"], "Broken")

    def test_route_comparison_keeps_one_result_per_route(self):
        result = agent.compare_routes(
            {
                "routes": [
                    {
                        "name": "Tokyo",
                        "segments": [
                            {
                                "origin": "SFO",
                                "destination": "NRT",
                                "date": "2026-10-10",
                            }
                        ],
                    },
                    {
                        "name": "Seoul",
                        "segments": [
                            {
                                "origin": "SFO",
                                "destination": "ICN",
                                "date": "2026-10-10",
                            }
                        ],
                    },
                ],
                "top_per_leg": 2,
                "max_plans": 2,
            },
            FakeClient(),
        )
        self.assertEqual(
            {plan["route_name"] for plan in result["plans"]}, {"Tokyo", "Seoul"}
        )

    def test_bank_preferences_are_not_sent_to_flightpoints(self):
        client = RecordingClient()
        agent.plan_trip(
            {
                "segments": [
                    {"origin": "SFO", "destination": "NRT", "date": "2026-10-10"}
                ],
                "banks": ["amex"],
                "bank_balances": {"amex": 150000},
                "top_per_leg": 1,
            },
            client,
        )
        search_arguments = client.calls[0][1]
        self.assertNotIn("banks", search_arguments)
        self.assertNotIn("bank_balances", search_arguments)
        self.assertNotIn("programmes", search_arguments)

    def test_balances_select_banks_and_validate_aliases(self):
        query = agent.validate_query(
            {
                "segments": [
                    {"origin": "SFO", "destination": "NRT", "date": "2026-10-10"}
                ],
                "bank_balances": {"American Express": 150000, "UR": 80000},
            }
        )
        self.assertEqual(query["bank_balances"], {"amex": 150000, "chase": 80000})
        self.assertEqual(query["banks"], ["amex", "chase"])
        with self.assertRaisesRegex(ValueError, "non-negative integer"):
            agent.validate_query(
                {
                    "segments": [
                        {
                            "origin": "SFO",
                            "destination": "NRT",
                            "date": "2026-10-10",
                        }
                    ],
                    "bank_balances": {"amex": -1},
                }
            )

    def test_balance_allocation_funds_different_programmes_from_different_banks(self):
        rules = agent.load_reward_rules()
        requirements = [
            {
                "program": "AC",
                "transfer_options": agent.transfer_options(
                    "AC", 75000, ["amex", "chase"], rules
                ),
            },
            {
                "program": "UA",
                "transfer_options": agent.transfer_options(
                    "UA", 45000, ["amex", "chase"], rules
                ),
            },
        ]
        funding = agent.allocate_bank_balances(
            requirements, {"amex": 75000, "chase": 45000}
        )
        self.assertEqual(funding["status"], "funded")
        self.assertEqual(funding["total_bank_points"], 120000)
        self.assertEqual(funding["remaining_by_bank"], {"amex": 0, "chase": 0})

    def test_balance_allocation_does_not_false_fail_a_possible_split(self):
        rules = agent.load_reward_rules()
        requirements = [
            {
                "program": "AC",
                "transfer_options": agent.transfer_options(
                    "AC", 120000, ["amex", "chase"], rules
                ),
            }
        ]
        split = agent.allocate_bank_balances(
            requirements, {"amex": 60000, "chase": 60000}
        )
        single = agent.allocate_bank_balances(requirements, {"amex": 60000})
        self.assertEqual(split["status"], "manual_split_required")
        self.assertEqual(single["status"], "insufficient")

    def test_balance_allocation_uses_global_minimum_to_prove_shortfall(self):
        rules = agent.load_reward_rules()
        requirements = [
            {
                "program": "AC",
                "transfer_options": agent.transfer_options(
                    "AC", 236200, ["amex", "chase"], rules
                ),
            },
            {
                "program": "UA",
                "transfer_options": agent.transfer_options(
                    "UA", 45000, ["amex", "chase"], rules
                ),
            },
        ]
        funding = agent.allocate_bank_balances(
            requirements, {"amex": 150000, "chase": 80000}
        )
        self.assertEqual(funding["status"], "insufficient")
        self.assertEqual(funding["minimum_required"], 282000)

    def test_route_comparison_ranks_funded_plan_before_cheaper_shortfall(self):
        result = agent.compare_routes(
            {
                "routes": [
                    {
                        "name": "Funded",
                        "segments": [
                            {
                                "origin": "SFO",
                                "destination": "NRT",
                                "date": "2026-10-10",
                            }
                        ],
                    },
                    {
                        "name": "Shortfall",
                        "segments": [
                            {
                                "origin": "SFO",
                                "destination": "HND",
                                "date": "2026-10-10",
                            }
                        ],
                    },
                ],
                "bank_balances": {"amex": 75000},
                "max_plans": 2,
            },
            FundingRankingClient(),
        )
        self.assertEqual(result["plans"][0]["route_name"], "Funded")
        self.assertEqual(result["plans"][0]["funding"]["status"], "funded")
        self.assertEqual(result["plans"][1]["funding"]["status"], "insufficient")

    def test_stopover_duration_and_roundtrip_rules_are_conservative(self):
        rules = agent.load_reward_rules()
        alaska_too_long = (
            {
                "program": "AS",
                "origin": "SFO",
                "destination": "NRT",
                "date": "2026-10-01",
                "arrival_date": "2026-10-02",
            },
            {
                "program": "AS",
                "origin": "NRT",
                "destination": "PEK",
                "date": "2026-10-20",
            },
        )
        ana_one_way = (
            {
                "program": "NH",
                "origin": "SFO",
                "destination": "NRT",
                "date": "2026-10-01",
            },
            {
                "program": "NH",
                "origin": "NRT",
                "destination": "PEK",
                "date": "2026-10-05",
            },
        )
        self.assertEqual(agent.find_stopover_checks(alaska_too_long, rules), [])
        self.assertEqual(agent.find_stopover_checks(ana_one_way, rules), [])

    def test_stdio_mcp_dispatches_plan_tool(self):
        request = {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "plan-award-trip", "arguments": {"segments": []}},
        }
        planned = {
            "query": {
                "cabin": "business",
                "passengers": 1,
                "banks": [],
                "point_value_cents": 1.5,
            },
            "reward_rules": {"last_verified": "2026-07-30", "stale": False},
            "plans": [],
            "unavailable_legs": [],
        }
        stdin = io.StringIO(json.dumps(request) + "\n")
        stdout = io.StringIO()
        with (
            mock.patch.object(sys, "stdin", stdin),
            mock.patch.object(sys, "stdout", stdout),
            mock.patch.object(agent, "plan_trip", return_value=planned) as planner,
            mock.patch.object(agent, "load_user_config", return_value={}),
            mock.patch.object(
                agent,
                "write_html_report",
                return_value=Path("/tmp/award-report.html"),
            ),
        ):
            agent.run_mcp_server()
        response = json.loads(stdout.getvalue())
        self.assertFalse(response["result"]["isError"])
        self.assertEqual(response["result"]["content"][1]["type"], "resource_link")
        planner.assert_called_once_with({"segments": []})

    def test_transport_retries_transient_failure_then_returns_data(self):
        failed = types.SimpleNamespace(
            returncode=6, stdout="", stderr="Could not resolve host"
        )
        succeeded = types.SimpleNamespace(
            returncode=0,
            stdout=(
                'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":'
                '{"structuredContent":{"ok":true},"isError":false}}\n'
            ),
            stderr="",
        )
        with (
            mock.patch.object(
                agent.subprocess, "run", side_effect=[failed, succeeded]
            ) as runner,
            mock.patch.object(agent.time, "sleep"),
        ):
            result = agent.FlightpointsClient(retries=3).call("search-flights", {})
        self.assertTrue(result["ok"])
        self.assertEqual(runner.call_count, 2)

    def test_transport_failure_is_not_reported_as_empty_availability(self):
        failed = types.SimpleNamespace(
            returncode=28, stdout="", stderr="Operation timed out"
        )
        with (
            mock.patch.object(agent.subprocess, "run", return_value=failed),
            mock.patch.object(agent.time, "sleep"),
            self.assertRaisesRegex(agent.FlightpointsError, "Operation timed out"),
        ):
            agent.FlightpointsClient(retries=2).call("search-flights", {})


if __name__ == "__main__":
    unittest.main()
