# Raymont Rooms & RA Portal

A web app for allocating students to the 14 units at Raymont and giving each RA a portal for their unit: the students in it, a running notes history per student, and a nightly rounds log.

## Put it online (recommended)

Follow **[DEPLOY.md](DEPLOY.md)**. It takes about 15 minutes in a web browser, with no coding: a free Neon database (Sydney) plus a free Render web app. Admins and RAs then use one web address from anywhere and share the same data.

## Run it on one computer (for trying it out)

You need Python 3.10 or newer.

- **Mac / Linux:** `./run.sh`
- **Windows:** double-click `run.bat`

Then open http://localhost:5000. The first visit asks you to create the admin account. Without a `DATABASE_URL`, data is kept in a local file, `data/raymont.db`.

### Configuration (environment variables)

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string. When set, all data is stored there (shared). |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD` | Creates the first admin on a hosted install (the setup page is disabled online). |
| `RESET_ADMIN_PASSWORD` | Admin recovery: any new value resets `ADMIN_USERNAME` to `ADMIN_PASSWORD` once. |
| `RAYMONT_SECRET` | Secret key for sign-in sessions. Set it to a long random value when hosted. |
| `APP_TIMEZONE` | Time zone used for note and round timestamps. Default `Australia/Brisbane`. |

## Admin workflow

1. **Units**: set each unit's name, number of rooms, beds per room (1 = single rooms), and gender policy (mixed, female only, male only). Capacity updates live.
2. **Students**: upload a CSV. Try `sample_students.csv` (110 fictional students) first.
3. **Allocate**: pick the method and run it.
4. **Results**: see each unit with its fit score, faculty mix and first-year/returner mix. Change anyone's unit or room from the dropdowns, tick **Lock** to keep them there on future re-runs, and **Export CSV**.
5. **Staff**: create a login for each RA and link it to their unit (or add more admins). Reset forgotten passwords here; see [DEPLOY.md](DEPLOY.md#passwords-and-staff-changes).

## CSV format

Only a name is required (either `name`, or `first_name` + `last_name`). Headers are matched loosely, so Google/Microsoft Forms exports usually work as they are (e.g. "What are your hobbies?" is recognised as hobbies). Any column the app doesn't recognise is kept and shown on the student's profile.

| Column | Example | Used for |
|---|---|---|
| student_id | S24001 | matching on re-upload, friend/avoid requests |
| name / first_name, last_name | Priya Patel | |
| email, phone | | shown to the RA |
| gender | Female / Male / Non-binary | unit gender policy |
| year | 1 / First year | mixing first-years with returners |
| course, faculty | Bachelor of Engineering, Engineering | faculty mix |
| hobbies | soccer, guitar; cooking | shared interests |
| personality (or "nature") | Quiet and studious, likes routine | traits read from keywords |
| sleep_schedule | early / flexible / late / 10:30pm / night owl | living-habit match |
| cleanliness | 1–5 | living-habit match |
| noise_tolerance | 1–5 | living-habit match |
| social_level | 1–5 or introvert/extrovert | living-habit match |
| home_location | Townsville | shown to the RA |
| preferred_with | Full name or student ID; separate several with `;` | kept together if possible |
| avoid | Full name or student ID | kept apart |
| notes | Needs ground-floor access | shown to the RA |

Uploading in **Add / update** mode updates students whose `student_id` already exists. **Replace** archives everyone and clears the allocation; RA notes are kept.

## How the allocation works

**Built-in algorithm (default, offline, instant):**

1. Each student becomes a profile: sleep schedule, tidiness, noise tolerance, social energy, hobbies, personality traits (picked out of free text, e.g. "night owl", "introvert", "tidy"), faculty, year and gender.
2. Every pair of students gets a compatibility score. Living habits are matched on **similarity**, since a night owl next to an early riser, or a very tidy person with a messy one, is the most common source of unit conflict. Shared hobbies add to the score. A mutual "preferred with" adds a big bonus and an "avoid" a big penalty.
3. Each unit's score is the average compatibility of its members, plus a **diversity bonus** for a mix of faculties and for mixing first-years with returning students (so freshers have people who know the college), minus heavy penalties for breaking the gender policy.
4. A greedy pass fills the units evenly, then a local search tries thousands of swaps and moves and keeps every one that improves the total. It uses a fixed random seed, so the same input gives the same result. Change the seed under *Advanced* for a different but equally good arrangement.
5. Inside a unit: with shared rooms, the most compatible students are paired. With single rooms, early sleepers get neighbouring rooms, and so do night owls.

Every placement comes with a short "why" (shared hobbies, matching sleep schedule and so on) that the admin can see.

The weights are at the top of `allocator.py` (`WEIGHTS`, `FACULTY_DIVERSITY_WEIGHT`, `YEAR_MIX_WEIGHT`, ...) if you want to tune what matters most.

**Claude AI mode (optional):** add an Anthropic API key in **Settings** (get one at console.anthropic.com). The app sends **anonymised** profiles to Claude: names, emails, phone numbers and student IDs are replaced with aliases like `S12`, and names are scrubbed out of free-text answers too. Claude proposes the units and a reason for each student. The app then checks Claude's answer locally (capacity, gender policy, locks); anything invalid or missing is fixed by the built-in algorithm, and rooms are assigned locally. It uses `claude-opus-5-5` by default (you can change the model in Settings) and takes a minute or two. For very large lists (hundreds of students) the built-in algorithm is the better choice.

## RA portal

Each RA signs in and only sees their own unit (enforced on the server, not just hidden in the UI).

- **My unit:** room-by-room view of their students, open follow-ups, and the last round (with a warning if no round has been logged today).
- **Student page:** full profile from the CSV, the notes history, and an "Add a note" form with category (Wellbeing, Conduct, Academic, Health, ...), severity, and a "needs follow-up" flag that can later be marked resolved. Notes can't be edited or deleted, so the record stays reliable. Notes stay with the **student**, so if a student changes unit, their new RA sees the history.
- **Student notes:** search and filter every note in the unit.
- **Nightly rounds:** log date, start/end time, areas checked, status (All clear / Minor issue / Issue – follow up / Escalated), observations and actions taken. The history is filterable by date and exportable to CSV.

Admins can open any unit's portal (unit picker at the top) and see the latest notes and rounds across the college on the dashboard.

## Duty roster (duty weeks)

Admins/SRAs open **Duty roster**:

1. **Add a semester's weeks**: semester name, first Monday, number of weeks.
2. **Spread RAs evenly** sets how many RAs each week needs, so the spots match the number of RAs × weeks each (default 1 week per RA per semester, changeable).
3. RAs open **Duty roster** in their portal and mark each week **Preferred**, **Available** or **Can't do**. They must mark at least **4 weeks per semester** as Preferred or Available (changeable under *Min. weeks each RA must pick*). Otherwise the app won't save their answers. The admin grid flags RAs who haven't submitted or are below the minimum, and an admin/SRA can give one RA an exception for a semester (e.g. "min 2").
4. **Auto-assign**, then fix anything flagged, **Save** and **Publish**. RAs then see the final roster, and preferences close.

How conflicts are handled:
- Nobody is ever put on a week they marked **Can't do**.
- Each RA gets exactly their quota of weeks per semester, never more.
- Hard-to-cover weeks (few RAs can do them) are filled first. Within a week, "Preferred" beats "Available", which beats "no answer". If several RAs prefer the same week, the one with the fewest other options gets it, so flexible RAs don't take someone's only possible week.
- Anything that still doesn't work is shown in red or orange on the admin grid: a week with an empty spot, a week too few RAs can do, an RA without a week, or someone assigned to a "Can't do" week after a manual change. You fix it by ticking boxes, or use **Auto-fill gaps only** to keep your manual choices and fill the rest.

## New student interviews

Admins/SRAs open **New students** and press **Start an interview**:

1. **Record**: tick that the student has agreed, then press **Start recording**. The conversation appears as text while people talk, and the text is saved every few seconds. An interview that was cut off shows as *Unfinished* and can be continued.
2. **Check the details**: **Fill in from the conversation** suggests the student's details, shown in yellow. It never changes boxes that are already filled in.
3. **Save** to the new students list, or save and add the student to **Students** for room allotment. If a matching student is already there, you choose whether to update them.

- **Browser:** needs Chrome, Edge or Safari with a microphone. In other browsers you can type the notes. A level bar shows the microphone is picking up sound. If no text arrives, the page says why (silent or blocked microphone, or a speech service that doesn't answer).
- **Where the audio goes:** the app never receives or stores audio. The browser turns it into text, either on the device (when the browser supports it) or through the browser maker's online service. The page says which, and never switches to the online one by itself.
- **Filling in details:** with an Anthropic API key in **Settings**, Claude reads the text and also writes short interview notes. Unlike the allocation mode, the text is sent with the student's name in it. Without a key, a basic version inside the app picks up clear phrases such as "my name is" or "I'm studying".
- **Who can see it:** interviews are visible to Admins and SRAs only. Adding a student to room allotment copies the details, which their RA can see, but not the interview notes or the conversation text.
- **Deleting:** untick **Keep this text after saving** to store only the checked details, or use **Delete interview** to remove everything about it.

## Tracking (Admins only)

**Tracking** shows who signed in, failed sign-ins, pages opened, changes made, downloads, and attempts to open pages someone has no access to. Each entry has the time, person, device and IP address. Filter by person, type or date, and export to CSV.

- **Who can see it:** Admins only. SRAs can't, because the log covers what they do too. It can't be edited in the app. An SRA can still reset an Admin's password from **Staff**, and that is logged.
- **What is never stored:** passwords, API keys, search text, and the text of notes and interviews.
- **Limits:** visitors who never try to sign in aren't recorded. Everyone on the same Wi-Fi can share one IP address. Failed sign-ins are capped at 50 an hour from one address and 500 in total, so nobody can fill the database.
- **How long:** entries are deleted after a year (`KEEP_DAYS` in `activity.py`).
- **For developers:** page views are recorded automatically. New code that changes data should call `activity.record("change", ...)` after saving.

## Privacy and security notes

- Passwords are hashed. Sessions expire after 12 hours. Forms are protected against cross-site request forgery.
- Browsers are told not to keep copies of pages, so the Back button can't reopen them after signing out.
- The database holds sensitive information about students. Never commit a database file or connection string to the repo. See the privacy checklist in [DEPLOY.md](DEPLOY.md).
- Before using real student data, check it fits the college's and university's privacy rules on who can see welfare notes.

## Raymont branding and the welcome message

- The logo and shield in `static/raymont-*.svg` are the college's own, taken from raymont.com.au. The colours (navy `#002957`, blue `#003fda`) match that site and are set at the top of `static/style.css`.
- The college's address, phone and email are in the footer of `templates/base.html`.
- Everyone sees a welcome once after signing in: the time of day (in `APP_TIMEZONE`), their name, and open follow-ups (their unit's for an RA, the whole college's for an Admin or SRA).

## Files

```
app.py              web app (routes for admin + RA portal)
activity.py         activity log behind the Tracking page
allocator.py        compatibility scoring and optimisation
interview.py        picks student details out of an interview's text
claude_alloc.py     optional Claude mode (anonymise, call API, validate)
db.py               database layer (PostgreSQL via DATABASE_URL, or local SQLite)
render.yaml         one-click Render deployment
DEPLOY.md           step-by-step hosting guide
templates/, static/ pages and styling
sample_students.csv 110 fictional students to try it with
```
