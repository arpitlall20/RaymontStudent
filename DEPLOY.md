# Put Raymont Rooms online (free, about 15 minutes)

When it's set up, the admin and every RA open the same web address from any phone or laptop and see the same data. You don't need Git, Python or a terminal. Everything is done in a web browser.

You'll use two free services:

| Service | What it does | Cost |
|---|---|---|
| **Neon** (neon.com) | The shared database where all students, notes and rounds are stored, hosted in Sydney | Free (1 GB storage, far more than this app needs) |
| **Render** (render.com) | Runs the web app and gives you the web address | Free (see "Good to know" below) |

---

## Step 1: Create the database on Neon

1. Go to **https://neon.com** and click **Sign up**. Signing in with Google or GitHub is the quickest.
2. Create a project:
   - **Project name:** `raymont`
   - **Region:** **AWS Asia Pacific (Sydney)**. This keeps student data in Australia.
   - Leave everything else as it is and click **Create project**.
3. On the project dashboard, click **Connect**. Copy the **connection string**. It looks like this:
   `postgresql://neondb_owner:xxxxxxxx@ep-something-123456.ap-southeast-2.aws.neon.tech/neondb?sslmode=require`
   Keep the tab open, or paste the string somewhere safe for a minute. **Treat it like a password**: anyone who has it can read the database.

## Step 2: Deploy the app on Render

1. Go to **https://render.com** and sign up. Signing in with GitHub is the easiest.
2. Open this link: **https://render.com/deploy?repo=https://github.com/arpitlall20/RaymontStudent**
   Render reads the setup file in the repository and shows a form.
3. Fill it in:
   - **Blueprint name:** `raymont-rooms`
   - **DATABASE_URL:** paste the Neon connection string from Step 1
   - **ADMIN_USERNAME:** the username you want for the admin login, e.g. `arpit`
   - **ADMIN_PASSWORD:** a strong password, at least 8 characters
   - The other settings are filled in for you.
4. Click **Deploy Blueprint** (or **Apply**). The first build takes about 3–5 minutes. When it shows **Live**, your address appears at the top, something like **https://raymont-rooms.onrender.com**.

## Step 3: First sign-in

1. Open your Render address and sign in with the ADMIN_USERNAME and ADMIN_PASSWORD you chose.
2. Go to **My account** and change your password. After that, the password stored on Render is only used to create the first admin, or for recovery (see below).
3. Set up the **Units**, upload the student CSV under **Students**, then run **Allocate**.
4. Under **Staff**, create a login for each RA and pick their unit. Send each RA the web address and their username and password. They can add the site to their phone's home screen so it works like an app.

---

## Good to know

- **The first visit after a quiet spell is slow.** On Render's free plan, the app goes to sleep after 15 minutes with no visitors. The next visit takes about a minute to load, and after that it's fast. If that gets annoying (for example during nightly rounds), upgrade the service to Render's cheapest paid plan in the Render dashboard (**Settings → Instance type**). The data stays in Neon either way.
- **Updates go out automatically.** When new code is pushed to the GitHub repository, Render redeploys it. Your data stays in Neon and isn't touched.
- **Backups.** Neon keeps the data safe, but it's still a good idea to use **Results → Export CSV** and the **Export CSV** button on the rounds page now and then, for example at the end of each semester.
- **Claude mode (optional).** To use the Claude allocation method, add an Anthropic API key in the app's **Settings** page.

## Passwords and staff changes

- **Everyone can change their own password** under **My account**. Doing so signs them out on their other devices.
- **Someone forgot their password:** they click **Forgot your password?** on the sign-in page and enter their username. The admin sees the request at the top of **Staff** (with a number on the menu). The admin presses **Create temporary password** (or **Reset password** next to anyone in the list) and passes the one-time password on in person or by private message. When the person signs in with it, they must choose their own password straight away. There's no email involved.
- **New RA:** add them under **Staff**, choosing their unit, and deactivate the old RA. Notes and rounds history stays.
- **RA moves unit:** change their unit in the Staff table and press **Save**.
- **Roles:** **RA** sees only their own unit. **SRA** (Senior RA) and **Admin** both have full access: every unit, all notes and rounds, allocation, and staff accounts. Only an **Admin** can open **Tracking**.
- **Handing over admin:** add the new person with the **Admin** or **SRA** role. They sign in, then deactivate the old admin account. The app won't let you deactivate yourself or the last active Admin/SRA, so you can't lock everyone out by accident.
- Deactivating someone, or resetting their password, signs them out immediately.

### Recovering the admin account (if no admin can sign in)

1. In Render, open the **raymont-rooms** service and go to **Environment**.
2. Set **ADMIN_USERNAME** to the admin username you want to recover (or a new one), and **ADMIN_PASSWORD** to a new temporary password.
3. Add a variable **RESET_ADMIN_PASSWORD** with any new value, e.g. `reset-1`. Save. Render restarts the app.
4. Sign in with that username and temporary password, then choose a new password when asked.
5. Delete the RESET_ADMIN_PASSWORD variable. Each value only works once, so leaving it there by mistake won't keep resetting the password. Use a different value, e.g. `reset-2`, if you ever need recovery again.

### Optional extra: email reset links

The app doesn't send emails, so resets go through the admin. If you'd prefer a "send me a reset link" email, it can be added with a free email service (e.g. Resend or Brevo). That needs a sending domain or address and one more API key in Render.

## Privacy checklist (this is student welfare data)

- **Sign-in is required for everything.** Each RA only ever sees their own unit; the server enforces this, not just the screen. Passwords are stored hashed. Repeated wrong passwords lock that username for 15 minutes. All traffic uses HTTPS.
- **Where the data lives:** the database is in Neon's Sydney region, in Australia. The app server runs in Render's Singapore region, the closest Render region to Brisbane. That means student information passes through Singapore while a page loads, but it is only stored in Sydney.
- **The GitHub repository is public.** It holds only the code and the made-up sample CSV, never real student data, which lives only in Neon. You can still make it private: GitHub repo → Settings → Change visibility. If you do, Render needs permission to read it, which it asks for when you connect GitHub.
- **Before you load real data,** check with the college (Dean of Students / Head of Residential Life) that they're happy for RA welfare notes to be kept in this system. Tell students how their survey answers will be used, and agree who keeps the admin login.
- **Interviews:** in Queensland, passing on a recorded private conversation is restricted by the *Invasion of Privacy Act 1971*. Get the student's agreement before recording (and a parent or guardian's if they're under 18), and check with the college how long interview text should be kept. SRAs can read interviews too, because they have full access.
- **Tracking:** Admins can see who signed in and what they opened or changed. Tell staff that their use of the site is recorded.
- **When an RA leaves,** deactivate their login under **Staff**. Their notes and rounds stay in the history.
- **Only share the Neon connection string and the Render dashboard with people who should have full access to all the data.**

## Running it on one computer instead

If you just want to try it locally, without anything online: install Python 3.10+, download the repo as a ZIP from GitHub (**Code → Download ZIP**), unzip it, and run `run.bat` (Windows) or `./run.sh` (Mac). With no DATABASE_URL set, it stores data in a local file instead.
