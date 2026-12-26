"""Checks in code that an answer only contains facts found in tool results.

Prompts ask a small model to be truthful; this verifies it. Every date, clock time, ID, priority and
number in the answer must appear in the evidence (numbers may be rounded). It cannot catch a real
number attached to the wrong label: see "Known limitations" in the README.
"""
import re
from datetime import timedelta

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"

ISO = re.compile(r"\b\d{4}-(\d{2})-(\d{2})(?:T(?=\d))?")
DAY_RANGE = re.compile(rf"\b{_DAY}\s*(?:to|-|–|—|and|through|until)\s*{_DAY}\s+(?:of\s+)?{_MON}(?:,?\s*20\d\d)?\b", re.I)
DAY_MON = re.compile(rf"\b{_DAY}\s+(?:of\s+)?{_MON}(?:,?\s*20\d\d)?\b", re.I)
MON_DAY = re.compile(rf"\b{_MON}\s+{_DAY}(?:\s*(?:to|-|–|—|and|through)\s*{_DAY}(?![\d:]))?(?:,?\s*20\d\d)?\b", re.I)
CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?(?:\s*([ap])\.?m\b\.?)?", re.I)
AMPM = re.compile(r"\b(\d{1,2})\s*([ap])\.?m\b\.?", re.I)
IDS = re.compile(r"\b(?:GIFT|SOP|WO)-(?=\w*\d)\w+|\bP[1-4]\b", re.I)
NOISE = re.compile(r"PM\s?2\.5|\b(?:Tower|Data Cent(?:re|er)) \d\b|\b20\d\d\b|\+05:30|^\s*\d+[.)]\s", re.I | re.M)
NEGATION = re.compile(r"\b(?:no|not|never|cannot|incorrect|wrong)\b|n['’]t\b", re.I)
WEEKDAY = re.compile(r"\b(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\b", re.I)
LIMIT = re.compile(r"\b(?:limit|threshold|SOP)", re.I)  # "never exceeded the limit of 15" still asserts a limit
SENTENCE = re.compile(r"(?<=[.!?])\s+")
NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")


def extract(text):
    """-> dict of the checkable facts in a piece of text."""
    f = {"date": set(), "time": set(), "id": set(), "number": set()}

    def take(pattern, fn):
        nonlocal text
        text = pattern.sub(lambda m: (fn(m), " ")[1], text)

    def month(name):
        return MONTHS.index(name.lower()[:3]) + 1

    def add_clock(h, m, half):
        h = int(h) % 12 + (12 if half.lower() == "p" else 0) if half else int(h)
        f["time"].add(f"{h % 24:02d}:{m}")

    take(IDS, lambda m: f["id"].add(m[0].upper()))
    take(re.compile(r"\+05:30"), lambda m: None)
    take(ISO, lambda m: f["date"].add((int(m[1]), int(m[2]))))
    take(DAY_RANGE, lambda m: f["date"].update({(month(m[3]), int(m[1])), (month(m[3]), int(m[2]))}))
    take(DAY_MON, lambda m: f["date"].add((month(m[2]), int(m[1]))))
    take(MON_DAY, lambda m: f["date"].update({(month(m[1]), int(d)) for d in (m[2], m[3]) if d}))
    take(CLOCK, lambda m: add_clock(m[1], m[2], m[3]))
    take(AMPM, lambda m: add_clock(m[1], "00", m[2]))
    take(NOISE, lambda m: None)
    take(NUMBER, lambda m: f["number"].add(m[0].rstrip(",").replace(",", "")))
    return f


def wrong_weekdays(text, first_day, last_day):
    """'Saturday, December 10' when the 10th was a Thursday -> a correction the model can use."""
    week = {f"{d:%A}": d for d in (first_day + timedelta(n) for n in range((last_day - first_day).days + 1))}
    out = []
    for s in SENTENCE.split(text):
        dates = extract(s)["date"] & {(d.month, d.day) for d in week.values()}
        for word in WEEKDAY.findall(s):
            real = week.get(word.title())
            if real and dates and (real.month, real.day) not in dates:
                out.append(f"{word.title()} is {real}")
    return out


def ungrounded(answer, evidence, user_message, always=""):
    """Facts in `answer` that no tool returned.

    The operator's own dates, times and IDs may be echoed ("GIFT-X9 does not exist"). Their numbers
    may only be denied: asked "the peak was 15, right?", "it was not 15" passes and "it was 15" fails.
    """
    a, e, u = extract(answer), extract(evidence), extract(f"{user_message} {always}")
    bad = []
    for kind in ("date", "time", "id"):
        for x in sorted(a[kind] - e[kind] - u[kind]):
            bad.append(f"{x[1]} {MONTHS[x[0] - 1].title()}" if kind == "date" else x)
    known = [float(n) for n in e["number"]]
    affirmed = extract(" ".join(s for s in SENTENCE.split(answer)
                                if not NEGATION.search(s) or LIMIT.search(s)))["number"]
    for n in sorted(a["number"]):
        if n in u["number"] and n not in affirmed:
            continue
        decimals = len(n.partition(".")[2])
        if not any(abs(float(n) - k) <= 0.5 * 10 ** -decimals + 1e-9 for k in known):
            bad.append(n)
    return bad
