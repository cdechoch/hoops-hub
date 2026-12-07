"""RAPM: regularized adjusted plus-minus from the possessions that rapm_data collects.

Every possession is one observation. Each player has an offense and a defense coefficient, plus a home court term.
Ridge regression (L2) pulls estimates toward zero. The penalty is chosen by cross-validation across games.
Refit every 12 hours, since it needs the whole season but changes slowly.
"""
import numpy as np
from scipy import sparse
from sklearn.linear_model import Ridge
from sklearn.model_selection import GroupKFold

import common as c
import rapm_data

ALPHAS = (200, 500, 1000, 2000, 4000, 8000)
MIN_POSS = 50


def build(stints_by_game):
    ids = sorted({p for rows in stints_by_game.values() for r in rows for p in r[0] + r[1]})
    idx = {p: i for i, p in enumerate(ids)}
    n = len(ids)
    ri, ci, vals, y, w, grp = [], [], [], [], [], []
    row = 0
    for g, (gid, rows) in enumerate(stints_by_game.items()):
        for h, a, off_home, poss, pts in rows:
            off, dfn = (h, a) if off_home else (a, h)
            for p in off:
                ri.append(row); ci.append(idx[p]); vals.append(1.0)
            for p in dfn:
                ri.append(row); ci.append(n + idx[p]); vals.append(1.0)
            ri.append(row); ci.append(2 * n); vals.append(1.0 if off_home else -1.0)
            y.append(100.0 * pts / poss); w.append(float(poss)); grp.append(g)
            row += 1
    X = sparse.csr_matrix((vals, (ri, ci)), shape=(row, 2 * n + 1))
    return ids, X, np.array(y), np.array(w), np.array(grp)


def fit(stints_by_game, alphas=ALPHAS):
    ids, X, y, w, grp = build(stints_by_game)
    if X.shape[0] < 500:
        return None
    folds = min(5, len(set(grp)))
    best, best_err = alphas[len(alphas) // 2], None
    if folds >= 3:
        for a in alphas:
            err = 0.0
            for tr, te in GroupKFold(n_splits=folds).split(X, y, grp):
                m = Ridge(alpha=a, solver="sparse_cg", max_iter=200).fit(X[tr], y[tr], sample_weight=w[tr])
                err += float(np.sum(w[te] * (y[te] - m.predict(X[te])) ** 2) / np.sum(w[te]))
            if best_err is None or err < best_err:
                best, best_err = a, err
    m = Ridge(alpha=best, solver="sparse_cg", max_iter=500).fit(X, y, sample_weight=w)
    n = len(ids)
    poss = {p: 0 for p in ids}
    for rows in stints_by_game.values():
        for h, a, _, k, _ in rows:
            for p in h + a:
                poss[p] += k
    return {"ids": ids, "off": m.coef_[:n], "def": -m.coef_[n:2 * n], "hca": float(m.coef_[2 * n]), "alpha": best, "poss": poss}


def run():
    st = rapm_data.load_state()
    ok = {g: st["stints"][g] for g, v in st["games"].items() if v["status"] == "ok" and g in st["stints"]}
    res = fit(ok)
    if res is None:
        print("rapm: not enough possessions yet", len(ok), "games")
        return False
    out = []
    for i, pid in enumerate(res["ids"]):
        name, team, _ = st["players"].get(pid, ["", "", ""])
        if res["poss"][pid] < MIN_POSS or not name:
            continue
        o, d = float(res["off"][i]), float(res["def"][i])
        out.append({"id": pid, "name": name, "team": team, "off": round(o, 2), "def": round(d, 2), "total": round(o + d, 2), "poss": res["poss"][pid]})
    out.sort(key=lambda r: -r["total"])
    c.write_data("rapm", {"season": c.season_string(), "games": len(ok), "alpha": res["alpha"], "hca": round(res["hca"], 2),
                          "fitted": c.now_iso(), "players": out})
    print("rapm:", len(ok), "games,", len(out), "players, alpha", res["alpha"])
    return True
