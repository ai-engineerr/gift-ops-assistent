"""The tools the model can call.

Principle: the model picks a tool and words the answer; code does every sum, comparison and
SOP rule. Each tool returns a small dict (a few hundred tokens at most), never raw rows.
"""
import csv
import json
import math
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

DATA = Path(os.getenv("DATA_DIR", Path(__file__).parent.parent / "data"))

BUILDINGS = {b["building_id"]: b for b in json.loads((DATA / "buildings.json").read_text("utf-8"))}
SOPS = {}
for _p in sorted((DATA / "sops").glob("*.md")):
    _text = _p.read_text("utf-8")
    SOPS[re.search(r"SOP-\w+", _text)[0]] = _text

UNITS = {"energy_kwh": "kWh", "water_kl": "kl", "chw_supply_temp_c": "°C", "pm25_ugm3": "µg/m³"}
SUMMABLE = {"energy_kwh", "water_kl"}  # a "total temperature" is meaningless

READINGS = {}  # (building_id, metric) -> [(datetime, value)], hourly, sorted
with open(DATA / "readings.csv", newline="", encoding="utf-8") as _f:
    for _r in csv.DictReader(_f):
        _ts = datetime.fromisoformat(_r["timestamp"]).replace(tzinfo=None)  # file is all IST
        READINGS.setdefault((_r["building_id"], _r["metric"]), []).append((_ts, float(_r["value"])))
for _s in READINGS.values():
    _s.sort()

FIRST_DAY = min(s[0][0] for s in READINGS.values()).date()
LAST_DAY = max(s[-1][0] for s in READINGS.values()).date()
HOUR = timedelta(hours=1)


class ToolError(Exception):
    """A problem the model (or operator) can act on. The text goes back to the model."""


@dataclass
class Context:
    """What a tool may know about the request, set by the server and never by the model."""
    store: object
    session_id: str
    user_message: str
    may_create_work_order: bool


# ---------------------------------------------------------------- helpers

def resolve_building(text):
    """'GIFT-T2', 't2', 'Tower 2', 'data centre' -> building_id. Never guesses."""
    key = re.sub(r"[^a-z0-9]", "", text.lower().replace("center", "centre"))
    for bid, b in BUILDINGS.items():
        if key in (bid.lower().replace("-", ""), bid.lower().split("-")[1],
                   re.sub(r"[^a-z0-9]", "", b["name"].lower())):
            return bid
    hits = [bid for bid, b in BUILDINGS.items()
            if len(key) > 3 and key in re.sub(r"[^a-z0-9]", "", (b["name"] + b["type"]).lower())]
    if len(hits) == 1:
        return hits[0]
    known = ", ".join(f"{i} ({b['name']})" for i, b in BUILDINGS.items())
    problem = "matches more than one building" if hits else "does not exist"
    raise ToolError(f"Building '{text}' {problem}. The only monitored buildings are: {known}.")


def is_all(text):
    return text.strip().lower() in ("", "all", "any", "all buildings", "*")


def stamp(ts):
    return ts.strftime("%Y-%m-%d %H:%M")


def runs(points):
    """Split time-sorted points into groups of consecutive hours."""
    out = []
    for p in points:
        if out and p[0] - out[-1][-1][0] == HOUR:
            out[-1].append(p)
        else:
            out.append([p])
    return out


# ---------------------------------------------------------------- arguments

class Dates(BaseModel):
    start_date: date = Field(FIRST_DAY, description="First day, YYYY-MM-DD")
    end_date: date = Field(LAST_DAY, description="Last day, inclusive, YYYY-MM-DD. Same as start_date for one day")

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _trim(cls, v):
        return v[:10] if isinstance(v, str) else v  # tolerate 2026-12-11T00:00:00

    def check(self):
        """Refuse ranges with no data; -> the period really covered, with a warning if it was cut."""
        if self.end_date < self.start_date:
            raise ToolError("end_date is before start_date.")
        if self.end_date < FIRST_DAY or self.start_date > LAST_DAY:
            raise ToolError(f"No readings exist for {self.start_date} to {self.end_date}. "
                            f"Data covers only {FIRST_DAY} to {LAST_DAY}.")
        out = {"period": f"{max(self.start_date, FIRST_DAY)} to {min(self.end_date, LAST_DAY)}"}
        if self.start_date < FIRST_DAY or self.end_date > LAST_DAY:
            out["warning"] = (f"Requested {self.start_date} to {self.end_date}, but data covers only "
                              f"{FIRST_DAY} to {LAST_DAY}. Tell the operator.")
        return out


Issue = Literal["chilled_water", "water_leak", "indoor_air", "after_hours_energy"]
ISSUE_HELP = ("chilled_water = chiller temperature; water_leak = night water flow; indoor_air = PM2.5; "
              "after_hours_energy = office equipment left running overnight")


class GetBuilding(BaseModel):
    building: str = Field("all", description="Building ID or name, or 'all'")


class QueryReadings(Dates):
    building: str = Field(description="Building ID or name, or 'all' to compare buildings")
    metric: Literal["energy_kwh", "water_kl", "chw_supply_temp_c", "pm25_ugm3"]


class CheckSop(Dates):
    issue: Issue = Field(description=ISSUE_HELP)
    building: str = Field("all", description="Building ID or name, or 'all'")


class SearchSops(BaseModel):
    query: str = Field(min_length=1, description="Topic, e.g. 'chilled water too warm'")


class CreateWorkOrder(BaseModel):
    building: str = Field(description="One building ID or name")
    issue: Issue = Field(description=ISSUE_HELP)
    incident_date: date | None = Field(None, description="Day of the incident, YYYY-MM-DD, if known")
    priority: Literal["", "P1", "P2", "P3"] = Field("", description="Only if the operator named one")


class ListWorkOrders(BaseModel):
    pass


# ---------------------------------------------------------------- read tools

def get_building(a, ctx=None):
    """Look up a building's type, floors, area, facility manager and maintenance teams."""
    if is_all(a.building):
        return {"buildings": list(BUILDINGS.values())}
    return BUILDINGS[resolve_building(a.building)]


def query_readings(a, ctx=None):
    """Get total, average, minimum and maximum (with times) of one metric over a date range. \
Use for amounts, comparisons and 'which building was highest'."""
    out = {"metric": a.metric, "unit": UNITS[a.metric], **a.check()}
    ids = list(BUILDINGS) if is_all(a.building) else [resolve_building(a.building)]
    rows = []
    for bid in ids:
        pts = [p for p in READINGS[bid, a.metric] if a.start_date <= p[0].date() <= a.end_date]
        rows.append({"building_id": bid, "name": BUILDINGS[bid]["name"], **_stats(pts, a.metric),
                     "sop_status": sop_status(bid, a.metric, a.start_date, a.end_date)})
    if len(ids) > 1:
        rows.sort(key=lambda r: -r["max"])
        out["buildings_highest_first"] = rows
        return out
    out.update(rows[0])
    if a.start_date == a.end_date:
        # Both clock styles: asked about "7 pm", the model used to read the 07:00 value.
        out["hourly"] = {f"{t:%H:%M} ({t.hour % 12 or 12} {t:%p})": v for t, v in pts}
    else:
        days = sorted({t.date() for t, _ in pts})
        key = "total" if a.metric in SUMMABLE else "max"
        out[f"daily_{key}"] = {str(d): _stats([p for p in pts if p[0].date() == d], a.metric)[key] for d in days}
    return out


def _stats(pts, metric):
    vals = [v for _, v in pts]
    hi, lo = max(pts, key=lambda p: p[1]), min(pts, key=lambda p: p[1])
    s = {"max": hi[1], "max_at": stamp(hi[0]), "min": lo[1], "min_at": stamp(lo[0]),
         "average_per_hour": round(sum(vals) / len(vals), 2)}
    if metric in SUMMABLE:
        s = {"total": round(sum(vals), 2), **s}
    return s


# Everyday words operators use -> words the SOPs use.
SYNONYMS = {"power": "energy", "electricity": "energy", "overnight": "after", "cooling": "chilled",
            "chiller": "chilled", "aqi": "pm2.5", "dust": "pm2.5", "pollution": "pm2.5", "flow": "water"}


def _terms(text):
    words = (w.rstrip("s") for w in re.findall(r"[a-z0-9]+(?:\.\d+)?", text.lower()))
    return {SYNONYMS.get(w, w) for w in words}


def search_sops(a, ctx=None):
    """Find the standard operating procedure (SOP) for a topic: thresholds, priorities, actions."""
    # ponytail: idf-weighted term overlap; 4 short docs. Use SQLite FTS5 or embeddings at ~50+ SOPs.
    query, docs = _terms(a.query), {i: _terms(t) for i, t in SOPS.items()}

    def score(sop_id):
        total = 0.0
        for w in query & docs[sop_id]:
            idf = math.log(len(docs) / sum(w in d for d in docs.values()))
            total += idf * (3 if w in _terms(SOPS[sop_id].splitlines()[0]) else 1)
        return total

    best = max(SOPS, key=score)
    if score(best) < 1:
        titles = [t.splitlines()[0].lstrip("# ") for t in SOPS.values()]
        raise ToolError(f"No SOP covers '{a.query}'. The only SOPs are: {'; '.join(titles)}.")
    return {"sop_id": best, "text": SOPS[best]}


# ---------------------------------------------------------------- SOP rules as code
# These numbers mirror data/sops/*.md. test_rules_match_sop_text fails if the two drift apart.
RULES = {
    "chilled_water": {"sop": "SOP-H02", "problem": "chilled water too warm", "metric": "chw_supply_temp_c", "team": "hvac_team",
                      "normal_max": 7.5, "critical": 9.0, "long_hours": 3},
    "water_leak": {"sop": "SOP-W01", "problem": "water flow too high at night, suspected leak", "metric": "water_kl", "team": "plumbing_team",
                   "limit": 1.0, "min_hours": 2, "isolate": 3.0},
    "indoor_air": {"sop": "SOP-A03", "problem": "PM2.5 raised", "metric": "pm25_ugm3", "team": "hvac_team",
                   "advisory": 60, "limit": 100, "min_hours": 2, "notify": 150},
    "after_hours_energy": {"sop": "SOP-E04", "problem": "energy use too high after hours", "metric": "energy_kwh", "team": "hvac_team",
                           "percent": 45, "min_hours": 4},
}


def not_applicable(issue, b):
    if issue == "water_leak" and b["type"] == "residential":
        return "residential buildings are excluded from the night-flow rule"
    if issue == "after_hours_energy" and b["type"] != "commercial office":
        return "SOP applies to commercial offices only"


def _event(run, unit, priority, action, **extra):
    peak = max(run, key=lambda p: p[1])
    return {"from": stamp(run[0][0]), "until": stamp(run[-1][0] + HOUR), "hours": len(run),
            "peak": f"{peak[1]} {unit}", "peak_at": stamp(peak[0]), **extra,
            "priority_if_raised": priority or "none (no work order needed)", "action": action}


def find_events(bid, issue):
    """Every SOP threshold event for one building over the whole data set."""
    r, b = RULES[issue], BUILDINGS[bid]
    pts = READINGS[bid, r["metric"]]
    events = []
    if issue == "chilled_water":
        for run in runs([p for p in pts if p[1] > r["normal_max"]]):
            hot = sum(v > r["critical"] for _, v in run)
            action = "Log it and keep monitoring."
            priority = None
            if hot and b["type"] == "data centre":
                priority, action = "P1", ("Notify the facility manager immediately. Check the standby chiller "
                                          "and start it if the duty chiller has tripped.")
            elif hot:
                priority, action = "P2", "HVAC team to investigate the chiller."
            elif len(run) >= r["long_hours"]:
                priority, action = "P3", "HVAC team to investigate the chiller."
            events.append(_event(run, "°C", priority, action, hours_above_critical=hot,
                                 critical_limit=f"{r['critical']} °C"))
    elif issue == "water_leak":
        night = [p for p in pts if p[0].hour < 6 and p[1] > r["limit"]]
        for run in runs(night):
            if len(run) >= r["min_hours"]:
                action = "Facility manager to check meter readings for each floor on site within 4 hours."
                if max(v for _, v in run) > r["isolate"]:
                    action += " Flow is above 3.0 kl/h: isolate riser valves floor by floor until the leak is found."
                events.append(_event(run, "kl/h", "P1", action))
    elif issue == "indoor_air":
        for run in runs([p for p in pts if p[1] >= r["advisory"]]):
            over = max((len(x) for x in runs([p for p in run if p[1] > r["limit"]])), default=0)
            action, priority = "Advisory only. Mention it in the daily report.", None
            if over >= r["min_hours"]:
                priority, action = "P2", "Inspect the AHU filters and fresh-air dampers."
            if max(v for _, v in run) > r["notify"]:
                action += " Notify the facility manager and tell occupants to keep windows closed."
            events.append(_event(run, "µg/m³", priority, action, hours_above_limit=over,
                                 work_order_limit=f"{r['limit']} µg/m³"))
    else:
        day = [v for t, v in pts if t.weekday() < 5 and 8 <= t.hour < 20]
        day_avg = sum(day) / len(day)
        late = [p for p in pts if (p[0].hour >= 20 or p[0].hour < 6) and p[1] > day_avg * r["percent"] / 100]
        for run in runs(late):
            if len(run) >= r["min_hours"]:
                avg = sum(v for _, v in run) / len(run)
                events.append(_event(run, "kWh", "P3", "Check the BMS schedules and equipment left running.",
                                     average_after_hours_kwh=round(avg, 1), daytime_average_kwh=round(day_avg, 1),
                                     percent_of_daytime=round(100 * avg / day_avg, 1)))
    # A leak starts and stops. If *every* hour of the week is over the limit it is probably base load.
    if issue == "water_leak" and events and min(v for _, v in pts) > r["limit"]:
        for e in events:
            e["caution"] = (f"The SOP limit of {r['limit']} kl/h was exceeded and the SOP asks for a P1 work order. "
                            f"But flow here is over the limit in every hour of the week (lowest "
                            f"{min(v for _, v in pts)} kl/h), day and night, so it may be normal base load. "
                            "Tell the operator both, and to confirm with the facility manager.")
    return events


def check_sop(a, ctx=None):
    """Check readings against the SOP limits and list any problems, with times, peak, priority and team. \
Use for 'was anything wrong', 'any leak', 'left running overnight', 'any alerts'. Does not say what to do about it."""
    rule = RULES[a.issue]
    ids = list(BUILDINGS) if is_all(a.building) else [resolve_building(a.building)]
    out = {"sop_id": rule["sop"], "looking_for": rule["problem"],  # without this it once said "too cold"
           **a.check(), "problems": [], "within_limits": [], "sop_does_not_apply": {}}
    for bid in ids:
        b = BUILDINGS[bid]
        if why := not_applicable(a.issue, b):
            out["sop_does_not_apply"][bid] = why
            continue
        events = [e for e in find_events(bid, a.issue) if overlaps(e, a.start_date, a.end_date)]
        if not events:
            out["within_limits"].append(bid)
            continue
        # Leave the action out: the SOP text is the source for that, so the model must go and read it.
        events = [{k: v for k, v in e.items() if k != "action"} for e in events]
        entry = {"building_id": bid, "name": b["name"], "responsible_team": b[rule["team"]],
                 "facility_manager": b["facility_manager"], "event_count": len(events)}
        if len(events) > 3:  # keep the result small: worst event only
            events = [worst(events)]
            entry["showing"] = "worst event only"
        out["problems"].append({**entry, "events": events})
    return out


def sop_status(bid, metric, first, last):
    """One line on whether the SOP limits were crossed, so the model never has to judge a reading itself."""
    issue, rule = next((i, r) for i, r in RULES.items() if r["metric"] == metric)
    if not_applicable(issue, BUILDINGS[bid]):
        return f"{rule['sop']} does not apply to this building"
    events = [e for e in find_events(bid, issue) if overlaps(e, first, last)]
    if not events:
        return f"{rule['sop']}: no problem"
    e = worst(events)
    status = f"{rule['sop']}: {rule['problem']}, {e['from']} to {e['until']}, work order priority if raised: {e['priority_if_raised']}"
    return status + (". May be normal base load; confirm with the facility manager" if "caution" in e else "")


def overlaps(event, first, last):
    return event["from"] < f"{last} 24:00" and event["until"] > f"{first} 00:00"


def worst(events):
    return min(events, key=lambda e: (e["priority_if_raised"], -float(e["peak"].split()[0])))


# ---------------------------------------------------------------- work orders

def create_work_order(a, ctx):
    """Create a work order for a building problem. Only when the operator explicitly asks for one. \
Team, priority and evidence are filled in from the SOP and readings."""
    if not ctx.may_create_work_order:
        raise ToolError("Not created: the operator has not asked for a work order in this message. "
                        "Answer the question; you may offer to raise one.")
    bid = resolve_building(a.building)
    b, rule = BUILDINGS[bid], RULES[a.issue]
    if why := not_applicable(a.issue, b):
        raise ToolError(f"Not created: {why}.")
    events = find_events(bid, a.issue)
    if a.incident_date:
        events = [e for e in events if overlaps(e, a.incident_date, a.incident_date)]
    if not events:
        raise ToolError(f"Not created: readings show no {rule['sop']} event at {bid}"
                        + (f" on {a.incident_date}." if a.incident_date else "."))
    event = worst(events)
    # A model-supplied priority only counts if the operator really typed it.
    asked = a.priority if a.priority and re.search(rf"\b{a.priority}\b", ctx.user_message, re.I) else None
    priority = asked or event["priority_if_raised"]
    if not priority.startswith("P"):
        raise ToolError(f"Not created: {rule['sop']} needs no work order for this event (peak {event['peak']} at "
                        f"{event['peak_at']}). If the operator still wants one, ask them which priority: P1, P2 or P3.")
    facts = "; ".join(f"{k.replace('_', ' ')}: {v}" for k, v in event.items() if k != "action")
    order, created = ctx.store.create_work_order(
        session_id=ctx.session_id, building_id=bid, sop_id=rule["sop"], priority=priority,
        team=b[rule["team"]], facility_manager=b["facility_manager"], incident_from=event["from"],
        description=f"{event['action']} Evidence: {facts}")
    # Leave out the description: given "start the standby if the duty chiller has tripped", a small
    # model reports that the chiller did trip. The full text is stored and served by GET /work-orders.
    shown = {k: v for k, v in order.items() if k not in ("session_id", "description", "created_at")}
    return {"created": created, **({} if created else {"note": "This incident already had a work order."}),
            "work_order": shown, "peak": event["peak"], "peak_at": event["peak_at"], "hours": event["hours"]}


def list_work_orders(a, ctx):
    """List the work orders already in the system."""
    orders = ctx.store.list_work_orders()
    keep = ("id", "building_id", "sop_id", "priority", "team", "status", "incident_from")
    # ponytail: newest 10 only, so the result stays small. Add filters when there are more.
    return {"count": len(orders), "newest_first": [{k: o[k] for k in keep} for o in orders[::-1][:10]]}


# ---------------------------------------------------------------- registry

TOOLS = {f.__name__: (f, model) for f, model in [
    (get_building, GetBuilding), (query_readings, QueryReadings), (check_sop, CheckSop),
    (search_sops, SearchSops), (create_work_order, CreateWorkOrder), (list_work_orders, ListWorkOrders)]}


def schemas():
    out = []
    for name, (fn, model) in TOOLS.items():
        s = model.model_json_schema()
        props = {}
        # Dates last: with them first, the model tended to garble the arguments that followed.
        for key, p in sorted(s.get("properties", {}).items(), key=lambda kv: "date" in kv[0]):
            p = {**p, **p.pop("anyOf", [{}])[0]}  # Optional[date] -> date; small models trip on anyOf
            props[key] = {k: v for k, v in p.items() if k in ("type", "description", "enum") and v != ""}
            if "enum" in props[key]:
                props[key]["enum"] = [e for e in props[key]["enum"] if e]
        out.append({"type": "function", "function": {
            "name": name, "description": fn.__doc__.strip(),
            "parameters": {"type": "object", "properties": props, "required": s.get("required", [])}}})
    return out


def call_tool(name, args, ctx):
    """Run one tool. Never raises for bad model output: -> (ok, result dict)."""
    if name not in TOOLS:
        return False, {"error": f"Unknown tool '{name}'. Available tools: {', '.join(TOOLS)}."}
    fn, model = TOOLS[name]
    if not isinstance(args, dict):
        return False, {"error": f"Arguments for {name} must be a JSON object."}
    args = {k: v for k, v in args.items() if v is not None}
    if unknown := set(args) - set(model.model_fields):
        return False, {"error": f"Unknown argument(s) {sorted(unknown)} for {name}. "
                                f"Allowed: {list(model.model_fields)}."}
    try:
        return True, fn(model(**args), ctx)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
        return False, {"error": f"Wrong arguments for {name}. {problems}"}
    except ToolError as e:
        return False, {"error": str(e)}
