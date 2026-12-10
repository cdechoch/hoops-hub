"""ESPN play-by-play to lineup possessions, for the RAPM impact ratings.

Safeguards so games are not lost and the run never times out:
  - every final regular season game found on the scoreboard is tracked by id (todo, ok, skipped)
  - the last 3 days are rescanned each run, and the whole season is rescanned once a day
  - a game that fails is retried on later runs, up to 5 tries, then marked skipped with a reason
  - a game is only kept when its lineups stay at 5 players and its points add up to the final score
  - requests are paced with a pause, and each run stops at a time and game budget, then continues next hour
"""
import datetime as dt
import gzip
import json
import re
import time

import common as c

BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
STATE_FILE = c.STATE / "rapm_state.json.gz"
PAUSE = 0.6          # seconds between ESPN requests
MAX_GAMES = 140      # summaries per run
MAX_DAYS = 60        # scoreboard days per run
BUDGET = 220         # seconds per run
MAX_TRIES = 5


class Skip(Exception):
    """A game that cannot be turned into clean possessions."""


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(gzip.decompress(STATE_FILE.read_bytes()))
        except (OSError, ValueError):
            pass
    return {"games": {}, "stints": {}, "players": {}, "scanned": None, "rescan_at": None}


def save_state(st):
    STATE_FILE.write_bytes(gzip.compress(json.dumps(st, separators=(",", ":")).encode()))


# ---------- one game ----------

def _int(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return 0


def parse_game(summary):
    """Returns (stints, players, tag). stints: list of [home5, away5, off_home, possessions, points]."""
    try:
        comp = summary["header"]["competitions"][0]
    except (KeyError, IndexError, TypeError):
        raise Skip("no header")
    team_side, final, names = {}, {}, {}
    for cp in comp.get("competitors", []):
        tid = str(cp["team"]["id"])
        side = "home" if cp.get("homeAway") == "home" else "away"
        team_side[tid] = side
        final[side] = _int(cp.get("score"))
        names[side] = cp["team"].get("displayName") or cp["team"].get("name") or tid
    if set(team_side.values()) != {"home", "away"}:
        raise Skip("teams missing")
    by_name, on, players = {}, {"home": [], "away": []}, {}
    for blk in (summary.get("boxscore") or {}).get("players", []):
        side = team_side.get(str(blk["team"]["id"]))
        for grp in blk.get("statistics", []):
            for a in grp.get("athletes", []):
                ath = a.get("athlete") or {}
                pid = str(ath.get("id", ""))
                if not pid:
                    continue
                by_name[norm(ath.get("displayName"))] = (pid, side)
                players[pid] = [ath.get("displayName", ""), names.get(side, "")]
                if a.get("starter") and side and pid not in on[side]:
                    on[side].append(pid)
    if len(on["home"]) != 5 or len(on["away"]) != 5:
        raise Skip("starters not found")
    plays = summary.get("plays") or []
    if len(plays) < 200:
        raise Skip("play by play too short")

    sets = {k: set(v) for k, v in on.items()}
    agg = {}
    tech = {"home": 0, "away": 0}
    pts_by = {"home": 0, "away": 0}
    poss_by = {"home": 0, "away": 0}
    cur = {"off": None, "pts": 0, "snap": None, "acted": False, "done_made": False}

    pend = {"home": (set(), set()), "away": (set(), set())}

    def flush():
        """Apply a run of substitutions together, so two swaps recorded in the wrong order still add up."""
        for sd, (ins, outs) in pend.items():
            net_in, net_out = ins - outs, outs - ins
            if net_in or net_out:
                if not net_out <= sets[sd]:
                    raise Skip("substitution out of sync")
                sets[sd] = (sets[sd] - net_out) | net_in
                if len(sets[sd]) != 5:
                    raise Skip("lineup lost track")
            ins.clear()
            outs.clear()

    def snap():
        return (tuple(sorted(sets["home"])), tuple(sorted(sets["away"])))

    def end():
        if cur["off"] is not None and cur["acted"] and cur["snap"]:
            h, a = cur["snap"]
            key = (h, a, cur["off"] == "home")
            row = agg.setdefault(key, [0, 0])
            row[0] += 1
            row[1] += cur["pts"]
            pts_by[cur["off"]] += cur["pts"]
            poss_by[cur["off"]] += 1
        cur.update(off=None, pts=0, snap=None, acted=False, done_made=False)

    def begin(side):
        if cur["off"] != side:
            end()
            cur["off"] = side
        if cur["snap"] is None:
            cur["snap"] = snap()
        cur["acted"] = True

    for p in plays:
        text = (p.get("text") or "")
        low = text.lower()
        ttype = ((p.get("type") or {}).get("text") or "").lower()
        side = team_side.get(str((p.get("team") or {}).get("id", "")))

        m = re.match(r"^(.*?) enters the game for (.*?)$", text.strip(), re.I)
        if m:
            a_in, a_out = by_name.get(norm(m.group(1))), by_name.get(norm(m.group(2)))
            if not a_in or not a_out or a_in[1] != a_out[1]:
                raise Skip("unknown substitution name")
            pend[a_out[1]][0].add(a_in[0])
            pend[a_out[1]][1].add(a_out[0])
            continue
        flush()

        # a made shot ends the possession unless a free throw for the same team follows (and one)
        is_ft = "free throw" in low or "free throw" in ttype
        if cur["done_made"] and not (is_ft and side == cur["off"] and "technical" not in low):
            end()

        if "end of" in ttype or "end period" in ttype or "end game" in ttype or re.match(r"^end of (the )?(1st|2nd|3rd|4th|\d+(st|nd|rd|th)?)", low):
            end()
            continue
        if is_ft:
            if "technical" in low:
                if p.get("scoringPlay") and side:
                    tech[side] += _int(p.get("scoreValue")) or 1
                continue
            if not side:
                continue
            begin(side)
            made = bool(p.get("scoringPlay")) or " makes " in f" {low} "
            if made:
                cur["pts"] += _int(p.get("scoreValue")) or 1
            mm = re.search(r"(\d+)\s*of\s*(\d+)", low)
            last = bool(mm) and mm.group(1) == mm.group(2)
            if last and made:
                end()
            cur["done_made"] = False
            continue
        if p.get("shootingPlay") and side:
            begin(side)
            if p.get("scoringPlay"):
                val = _int(p.get("scoreValue")) or (3 if "three point" in low else 2)
                cur["pts"] += val
                cur["done_made"] = True
            continue
        if "rebound" in low or "rebound" in ttype:
            if side is None:
                continue
            if "offensive" in low or "offensive" in ttype:
                if cur["off"] == side:
                    continue
                cur["off"] = side
                continue
            if cur["off"] != side:
                end()
                cur["off"] = side
            continue
        if "turnover" in low or "turnover" in ttype:
            if side:
                begin(side)
                end()
            continue
    flush()
    end()

    for s in ("home", "away"):
        if pts_by[s] + tech[s] != final[s]:
            raise Skip(f"points {s} {pts_by[s] + tech[s]} vs final {final[s]}")
        if not 60 <= poss_by[s] <= 150:
            raise Skip(f"possessions {s} {poss_by[s]}")
    stints = [[list(h), list(a), 1 if off_home else 0, v[0], v[1]] for (h, a, off_home), v in agg.items()]
    return stints, players, names


# ---------- the season ----------

def season_start(today):
    year = today.year if today.month >= 10 else today.year - 1
    return dt.date(year, 10, 15)


def et_today():
    return (c.now() - dt.timedelta(hours=5)).date()


def scan_day(day, games):
    data = c.get_json(f"{BASE}/scoreboard", params={"dates": day.strftime("%Y%m%d"), "limit": 300}, retries=1, timeout=20)
    if data is None:
        return False
    for ev in data.get("events", []):
        gid = str(ev.get("id"))
        stype = (ev.get("season") or {}).get("type")
        done = ((ev.get("status") or {}).get("type") or {}).get("completed")
        if not done or (stype is not None and stype != 2) or gid in games:
            continue
        games[gid] = {"status": "todo", "tries": 0, "date": day.isoformat()}
    return True


def run():
    t0 = time.time()
    st = load_state()
    today = et_today()
    start = season_start(today)
    games = st["games"]
    # the whole season is rescanned once a day so no game is ever missed
    stamp = c.parse_iso(st.get("rescan_at")) if st.get("rescan_at") else None
    if stamp is None or (c.now() - stamp).total_seconds() > 24 * 3600:
        st["scanned"], st["rescan_at"] = start.isoformat(), c.now_iso()
    d = dt.date.fromisoformat(st["scanned"]) if st.get("scanned") else start
    d = max(start, min(d, today - dt.timedelta(days=3)))
    days = 0
    while d <= today and days < MAX_DAYS and time.time() - t0 < BUDGET / 3:
        if not scan_day(d, games):
            break
        d += dt.timedelta(days=1)
        days += 1
        time.sleep(PAUSE)
    st["scanned"] = d.isoformat()

    todo = sorted((g for g, v in games.items() if v["status"] == "todo" or (v["status"] == "error" and v["tries"] < MAX_TRIES)),
                  key=lambda g: (games[g]["status"] != "todo", games[g]["date"]))
    done = 0
    for gid in todo:
        if done >= MAX_GAMES or time.time() - t0 > BUDGET:
            break
        g = games[gid]
        data = c.get_json(f"{BASE}/summary", params={"event": gid}, retries=1, timeout=25)
        done += 1
        g["tries"] += 1
        try:
            if data is None:
                raise Skip("summary unavailable")
            stints, players, _ = parse_game(data)
            st["stints"][gid] = stints
            for pid, (name, team) in players.items():
                st["players"][pid] = [name, team, g["date"]]
            g["status"] = "ok"
            g.pop("why", None)
        except Skip as exc:
            limit = MAX_TRIES if "unavailable" in str(exc) else 2
            g["status"] = "skipped" if g["tries"] >= limit else "error"
            g["why"] = str(exc)
        except Exception as exc:  # never let one odd game stop the run
            g["status"] = "skipped" if g["tries"] >= MAX_TRIES else "error"
            g["why"] = f"unexpected {type(exc).__name__}"
        time.sleep(PAUSE)
    save_state(st)
    counts = {}
    for v in games.values():
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    why = {}
    for v in games.values():
        if v["status"] in ("error", "skipped"):
            why[v.get("why", "")] = why.get(v.get("why", ""), 0) + 1
    bad = [(gid, v.get("why", "")) for gid, v in games.items() if v["status"] in ("error", "skipped")][:3]
    if bad:
        print("rapm problem examples (game id, reason):", bad)
    print("rapm games:", counts, "scanned through", st["scanned"], "| problems:", why or "none", f"| {time.time() - t0:.0f}s")
    return st
