"""Duty-week roster: fair auto-assignment and conflict detection.

Plain-English rules:
- Weeks belong to a semester. Each RA gets a fixed number of duty weeks per
  semester (default 1, set by the admin).
- An RA who marked a week "Can't do" is NEVER assigned to it.
- Weeks with the fewest willing RAs are filled first, so hard-to-cover weeks get covered.
- For each week, RAs who marked it "Preferred" are picked before "Available",
  and "Available" before RAs who didn't answer. Among equally keen RAs, the one
  with the fewest other options goes first, so flexible RAs don't take the only
  week someone else can do.
- Nobody goes over their quota. Weeks are never left with a gap if someone who
  still needs a week can do it.
- Weeks already ticked by hand can be kept, and auto-assign only fills the gaps.
"""
import math
import random
from collections import defaultdict

PREFS = {"preferred": "Preferred", "available": "Available", "unavailable": "Can't do"}
RANK = {"preferred": 0, "available": 1, None: 2}


def by_semester(weeks):
    groups = defaultdict(list)
    for w in weeks:
        groups[w.get("semester") or ""].append(w)
    return groups


def auto_assign(weeks, staff_ids, prefs, quota=1, keep=None, seed=7):
    """
    weeks: list of dicts {id, needed, semester} in date order
    prefs: {(user_id, week_id): 'preferred'|'available'|'unavailable'}
    keep: {week_id: set(user_ids)} existing assignments to keep
    returns {week_id: set(user_ids)}
    """
    rng = random.Random(seed)
    tiebreak = {u: rng.random() for u in staff_ids}
    result = {w["id"]: set() for w in weeks}
    for sem_weeks in by_semester(weeks).values():
        load = {u: 0 for u in staff_ids}
        for w in sem_weeks:
            for u in (keep or {}).get(w["id"], set()):
                if u in load and prefs.get((u, w["id"])) != "unavailable":
                    result[w["id"]].add(u)
                    load[u] += 1

        def options(u):
            # how many weeks in this semester the RA is keen on (fewer = harder to place)
            return sum(1 for w in sem_weeks if prefs.get((u, w["id"])) in ("preferred", "available"))

        opts = {u: options(u) for u in staff_ids}

        def willing(w):
            return [u for u in staff_ids if prefs.get((u, w["id"])) != "unavailable" and load[u] < quota
                    and u not in result[w["id"]]]

        remaining = [w for w in sem_weeks if len(result[w["id"]]) < w["needed"]]
        # Fill one spot at a time, always in the week that is hardest to fill right now
        while remaining:
            remaining.sort(key=lambda w: (len(willing(w)) - (w["needed"] - len(result[w["id"]])),
                                          w["week_start"]))
            w = remaining[0]
            cands = willing(w)
            if not cands:
                remaining.pop(0)
                continue
            cands.sort(key=lambda u: (RANK.get(prefs.get((u, w["id"])), 2), load[u], opts[u], tiebreak[u]))
            u = cands[0]
            result[w["id"]].add(u)
            load[u] += 1
            if len(result[w["id"]]) >= w["needed"]:
                remaining.pop(0)
    return result


def suggested_needed(n_weeks, n_staff, quota):
    """Spread n_staff*quota duty spots as evenly as possible over n_weeks."""
    if n_weeks <= 0:
        return []
    total = n_staff * quota
    base, extra = divmod(total, n_weeks)
    return [base + (1 if i < extra else 0) for i in range(n_weeks)]


def analyse(weeks, staff, prefs, assigned, quota=1):
    """Per-week issues, and per-RA per-semester counts."""
    staff_ids = [s["id"] for s in staff]
    names = {s["id"]: s["display_name"] for s in staff}
    week_info = {}
    for w in weeks:
        wid = w["id"]
        p = [prefs.get((u, wid)) for u in staff_ids]
        wanted = p.count("preferred")
        available = wanted + p.count("available")
        unanswered = p.count(None)
        a = assigned.get(wid, set())
        issues = []
        if available + unanswered < w["needed"]:
            issues.append(("bad", f"Short: only {available + unanswered} RA(s) could do it, {w['needed']} needed"))
        if wanted > w["needed"]:
            issues.append(("info", f"Popular: {wanted} want it, {w['needed']} spot(s)"))
        if len(a) < w["needed"]:
            issues.append(("bad", f"{w['needed'] - len(a)} spot(s) empty"))
        elif len(a) > w["needed"]:
            issues.append(("warn", f"{len(a) - w['needed']} more RA(s) than needed"))
        bad = [names.get(u, "?") for u in a if prefs.get((u, wid)) == "unavailable"]
        if bad:
            issues.append(("bad", "Assigned but said can't do: " + ", ".join(bad)))
        week_info[wid] = {"wanted": wanted, "available": available, "unanswered": unanswered, "issues": issues}

    sem_info = {}
    for sem, sem_weeks in by_semester(weeks).items():
        spots = sum(w["needed"] for w in sem_weeks)
        per_ra = {}
        for u in staff_ids:
            mine = [w for w in sem_weeks if u in assigned.get(w["id"], set())]
            per_ra[u] = {
                "count": len(mine),
                "weeks": [w.get("label") or w["week_start"] for w in mine],
                "got_pref": all(prefs.get((u, w["id"])) == "preferred" for w in mine) and bool(mine),
                "answered": sum(1 for w in sem_weeks if prefs.get((u, w["id"]))),
            }
        no_week = [names[u] for u in staff_ids if per_ra[u]["count"] < quota]
        over = [names[u] for u in staff_ids if per_ra[u]["count"] > quota]
        issues = []
        need = len(staff_ids) * quota
        if spots < need:
            issues.append(("warn", f"{spots} duty spots but {len(staff_ids)} RAs × {quota} = {need} needed. "
                                   f"Some RAs can't get a week. Use 'Spread RAs evenly' or raise RAs per week."))
        elif spots > need:
            issues.append(("warn", f"{spots} duty spots but only {need} RA-weeks available. Some weeks will stay short."))
        if no_week and any(assigned.get(w["id"]) for w in sem_weeks):
            issues.append(("bad", f"Without enough weeks yet: {', '.join(no_week)}"))
        if over:
            issues.append(("warn", f"More than {quota} week(s): {', '.join(over)}"))
        sem_info[sem] = {"per_ra": per_ra, "issues": issues, "spots": spots, "need": need}
    return week_info, sem_info


def ceil_div(a, b):
    return math.ceil(a / b) if b else 0
