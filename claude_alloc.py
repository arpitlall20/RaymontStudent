"""Optional Claude-assisted allocation.

Only used when the admin turns it on and supplies an Anthropic API key.
Privacy: names, emails, phone numbers and student IDs are NEVER sent.
Each student is sent as an alias (S1, S2, ...) with only the attributes that
matter for matching. Claude's proposal is then validated locally (capacity,
gender policy, locks) and anything it got wrong is fixed by the built-in
algorithm, so the result is always a complete, valid allocation.
"""
import json
import re

from allocator import Allocator, build_profile, gender_ok

DEFAULT_MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """You are helping the residential life team of a university residential college allocate students to units.
Each unit is a self-contained group of rooms sharing a kitchen/common area, looked after by one Resident Advisor (RA).
Goals, in priority order:
1. Never exceed a unit's capacity and always respect its gender policy.
2. Never put two students together when one has asked to avoid the other; honour mutual "preferred with" requests where possible.
3. Group students with compatible living habits (sleep schedule, cleanliness, noise tolerance, social energy) so day-to-day life in the unit is smooth.
4. Give each unit shared interests so it bonds, but a healthy mix of faculties/courses, and mix first-years with returning students so freshers have support.
5. Spread students fairly evenly so no unit is crowded while another is near-empty.
Every student must be assigned to exactly one unit unless total capacity is exhausted.
For each student give a short, specific reason (max 20 words) that an RA could read."""


def _alias_map(students):
    aliases = {}
    name_to_alias = {}
    for i, s in enumerate(students, 1):
        a = f"S{i}"
        aliases[s["id"]] = a
        for key in (s.get("name"), s.get("student_code")):
            if key:
                name_to_alias[key.strip().lower()] = a
    return aliases, name_to_alias


def _map_names(text, name_to_alias):
    out = []
    for part in re.split(r"[;,|\n]+", text or ""):
        a = name_to_alias.get(part.strip().lower())
        if a:
            out.append(a)
    return out


def _scrub(text, students):
    """Remove any student names that appear inside free text."""
    t = text or ""
    for s in students:
        for key in (s.get("name"), s.get("student_code"), s.get("email")):
            if key and len(key) > 2:
                t = re.sub(re.escape(key), "[student]", t, flags=re.I)
    return t


def build_payload(students, units, locked):
    aliases, name_to_alias = _alias_map(students)
    rows = []
    for s in students:
        rows.append({
            "alias": aliases[s["id"]],
            "gender": s.get("gender") or "",
            "year_level": s.get("year_level") or "",
            "course": s.get("course") or "",
            "faculty": s.get("faculty") or "",
            "hobbies": s.get("hobbies") or "",
            "personality": _scrub(s.get("personality"), students),
            "sleep_schedule": s.get("sleep_schedule") or "",
            "cleanliness_1to5": s.get("cleanliness") or "",
            "noise_tolerance_1to5": s.get("noise_tolerance") or "",
            "social_level_1to5": s.get("social_level") or "",
            "home_location": s.get("home_location") or "",
            "preferred_with": _map_names(s.get("preferred_with"), name_to_alias),
            "avoid": _map_names(s.get("avoid_with"), name_to_alias),
            "other_info": _scrub(s.get("other_info"), students),
            "locked_to_unit": locked.get(s["id"], (None,))[0],
        })
    unit_rows = [{
        "unit_id": u["id"],
        "name": u["name"],
        "capacity": int(u["num_rooms"]) * int(u["beds_per_room"]),
        "gender_policy": u["gender_policy"],
    } for u in units]
    return rows, unit_rows, aliases


def allocate_with_claude(students, units, locked, api_key, model=None):
    import anthropic  # imported lazily so the app runs without it

    rows, unit_rows, aliases = build_payload(students, units, locked)
    alias_to_id = {a: sid for sid, a in aliases.items()}
    valid_units = [u["unit_id"] for u in unit_rows]

    schema = {
        "type": "object",
        "properties": {
            "assignments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "student": {"type": "string"},
                        "unit_id": {"type": "integer"},
                        "reason": {"type": "string"},
                    },
                    "required": ["student", "unit_id", "reason"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["assignments"],
        "additionalProperties": False,
    }

    user_msg = (
        "Units (capacity = number of students the unit can hold):\n"
        + json.dumps(unit_rows, indent=1)
        + "\n\nStudents (anonymised). If locked_to_unit is set, that student MUST go to that unit:\n"
        + json.dumps(rows, indent=1)
        + "\n\nReturn an assignment for every student alias."
    )

    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    with client.beta.messages.stream(
        model=model or DEFAULT_MODEL,
        max_tokens=64000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        thinking={"type": "adaptive"},
        output_config={
            "effort": "high",
            "format": {"type": "json_schema", "schema": schema},
        },
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_msg}],
    ) as stream:
        message = stream.get_final_message()

    if message.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request. Use the built-in algorithm instead.")
    if message.stop_reason == "max_tokens":
        raise RuntimeError("Claude's answer was cut off (too many students for one request). Use the built-in algorithm.")
    text = next((b.text for b in message.content if b.type == "text"), "")
    data = json.loads(text)

    # ---- validate locally and repair -------------------------------------
    unit_by_id = {u["id"]: u for u in units}
    cap = {u["id"]: int(u["num_rooms"]) * int(u["beds_per_room"]) for u in units}
    used = {uid: 0 for uid in cap}
    gender_of = {s["id"]: build_profile(s)["gender"] for s in students}
    accepted, reasons = {}, {}

    for sid, (uid, room) in locked.items():
        if uid in used:
            accepted[sid] = (uid, room)
            used[uid] += 1

    for a in data.get("assignments", []):
        sid = alias_to_id.get(a.get("student"))
        uid = a.get("unit_id")
        if sid is None or sid in accepted or uid not in valid_units:
            continue
        if used[uid] >= cap[uid] or not gender_ok(unit_by_id[uid]["gender_policy"], gender_of[sid]):
            continue
        accepted[sid] = (uid, None)
        used[uid] += 1
        reasons[sid] = (a.get("reason") or "").strip()

    # Run the built-in allocator with Claude's choices locked, so it only fills gaps
    alloc = Allocator(students, units, locked=accepted, iterations=1)
    result, waitlist = alloc.run()
    fixed = 0
    for sid, r in result.items():
        if sid in reasons and reasons[sid]:
            r["reason"] = "Claude: " + reasons[sid]
        elif sid not in locked:
            fixed += 1
            r["reason"] = "Algorithm (filled gap): " + r["reason"]
    return result, waitlist, fixed
