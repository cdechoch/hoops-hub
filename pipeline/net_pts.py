"""Net Pts player cards pasted into config/net_pts_raw.txt become profile data for the draft board.

Paste one or more players, one after another. Each player needs the card that starts at the name and
"Avg Pos" (the explainer page). The short card above it (school, height, class, season line) is optional.
"""
import re

import common as c

SKILL = re.compile(r"^([+-]\d+\.\d)(\d{1,3})(st|nd|rd|th)$")
SUB = re.compile(r"^.+ · \d{4}-\d{2} · .+$")
CLASSES = {"fr": "Freshman", "so": "Sophomore", "jr": "Junior", "sr": "Senior"}
GROUPS = ("Scoring", "Creation", "Rebounding", "Defense")


def position(avg):
    """Average position number (1 point guard to 5 center) to a position label."""
    cuts = ((1.25, "PG"), (1.75, "PG/SG"), (2.25, "SG"), (2.75, "SG/SF"), (3.25, "SF"), (3.75, "SF/PF"), (4.25, "PF"), (4.75, "PF/C"))
    return next((p for cut, p in cuts if avg < cut), "C")


def after(lines, label, start=0):
    for i in range(start, len(lines)):
        if lines[i] == label and i + 1 < len(lines):
            return lines[i + 1], i + 1
    return None, start


def table(lines, start, stop):
    """Rows of rank, skill, percentile, net pts after the 'Net Pts/100' header."""
    out = []
    i = next((k for k in range(start, stop) if lines[k] == "Net Pts/100"), None)
    if i is None:
        return out
    i += 1
    while i + 3 < stop and lines[i].isdigit():
        out.append([lines[i + 1], lines[i + 2], lines[i + 3]])
        i += 4
    return out


def card(lines, name, at):
    """Optional short card just above the explainer: school, height, class, then the season line."""
    for j in range(max(0, at - 10), at):
        if lines[j] == "Net Pts Explainer" and j >= 2 and lines[j - 2] == name:
            school = (lines[j - 1].split(" · ") + [""] * 3)
            stat = {}
            if j + 2 < len(lines):
                m = re.search(r"(\d+) GP\s*([\d.]+) PTS\s*([\d.]+) REB\s*([\d.]+) AST\s*([\d.]+)% FG", lines[j + 2])
                if m:
                    stat = {"gp": int(m.group(1)), "pts": float(m.group(2)), "reb": float(m.group(3)), "ast": float(m.group(4)), "fg": float(m.group(5))}
            return school[0], stat
    return "", {}


def parse(text):
    lines = [x.strip() for x in text.replace("\r", "").split("\n") if x.strip()]
    starts = [i - 1 for i in range(1, len(lines) - 1) if SUB.match(lines[i]) and lines[i + 1] == "Avg Pos"]
    out = {}
    for n, s in enumerate(starts):
        stop = starts[n + 1] if n + 1 < len(starts) else len(lines)
        for k in range(s + 1, stop):  # the next player's short card sits just before its name
            if lines[k] == "Net Pts Explainer" and k + 2 < stop:
                stop = min(stop, k - 2)
                break
        seg = lines[s:stop]
        name = seg[0]
        cls = seg[1].split(" · ")[-1]
        avg, _ = after(seg, "Avg Pos")
        ht, _ = after(seg, "Ht")
        off, _ = after(seg, "Off / 100")
        dfn, _ = after(seg, "Def / 100")
        gp, _ = after(seg, "GP")
        mpg, _ = after(seg, "MPG")
        usage, _ = after(seg, "Usage")
        selfc, _ = after(seg, "Self-Create")
        total, ti = after(seg, "Total Net Pts / 100")
        total_pct = re.match(r"(\d+\w*) percentile", seg[ti + 1]).group(1) if ti + 1 < len(seg) and re.match(r"(\d+\w*) percentile", seg[ti + 1]) else ""
        uniq = next((re.match(r"(\d+\w*) percentile statistical", x).group(1) for x in seg if re.match(r"(\d+\w*) percentile statistical", x)), "")
        groups, cur = [], None
        sk = next((i for i, x in enumerate(seg) if x == "Skill Percentiles vs. League"), None)
        bi = next((i for i, x in enumerate(seg) if x == "Best at"), len(seg))
        if sk is not None:
            i = sk + 1
            while i < bi:
                x = seg[i]
                if x in GROUPS:
                    cur = {"name": x, "items": []}
                    groups.append(cur)
                elif cur is not None and i + 1 < bi and SKILL.match(seg[i + 1]):
                    m = SKILL.match(seg[i + 1])
                    cur["items"].append([x, m.group(1), m.group(2) + m.group(3)])
                    i += 1
                i += 1
        wi = next((i for i, x in enumerate(seg) if x == "Not their game"), len(seg))
        best = [[a, b, d] for a, b, d in table(seg, bi, wi)]
        worst = [[a, b, d] for a, b, d in table(seg, wi, len(seg))]
        school, stat = card(lines, name, s)
        try:
            avgn = float(avg)
        except (TypeError, ValueError):
            avgn = None
        prof = {"class": CLASSES.get(cls.lower(), cls), "height": ht or ""}
        if avgn is not None:
            prof["pos"] = position(avgn)
        if school:
            prof["school"] = school
        if stat or mpg:
            prof["stats"] = dict(stat, **({"min": float(mpg)} if mpg else {}), **({} if stat else {"gp": int(gp) if gp and gp.isdigit() else 0}))
        prof["net"] = {"label": "Net Pts Explainer, " + seg[1].split(" · ")[1], "avg_pos": avg, "off": off, "def": dfn, "usage": (usage or "").replace(" %", ""),
                       "self_create": (selfc or "").replace(" %", ""), "total": total, "total_pct": total_pct, "unique": uniq,
                       "groups": groups, "best": best, "worst": worst}
        out[c.norm_name(name)] = prof
    return out


def load():
    p = c.CONFIG / "net_pts_raw.txt"
    return parse(p.read_text(encoding="utf-8")) if p.exists() else {}
