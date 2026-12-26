import csv
import json
import re

import pytest

from app import tools
from app.agent import estimate


def run(name, ctx=None, **args):
    return tools.call_tool(name, args, ctx)


def ctx(store, message="raise a work order", allowed=True):
    return tools.Context(store, "s1", message, allowed)


def test_total_matches_the_csv():
    with open(tools.DATA / "readings.csv") as f:
        expected = sum(float(r["value"]) for r in csv.DictReader(f)
                       if r["building_id"] == "GIFT-T2" and r["metric"] == "water_kl"
                       and r["timestamp"].startswith("2026-12-11"))
    ok, r = run("query_readings", building="Tower 2", metric="water_kl",
                start_date="2026-12-11", end_date="2026-12-11")
    assert ok and r["total"] == pytest.approx(expected) == 60.13
    assert "suspected leak" in r["sop_status"] and "P1" in r["sop_status"]


def test_hourly_values_carry_both_clock_styles():
    _, r = run("query_readings", building="T1", metric="pm25_ugm3", start_date="2026-12-09", end_date="2026-12-09")
    assert "no work order needed" in r["sop_status"]
    assert r["hourly"]["19:00 (7 PM)"] == 88.0 and r["hourly"]["00:00 (12 AM)"] == 16.09


def test_worst_air_quality_is_ranked_first():
    _, r = run("query_readings", building="all", metric="pm25_ugm3")
    top = r["buildings_highest_first"][0]
    assert (top["building_id"], top["max"], top["max_at"]) == ("GIFT-R1", 151.0, "2026-12-09 20:00")


@pytest.mark.parametrize("text,bid", [("gift-t2", "GIFT-T2"), ("T1", "GIFT-T1"), ("Tower 1", "GIFT-T1"),
                                      ("data center", "GIFT-D1"), ("Riverfront", "GIFT-R1"), ("R1", "GIFT-R1")])
def test_building_aliases(text, bid):
    assert tools.resolve_building(text) == bid


@pytest.mark.parametrize("text", ["GIFT-X9", "Tower", "Tower 3", "x"])
def test_unknown_or_ambiguous_building_is_an_error_not_a_guess(text):
    with pytest.raises(tools.ToolError, match="GIFT-T1"):
        tools.resolve_building(text)


def test_dates_without_data_are_refused_and_partial_ranges_are_flagged():
    ok, r = run("query_readings", building="T1", metric="energy_kwh", start_date="2026-12-01", end_date="2026-12-01")
    assert not ok and "2026-12-07 to 2026-12-13" in r["error"]
    ok, r = run("query_readings", building="T1", metric="energy_kwh", start_date="2026-12-01", end_date="2026-12-08")
    assert ok and "warning" in r


def priorities(issue, **kw):
    _, r = run("check_sop", issue=issue, **kw)
    return {p["building_id"]: p["events"][0]["priority_if_raised"][:2] for p in r["problems"]}, r


def test_chilled_water():
    prio, r = priorities("chilled_water")
    assert prio == {"GIFT-D1": "P1", "GIFT-T2": "no"}  # T2: a single 8.4 °C hour is log-only
    event = r["problems"][1]["events"][0]
    assert (event["from"], event["until"], event["hours_above_critical"], event["peak"]) == (
        "2026-12-12 14:00", "2026-12-12 18:00", 4, "11.2 °C")


def test_water_leak():
    prio, r = priorities("water_leak")
    assert prio == {"GIFT-T2": "P1", "GIFT-D1": "P1"}
    assert "isolate" in tools.find_events("GIFT-T2", "water_leak")[0]["action"]
    assert "base load" in r["problems"][1]["events"][0]["caution"]
    assert "GIFT-R1" in r["sop_does_not_apply"]


def test_indoor_air():
    assert priorities("indoor_air")[0] == {"GIFT-R1": "P2", "GIFT-T1": "no"}


def test_after_hours_energy_event_spans_midnight():
    prio, r = priorities("after_hours_energy")
    assert prio == {"GIFT-T1": "P3"} and r["within_limits"] == ["GIFT-T2"]
    assert r["problems"][0]["events"][0]["hours"] == 10
    # Asking about either day finds the whole event; the day after does not.
    assert priorities("after_hours_energy", start_date="2026-12-11", end_date="2026-12-11")[0]
    assert not priorities("after_hours_energy", start_date="2026-12-12", end_date="2026-12-12")[0]


def test_synthetic_chiller_run_of_three_mild_hours_is_p3(monkeypatch):
    pts = [(t, 8.0 if t.day == 7 and t.hour in (1, 2, 3) else 6.5)
           for t, _ in tools.READINGS["GIFT-T1", "chw_supply_temp_c"]]
    monkeypatch.setitem(tools.READINGS, ("GIFT-T1", "chw_supply_temp_c"), pts)
    assert [e["priority_if_raised"] for e in tools.find_events("GIFT-T1", "chilled_water")] == ["P3"]


def test_rules_match_sop_text():
    """RULES duplicates SOP numbers in code. If someone edits an SOP, this fails."""
    for rule in tools.RULES.values():
        numbers = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", tools.SOPS[rule["sop"]])}
        used = {float(v) for v in rule.values() if isinstance(v, (int, float))}
        assert used <= numbers, rule["sop"]


@pytest.mark.parametrize("query,sop", [("chilled water too warm", "SOP-H02"), ("suspected leak", "SOP-W01"),
                                       ("dust", "SOP-A03"), ("electricity overnight", "SOP-E04"), ("SOP-A03", "SOP-A03")])
def test_search_sops(query, sop):
    assert run("search_sops", query=query)[1]["sop_id"] == sop


def test_search_sops_admits_when_nothing_matches():
    ok, r = run("search_sops", query="fire alarm")
    assert not ok and "No SOP covers" in r["error"]


def test_results_stay_small():
    for issue in tools.RULES:
        assert estimate(run("check_sop", issue=issue)[1]) < 700
    for metric in tools.UNITS:
        for b in ("all", "T1"):
            assert estimate(run("query_readings", building=b, metric=metric)[1]) < 700


@pytest.mark.parametrize("name,args,expect", [
    ("delete_work_orders", {}, "Unknown tool"),
    ("query_readings", {"building": "T1"}, "metric"),
    ("query_readings", {"building": "T1", "metric": "humidity"}, "metric"),
    ("query_readings", {"building": "T1", "metric": "water_kl", "start_date": "yesterday"}, "start_date"),
    ("query_readings", {"building": "T1", "metric": "water_kl", "unit": "l"}, "Unknown argument"),
    ("get_building", ["T1"], "JSON object"),
])
def test_bad_calls_return_a_useful_error(name, args, expect):
    ok, r = tools.call_tool(name, args, None)
    assert not ok and expect in r["error"]


def test_work_order_is_filled_from_sop_and_is_idempotent(store):
    ok, r = run("create_work_order", ctx(store), building="D1", issue="chilled_water")
    wo = r["work_order"]
    assert ok and (wo["id"], wo["priority"], wo["team"]) == ("WO-0001", "P1", "HVAC-Critical")
    stored = store.list_work_orders()[0]["description"]  # SOP-H02 requires both of these
    assert "11.2 °C" in stored and "hours above critical: 4" in stored
    _, again = run("create_work_order", ctx(store), building="D1", issue="chilled_water", incident_date="2026-12-12")
    assert again["created"] is False and len(store.list_work_orders()) == 1
    _, other = run("create_work_order", ctx(store), building="T2", issue="water_leak")
    assert other["work_order"]["id"] == "WO-0002"  # the refused duplicate used up no number


def test_work_order_needs_consent_an_event_and_a_priority(store):
    for c, args in [(ctx(store, allowed=False), {"building": "D1", "issue": "chilled_water"}),
                    (ctx(store), {"building": "T1", "issue": "chilled_water"}),
                    # The model invents P1 for a log-only event; the operator never said it.
                    (ctx(store), {"building": "T2", "issue": "chilled_water", "priority": "P1"})]:
        ok, r = run("create_work_order", c, **args)
        assert not ok and "Not created" in r["error"]
    assert store.list_work_orders() == []
    ok, r = run("create_work_order", ctx(store, "raise a P3 work order"), building="T2",
                issue="chilled_water", priority="P3")
    assert ok and r["work_order"]["priority"] == "P3"
