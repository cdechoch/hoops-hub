"""Pick which jobs to run for this tick. A GitHub Actions cron fires this every 5 minutes.

live    every tick: scores, standings, news, trends, injuries
hourly  once 55 minutes have passed since the last hourly run: HoopsMatic contracts and cap sheets, league stats (leaders, rookies, teams)
daily   first tick after 09:00 UTC each day: Spotrac and HoopsHype fallbacks if HoopsMatic is unreachable
draft   with every hourly run, and right away when a mock or the board code changes: draft board
FORCE=all runs everything. JOBS=live,daily picks jobs by hand.
"""
import datetime as dt
import hashlib
import os
import pathlib
import sys
import traceback

import common as c
import scores, news, trends, injuries, league, salaries, cap, draft, hoopsmatic, standings, logos, team_picks, rapm_data, rapm


# A section with no data file yet runs its job right away, so a fresh deploy fills every tab on its first run.
NEEDS = {"scores": "live", "news": "live", "trends": "live", "injuries": "live", "standings": "live",
         "leaders": "hourly", "rookies": "hourly", "teams": "hourly", "contracts": "hourly", "cap": "hourly", "draft": "hourly", "logos": "hourly", "team_picks": "hourly"}


def last_monday_9(n):
    """Most recent Monday 09:00 UTC at or before n."""
    d = (n - dt.timedelta(days=n.weekday())).replace(hour=9, minute=0, second=0, microsecond=0)
    return d if d <= n else d - dt.timedelta(days=7)


def draft_inputs():
    """Fingerprint of everything that shapes the draft board, so editing a mock or the board code rebuilds it at once."""
    h = hashlib.md5()
    for p in (c.CONFIG / "cyro_mocks.json", c.CONFIG / "draft_seed.json", c.CONFIG / "net_pts_raw.txt", pathlib.Path(draft.__file__)):
        h.update(p.read_bytes() if p.exists() else b"")
    return h.hexdigest()


def due(n=None, last=None):
    """Pick jobs from when each one last finished, so a late or skipped GitHub tick never loses an hourly, daily or weekly job."""
    forced = os.environ.get("FORCE", "").lower() == "all"
    manual = [j for j in os.environ.get("JOBS", "").split(",") if j]
    n = n or c.now()
    last = c.read_state("last_runs", {}) if last is None else last

    def ago(job):
        t = c.parse_iso(last.get(job, ""))
        return t if t else dt.datetime.min.replace(tzinfo=dt.timezone.utc)

    jobs = {"live"}
    missing = {job for name, job in NEEDS.items() if not (c.DATA / f"{name}.json").exists()}
    if missing:
        print("no data yet for:", sorted(name for name, job in NEEDS.items() if job in missing and not (c.DATA / f"{name}.json").exists()))
    if forced or "hourly" in manual or "hourly" in missing or n - ago("hourly") >= dt.timedelta(minutes=55):
        jobs.add("hourly")
    if forced or "daily" in manual or (n.hour >= 9 and ago("daily") < n.replace(hour=9, minute=0, second=0, microsecond=0)):
        jobs.add("daily")
    if "hourly" in jobs or "weekly" in manual or last.get("draft_inputs") != draft_inputs():
        jobs.add("draft")
    # RAPM needs the whole season, so it is refit every 12 hours. Game collection runs hourly with the other hourly jobs.
    if forced or "rapm" in manual or n - ago("rapm_fit") >= dt.timedelta(hours=12) or ("hourly" in jobs and not (c.DATA / "rapm.json").exists()):
        jobs.add("rapm")
    jobs.update(manual)
    return jobs


def step(fn):
    try:
        fn()
        return True
    except Exception:
        traceback.print_exc()
        return False


def main():
    jobs = due()
    print("jobs:", sorted(jobs))
    done = {}
    if "live" in jobs:
        for fn in (scores.run, standings.run, news.run, trends.run, injuries.run):
            step(fn)
    hm_ok = False
    if "hourly" in jobs or "daily" in jobs:
        try:
            hm_ok = hoopsmatic.run()
        except Exception:
            traceback.print_exc()
    if "daily" in jobs:
        if not hm_ok:
            step(salaries.run)  # fallbacks when HoopsMatic is unreachable
            step(cap.run)
        done["daily"] = True
    if "hourly" in jobs:
        for fn in (league.run, logos.run, team_picks.run, rapm_data.run):
            step(fn)
        done["hourly"] = True
    if "rapm" in jobs:
        if step(rapm.run):
            done["rapm_fit"] = True
    if "draft" in jobs or "weekly" in jobs:
        if step(draft.run):
            done["draft_inputs"] = draft_inputs()
    last = c.read_state("last_runs", {})
    for k, v in done.items():
        last[k] = c.now_iso() if v is True else v
    c.write_state("last_runs", last)
    return 0


if __name__ == "__main__":
    sys.exit(main())
