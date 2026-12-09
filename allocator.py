"""Room allocation logic.

How it works (deterministic, runs fully offline):

1. Every student is turned into a profile: sleep schedule, cleanliness, noise
   tolerance, social energy, hobbies, personality traits, course/faculty,
   year level, gender, and any "preferred with" / "avoid" names.
   Free-text "personality"/"nature" answers are read for keywords
   (e.g. "night owl", "introvert", "tidy", "loves footy").

2. Every pair of students gets a compatibility score (0..1, plus bonuses or
   penalties). LIVING HABITS are matched on similarity (a night owl next to an
   early riser is the main source of unit conflict), SHARED HOBBIES add a
   bonus, mutual roommate requests add a big bonus, "avoid" requests a big
   penalty.

3. Each unit is scored as: sum of pairwise compatibility of everyone in it
   + a DIVERSITY bonus (mix of faculties, and first-years mixed with returning
   students so freshers have someone who knows the college)
   - hard penalties for breaking the unit's gender policy or capacity.

4. A greedy pass fills the units, then a local search tries thousands of
   swaps/moves and keeps any that raise the total score. A fixed random seed
   makes results repeatable. Locked students are never moved.

5. Inside each unit, students are placed in rooms: shared rooms pair the most
   compatible people; single rooms are ordered so early sleepers sit next to
   each other and night owls next to each other.
"""
import random
import re
from collections import Counter, defaultdict
from itertools import combinations

# ---------------------------------------------------------------- parsing ---

TRAIT_KEYWORDS = {
    "quiet": ["quiet", "reserved", "calm", "shy", "introvert", "keeps to self", "private"],
    "outgoing": ["outgoing", "extrovert", "social", "party", "bubbly", "loud", "energetic", "chatty", "talkative"],
    "studious": ["studious", "focused", "academic", "hardworking", "hard-working", "driven", "nerd", "bookworm"],
    "organised": ["organised", "organized", "tidy", "neat", "clean", "structured", "planner"],
    "relaxed": ["relaxed", "chill", "laid back", "laid-back", "easygoing", "easy-going", "go with the flow"],
    "creative": ["creative", "artistic", "musical", "artsy"],
    "sporty": ["sporty", "athletic", "active", "fitness", "gym"],
    "leader": ["leader", "confident", "organiser", "organizer", "initiative"],
}

INCOMPATIBLE_TRAITS = [("quiet", "outgoing"), ("organised", "relaxed")]

SLEEP_EARLY = ["early", "morning", "early bird", "before 10", "before 11", "lark"]
SLEEP_LATE = ["late", "night owl", "night", "after midnight", "after 12", "owl"]


def _num(value, lo=1, hi=5):
    """Pull a number out of '4', '4/5', 'High', 'very tidy' etc."""
    if value is None:
        return None
    s = str(value).strip().lower()
    if not s:
        return None
    m = re.search(r"\d+(\.\d+)?", s)
    if m:
        v = float(m.group())
        if hi == 5 and v > 5 and v <= 10:  # someone used a 1-10 scale
            v = v / 2
        return max(lo, min(hi, v))
    words = {
        "very low": 1, "low": 2, "medium": 3, "moderate": 3, "average": 3, "mid": 3,
        "high": 4, "very high": 5, "very": 5,
        "messy": 1.5, "tidy": 4.5, "neat": 4.5, "clean": 4.5,
        "quiet": 1.5, "loud": 4.5, "noisy": 4.5,
        "introvert": 1.5, "ambivert": 3, "extrovert": 4.5,
    }
    for w in sorted(words, key=len, reverse=True):
        if w in s:
            return float(words[w])
    return None


def _split_list(text):
    if not text:
        return []
    parts = re.split(r"[;,/|\n]+|\band\b", str(text).lower())
    return [p.strip() for p in parts if p.strip()]


HOBBY_SYNONYMS = {
    "football": "soccer", "footy": "afl", "aussie rules": "afl", "basketball": "basketball",
    "gym": "fitness", "working out": "fitness", "weights": "fitness", "running": "running",
    "jogging": "running", "video games": "gaming", "videogames": "gaming", "games": "gaming",
    "playing guitar": "music", "guitar": "music", "piano": "music", "singing": "music",
    "drums": "music", "music": "music", "band": "music", "reading": "reading", "books": "reading",
    "cooking": "cooking", "baking": "cooking", "hiking": "hiking", "bushwalking": "hiking",
    "photography": "photography", "drawing": "art", "painting": "art", "art": "art",
    "dance": "dance", "dancing": "dance", "swimming": "swimming", "surfing": "surfing",
    "movies": "film", "films": "film", "cinema": "film", "anime": "anime", "coding": "coding",
    "programming": "coding", "chess": "board games", "board games": "board games",
    "volunteering": "volunteering", "debating": "debating", "theatre": "theatre", "drama": "theatre",
    "rugby": "rugby", "netball": "netball", "tennis": "tennis", "cricket": "cricket", "yoga": "yoga",
}


def _norm_hobby(h):
    h = h.strip().lower()
    for k in sorted(HOBBY_SYNONYMS, key=len, reverse=True):
        if k in h:
            return HOBBY_SYNONYMS[k]
    return h


def _sleep(text, personality):
    s = (text or "").lower()
    if not s:
        s = (personality or "").lower()
    if any(k in s for k in ["flexible", "varies", "depends", "normal", "average"]):
        return 0
    late = any(k in s for k in SLEEP_LATE)
    early = any(k in s for k in SLEEP_EARLY)
    if late and not early:
        return 1
    if early and not late:
        return -1
    m = re.search(r"(\d{1,2})(?::\d\d)?\s*(am|pm)?", s)
    if m and text:
        h, ap = int(m.group(1)), m.group(2)
        if ap == "am" or h <= 4 or h == 12:
            return 1          # midnight or later
        if h == 11:
            return 0
        if 7 <= h <= 10:
            return -1
    return None


def _gender(g):
    g = (g or "").strip().lower()
    if g in ("f", "female", "woman", "w", "girl"):
        return "f"
    if g in ("m", "male", "man", "boy"):
        return "m"
    return "x" if g else ""


def _year(y):
    s = (y or "").strip().lower()
    if not s:
        return None
    if "first" in s or "fresh" in s:
        return 1
    if "second" in s:
        return 2
    if "third" in s:
        return 3
    if "fourth" in s or "honours" in s:
        return 4
    if "post" in s or "master" in s or "phd" in s:
        return 5
    m = re.search(r"\d", s)
    return int(m.group()) if m else None


def build_profile(s):
    """s is a dict (sqlite row converted) of a student."""
    personality = " ".join([s.get("personality") or "", s.get("other_info") or ""]).lower()
    traits = set()
    for trait, kws in TRAIT_KEYWORDS.items():
        if any(k in personality for k in kws):
            traits.add(trait)

    social = _num(s.get("social_level"))
    if social is None:
        social = _num(s.get("personality"))
    if social is None:
        if "outgoing" in traits:
            social = 4.5
        elif "quiet" in traits:
            social = 1.8

    clean = _num(s.get("cleanliness"))
    if clean is None and "organised" in traits:
        clean = 4.5

    noise = _num(s.get("noise_tolerance"))

    hobbies = {_norm_hobby(h) for h in _split_list(s.get("hobbies"))}
    for trait in ("sporty", "creative"):
        if trait in traits:
            hobbies.add("_" + trait)

    def name_set(text):
        return {x.strip().lower() for x in re.split(r"[;,|\n]+", text or "") if x.strip()}

    return {
        "id": s["id"],
        "code": (s.get("student_code") or "").strip().lower(),
        "name": (s.get("name") or "").strip().lower(),
        "gender": _gender(s.get("gender")),
        "year": _year(s.get("year_level")),
        "faculty": (s.get("faculty") or s.get("course") or "").strip().lower(),
        "course": (s.get("course") or "").strip().lower(),
        "hobbies": hobbies,
        "traits": traits,
        "sleep": _sleep(s.get("sleep_schedule"), s.get("personality")),
        "clean": clean,
        "noise": noise,
        "social": social,
        "prefer": name_set(s.get("preferred_with")),
        "avoid": name_set(s.get("avoid_with")),
    }


# -------------------------------------------------------------- scoring ----

WEIGHTS = {
    "sleep": 0.25,
    "clean": 0.20,
    "noise": 0.15,
    "social": 0.10,
    "hobbies": 0.20,
    "traits": 0.10,
}
PREFER_BONUS = 0.6
AVOID_PENALTY = 3.0
FACULTY_DIVERSITY_WEIGHT = 0.35   # per member, scaled by distinct-faculty ratio
YEAR_MIX_WEIGHT = 0.25            # per member when freshers and returners are mixed
SAME_COURSE_CLUSTER_PENALTY = 0.15  # per extra person from the same faculty beyond 1/3 of the unit
GENDER_PENALTY = 50.0


def _scale_sim(a, b, span=4.0):
    if a is None or b is None:
        return 0.5
    return 1 - abs(a - b) / span


def _mentions(p, names):
    return (p["code"] and p["code"] in names) or (p["name"] and p["name"] in names)


def pair_score(a, b):
    s = 0.0
    if a["sleep"] is None or b["sleep"] is None:
        s += WEIGHTS["sleep"] * 0.5
    else:
        s += WEIGHTS["sleep"] * (1 - abs(a["sleep"] - b["sleep"]) / 2)
    s += WEIGHTS["clean"] * _scale_sim(a["clean"], b["clean"])
    # noise: what matters is the quieter person's tolerance vs the louder person's social level
    s += WEIGHTS["noise"] * _scale_sim(a["noise"], b["noise"])
    s += WEIGHTS["social"] * _scale_sim(a["social"], b["social"])
    if a["hobbies"] and b["hobbies"]:
        shared = len(a["hobbies"] & b["hobbies"])
        s += WEIGHTS["hobbies"] * min(1.0, shared / 2)
    else:
        s += WEIGHTS["hobbies"] * 0.2
    if a["traits"] and b["traits"]:
        t = len(a["traits"] & b["traits"]) * 0.5
        for x, y in INCOMPATIBLE_TRAITS:
            if (x in a["traits"] and y in b["traits"]) or (y in a["traits"] and x in b["traits"]):
                t -= 0.5
        s += WEIGHTS["traits"] * max(-1.0, min(1.0, t))
    else:
        s += WEIGHTS["traits"] * 0.3
    if _mentions(b, a["prefer"]) or _mentions(a, b["prefer"]):
        s += PREFER_BONUS
    if _mentions(b, a["avoid"]) or _mentions(a, b["avoid"]):
        s -= AVOID_PENALTY
    return s


def gender_ok(policy, gender):
    if policy == "female":
        return gender == "f"
    if policy == "male":
        return gender == "m"
    return True


class Allocator:
    def __init__(self, students, units, locked=None, seed=42, iterations=None):
        """
        students: list of dicts (student rows)
        units: list of dicts with id, num_rooms, beds_per_room, gender_policy
        locked: {student_id: (unit_id, room_number or None)}
        """
        self.rng = random.Random(seed)
        self.profiles = {s["id"]: build_profile(s) for s in students}
        self.ids = [s["id"] for s in students]
        self.units = {u["id"]: dict(u) for u in units}
        for u in self.units.values():
            u["capacity"] = int(u["num_rooms"]) * int(u["beds_per_room"])
        self.locked = {sid: v for sid, v in (locked or {}).items() if sid in self.profiles and v[0] in self.units}
        self.iterations = iterations or max(4000, 120 * len(self.ids))
        self._pair = {}

    # pair cache
    def ps(self, a, b):
        key = (a, b) if a < b else (b, a)
        v = self._pair.get(key)
        if v is None:
            v = pair_score(self.profiles[a], self.profiles[b])
            self._pair[key] = v
        return v

    def unit_score(self, uid, members):
        if not members:
            return 0.0
        u = self.units[uid]
        n = len(members)
        score = 0.0
        for a, b in combinations(members, 2):
            score += self.ps(a, b)
        # Normalise pairwise sum so big and small units weigh fairly (avg compat * n)
        if n > 1:
            score = score / (n - 1)
        profs = [self.profiles[m] for m in members]
        facs = [p["faculty"] for p in profs if p["faculty"]]
        if facs:
            distinct = len(set(facs))
            score += FACULTY_DIVERSITY_WEIGHT * n * (distinct / len(facs))
            most = Counter(facs).most_common(1)[0][1]
            limit = max(2, n // 3)
            if most > limit:
                score -= SAME_COURSE_CLUSTER_PENALTY * (most - limit) * 3
        years = [p["year"] for p in profs if p["year"]]
        if years:
            fresh = sum(1 for y in years if y == 1)
            ret = len(years) - fresh
            if fresh and ret:
                balance = min(fresh, ret) / max(fresh, ret)
                score += YEAR_MIX_WEIGHT * n * (0.5 + 0.5 * balance)
        bad = sum(1 for p in profs if not gender_ok(u["gender_policy"], p["gender"]))
        score -= GENDER_PENALTY * bad
        return score

    def run(self):
        assign = defaultdict(list)       # unit -> [student ids]
        where = {}
        for sid, (uid, _room) in self.locked.items():
            assign[uid].append(sid)
            where[sid] = uid

        free = [sid for sid in self.ids if sid not in where]
        # Hardest-to-place first: gender-restricted, with requests, then the rest
        def hardness(sid):
            p = self.profiles[sid]
            return (-(len(p["avoid"]) + len(p["prefer"])), self.rng.random())
        free.sort(key=hardness)

        waitlist = []
        unit_ids = list(self.units)
        for sid in free:
            best, best_gain = None, None
            for uid in unit_ids:
                if len(assign[uid]) >= self.units[uid]["capacity"]:
                    continue
                if not gender_ok(self.units[uid]["gender_policy"], self.profiles[sid]["gender"]):
                    gain_pen = -GENDER_PENALTY
                else:
                    gain_pen = 0
                before = self.unit_score(uid, assign[uid])
                after = self.unit_score(uid, assign[uid] + [sid])
                # slight preference for emptier units so they fill evenly
                fill = len(assign[uid]) / max(1, self.units[uid]["capacity"])
                gain = after - before + gain_pen - 0.3 * fill
                if best_gain is None or gain > best_gain:
                    best, best_gain = uid, gain
            if best is None:
                waitlist.append(sid)
            else:
                assign[best].append(sid)
                where[sid] = best

        # local search: swaps and moves
        scores = {uid: self.unit_score(uid, assign[uid]) for uid in unit_ids}
        movable = [sid for sid in where if sid not in self.locked]
        if movable and len(unit_ids) > 1:
            for _ in range(self.iterations):
                a = self.rng.choice(movable)
                ua = where[a]
                ub = self.rng.choice(unit_ids)
                if ub == ua:
                    continue
                cand_b = [x for x in assign[ub] if x not in self.locked]
                spare = len(assign[ub]) < self.units[ub]["capacity"]
                if spare and (not cand_b or self.rng.random() < 0.3):
                    new_a = [x for x in assign[ua] if x != a]
                    new_b = assign[ub] + [a]
                    b = None
                elif cand_b:
                    b = self.rng.choice(cand_b)
                    new_a = [x for x in assign[ua] if x != a] + [b]
                    new_b = [x for x in assign[ub] if x != b] + [a]
                else:
                    continue
                sa, sb = self.unit_score(ua, new_a), self.unit_score(ub, new_b)
                if sa + sb > scores[ua] + scores[ub] + 1e-9:
                    assign[ua], assign[ub] = new_a, new_b
                    scores[ua], scores[ub] = sa, sb
                    where[a] = ub
                    if b is not None:
                        where[b] = ua

        rooms = {}
        for uid in unit_ids:
            rooms.update(self.place_rooms(uid, assign[uid]))

        result = {}
        for uid in unit_ids:
            for sid in assign[uid]:
                result[sid] = {
                    "unit_id": uid,
                    "room_number": rooms.get(sid),
                    "reason": self.explain(sid, assign[uid]),
                }
        return result, waitlist

    def place_rooms(self, uid, members):
        u = self.units[uid]
        beds = int(u["beds_per_room"])
        n_rooms = int(u["num_rooms"])
        out = {}
        occupancy = Counter()
        for sid in members:
            if sid in self.locked and self.locked[sid][1]:
                r = int(self.locked[sid][1])
                if 1 <= r <= n_rooms and occupancy[r] < beds:
                    out[sid] = r
                    occupancy[r] += 1
        rest = [m for m in members if m not in out]

        def sleep_key(sid):
            p = self.profiles[sid]
            return (p["sleep"] if p["sleep"] is not None else 0, -(p["noise"] or 3))

        if beds == 1:
            rest.sort(key=sleep_key)
            free_rooms = [r for r in range(1, n_rooms + 1) if occupancy[r] == 0]
            for sid, r in zip(rest, free_rooms):
                out[sid] = r
            return out

        # shared rooms: fill partially-filled rooms first with best match, then greedy groups
        rest_set = set(rest)
        for r in range(1, n_rooms + 1):
            if not rest_set:
                break
            current = [s for s, rr in out.items() if rr == r]
            while occupancy[r] < beds and rest_set:
                if current:
                    pick = max(rest_set, key=lambda s: sum(self.ps(s, c) for c in current))
                else:
                    # seed the room with the person who has the fewest good matches left
                    pick = min(rest_set, key=lambda s: max((self.ps(s, o) for o in rest_set if o != s), default=0))
                out[pick] = r
                occupancy[r] += 1
                current.append(pick)
                rest_set.discard(pick)
        return out

    def explain(self, sid, members):
        p = self.profiles[sid]
        others = [m for m in members if m != sid]
        if not others:
            return "Only student in unit so far."
        bits = []
        hob = Counter()
        for o in others:
            for h in p["hobbies"] & self.profiles[o]["hobbies"]:
                if not h.startswith("_"):
                    hob[h] += 1
        if hob:
            bits.append("shares " + ", ".join(f"{h} ({c})" for h, c in hob.most_common(3)))
        if p["sleep"] is not None:
            same = sum(1 for o in others if self.profiles[o]["sleep"] == p["sleep"])
            label = {-1: "early sleepers", 0: "flexible sleepers", 1: "night owls"}[p["sleep"]]
            if same:
                bits.append(f"{same} other {label}")
        if p["clean"] is not None:
            close = sum(1 for o in others if self.profiles[o]["clean"] is not None and abs(self.profiles[o]["clean"] - p["clean"]) <= 1)
            if close:
                bits.append(f"similar tidiness to {close}")
        pref = [o for o in others if _mentions(self.profiles[o], p["prefer"]) or _mentions(p, self.profiles[o]["prefer"])]
        if pref:
            bits.append("placed with requested friend")
        avg = sum(self.ps(sid, o) for o in others) / len(others)
        return f"Fit {avg:.2f}: " + ("; ".join(bits) if bits else "balanced mix")


def unit_stats(allocator_or_students, members_by_unit):
    """Summary per unit for the results page. members_by_unit: uid -> [student dicts]"""
    stats = {}
    for uid, members in members_by_unit.items():
        profs = [build_profile(m) for m in members]
        pairs = list(combinations(profs, 2))
        avg = sum(pair_score(a, b) for a, b in pairs) / len(pairs) if pairs else None
        facs = Counter(p["faculty"] for p in profs if p["faculty"])
        years = Counter(p["year"] for p in profs if p["year"])
        genders = Counter(p["gender"] or "?" for p in profs)
        conflicts = sum(1 for a, b in pairs if _mentions(b, a["avoid"]) or _mentions(a, b["avoid"]))
        stats[uid] = {
            "avg_fit": avg,
            "faculties": len(facs),
            "first_years": years.get(1, 0),
            "returners": sum(c for y, c in years.items() if y != 1),
            "genders": dict(genders),
            "conflicts": conflicts,
        }
    return stats
