"""Rebuild players.json and meta.json from nflverse data.

Usage:
    python scripts/build_data.py [--season 2026] [--data DIR] [--out DIR]

With --data, reads the parquet files from DIR instead of downloading them.
Players flagged "mine" are kept from the existing players.json (or my_players.txt
if present), so your list survives every rebuild.
"""
import argparse
import io
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

BASE = "https://github.com/nflverse/nflverse-data/releases/download"
POOL_N = {"RB": 36, "WR": 36, "TE": 18}
POOL_MIN_GAMES = 3
LAST_N_OPP = 8      # defense's last N games for the opponent score
LAST_N_QB = 8       # QB's last N starts for the QB score
QB_PRIOR = 100     # dropbacks of league-mean shrinkage for the QB success rate
COMPONENTS = ["Games 15+ pts", "Games ≤4 pts", "Last-5 avg pts", "Median pts", "Median snap %",
              "RZ touches / game", "Last-5 avg snap %", "Touches / game", "Targets / game",
              "Opp rank score (last 8)", "QB score (success rate)"]


def load(name, season, data_dir):
    files = {
        "stats": f"stats_player/stats_player_week_{season}.parquet",
        "snaps": f"snap_counts/snap_counts_{season}.parquet",
        "pbp": f"pbp/play_by_play_{season}.parquet",
        "depth": f"depth_charts/depth_charts_{season}.parquet",
        "games": "schedules/games.parquet",
        "players": "players/players.parquet",
    }
    path = files[name]
    if data_dir:
        return pd.read_parquet(os.path.join(data_dir, os.path.basename(path)))
    with urllib.request.urlopen(f"{BASE}/{path}") as r:
        return pd.read_parquet(io.BytesIO(r.read()))


def z_score(v, pool, flip=False):
    if v is None or pd.isna(v):
        return None
    m, s = pool.mean(), pool.std()
    if not s or pd.isna(s):
        return 5.0
    z = (v - m) / s
    if flip:
        z = -z
    return round(float(np.clip(5 + 2 * z, 1, 10)), 2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", type=int, default=2026)
    ap.add_argument("--data")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(__file__), ".."))
    a = ap.parse_args()
    S, D, OUT = a.season, a.data, a.out

    # ---- weekly fantasy lines -------------------------------------------------
    w = load("stats", S, D)
    w = w[w.season_type == "REG"].copy()
    w["hp"] = (w.fantasy_points + w.fantasy_points_ppr) / 2
    w["touch"] = w.carries + w.receptions

    # red-zone carries + catches from play-by-play
    pbp = load("pbp", S, D)
    pbp = pbp[pbp.season_type == "REG"]
    rz = pbp[(pbp.yardline_100 <= 20) & (pbp.two_point_attempt != 1)]
    rzc = rz[rz.rush_attempt == 1].groupby(["game_id", "rusher_player_id"]).size().rename("rzc")
    rzr = rz[rz.complete_pass == 1].groupby(["game_id", "receiver_player_id"]).size().rename("rzr")
    w = w.join(rzc, on=["game_id", "player_id"]).join(rzr, on=["game_id", "player_id"])
    w[["rzc", "rzr"]] = w[["rzc", "rzr"]].fillna(0)
    w["rz"] = w.rzc + w.rzr

    # snap share, joined through the PFR id
    players = load("players", S, D)
    pfr2gsis = players.dropna(subset=["pfr_id", "gsis_id"]).set_index("pfr_id").gsis_id
    sn = load("snaps", S, D)
    sn = sn[sn.game_type == "REG"].copy()
    sn["player_id"] = sn.pfr_player_id.map(pfr2gsis)
    sn = sn.dropna(subset=["player_id"]).drop_duplicates(["game_id", "player_id"])
    w = w.merge(sn[["game_id", "player_id", "offense_pct"]], on=["game_id", "player_id"], how="left")

    skill = w[w.position.isin(["RB", "WR", "TE"])]
    old_path = os.path.join(OUT, "players.json")
    txt = os.path.join(OUT, "my_players.txt")
    if os.path.exists(txt):
        listed = {l.strip() for l in open(txt, encoding="utf-8") if l.strip() and not l.startswith("#")}
    elif os.path.exists(old_path):
        listed = {p["name"] for p in json.load(open(old_path, encoding="utf-8")) if p.get("mine")}
    else:
        listed = set()
    tracked = w[w.position.isin(["RB", "WR", "TE"]) | w.player_display_name.isin(listed)]

    def agg(g):
        g = g.sort_values("week")
        l5 = g.tail(5)
        return pd.Series({
            "pos": g.position.iloc[-1], "team": g.team.iloc[-1], "gp": len(g),
            "c15": (g.hp >= 15).sum(), "c4": (g.hp <= 4).sum(), "l5": l5.hp.mean(),
            "med": g.hp.median(), "msnap": g.offense_pct.median(), "rz": g.rz.mean(),
            "l5snap": l5.offense_pct.mean(), "tch": g.touch.mean(), "tgt": g.targets.mean(),
            "ppg": g.hp.mean(), "total": g.hp.sum(), "last": g.week.max(),
            "name": g.player_display_name.iloc[-1],
        })

    A = tracked.groupby("player_id").apply(agg)
    weekly = tracked.pivot_table(index="player_id", columns="week", values="hp", aggfunc="sum")

    # ---- schedule: each team's next game -------------------------------------
    games = load("games", S, D)
    games = games[(games.season == S) & (games.game_type == "REG")]
    stat_games = set(w.game_id)
    unplayed = games[~games.game_id.isin(stat_games)].sort_values(["week", "gameday", "gametime"])
    nxt = {}
    for _, g in unplayed.iterrows():
        nxt.setdefault(g.home_team, (g.week, g.away_team))
        nxt.setdefault(g.away_team, (g.week, "@" + g.home_team))

    # ---- opponent: half-PPR allowed to each position, defense's last 8 -------
    allowed = (skill.groupby(["opponent_team", "position", "game_id", "week"]).hp.sum().reset_index()
               .sort_values("week"))
    opp_pa = (allowed.groupby(["opponent_team", "position"])
              .apply(lambda g: g.tail(LAST_N_OPP).hp.mean()).rename("pa").reset_index())
    opp_pa["rank"] = opp_pa.groupby("position").pa.rank(method="min")  # 1 = allows fewest

    # ---- QB: success rate of depth-chart QB1 over his last 8 starts -----------
    db = pbp[(pbp.qb_dropback == 1) & pbp.epa.notna()].copy()
    db["qb"] = db.passer_player_id.fillna(db.rusher_player_id)
    db["succ"] = (db.epa > 0).astype(int)
    league_sr = db.succ.mean()
    starts = db.groupby(["game_id", "posteam", "qb"]).size().reset_index(name="n")
    starts = starts.sort_values("n").drop_duplicates(["game_id", "posteam"], keep="last")
    week_of = pbp.drop_duplicates("game_id").set_index("game_id").week

    def qb_sr(qb_id):
        gs = starts[starts.qb == qb_id].copy()
        if gs.empty:
            return None, None
        gs["week"] = gs.game_id.map(week_of)
        ids = gs.sort_values("week").tail(LAST_N_QB).game_id
        d = db[(db.qb == qb_id) & db.game_id.isin(ids)]
        n, s = len(d), d.succ.sum()
        return s / n, (s + QB_PRIOR * league_sr) / (n + QB_PRIOR)

    # ---- depth chart (latest ESPN snapshot) ----------------------------------
    dc = load("depth", S, D)
    dc = dc[dc.dt == dc.dt.max()].drop_duplicates(["team", "pos_abb", "gsis_id"])
    dc = dc[dc.pos_abb.isin(["QB", "RB", "WR", "TE"])]
    depth = {r.gsis_id: f"{r.pos_abb}{int(r.pos_rank)}" for r in dc.itertuples() if r.gsis_id}
    team_of = {r.gsis_id: r.team for r in dc.itertuples() if r.gsis_id}
    qb1 = {r.team: (r.gsis_id, r.player_name) for r in dc[(dc.pos_abb == "QB") & (dc.pos_rank == 1)].itertuples()}
    qb_scores = {t: qb_sr(gid) for t, (gid, _) in qb1.items()}
    # reference spread: raw success rate of every QB with 4+ starts
    n_starts = starts.qb.value_counts()
    qb_ref = pd.Series([qb_sr(q)[0] for q in n_starts.index[n_starts >= 4]])

    # ---- who to include -------------------------------------------------------
    old_path = os.path.join(OUT, "players.json")
    old = json.load(open(old_path, encoding="utf-8")) if os.path.exists(old_path) else []
    txt = os.path.join(OUT, "my_players.txt")
    if os.path.exists(txt):
        mine_names = {l.strip() for l in open(txt, encoding="utf-8") if l.strip() and not l.startswith("#")}
    else:
        mine_names = {p["name"] for p in old if p.get("mine")}
    keep = {gid for gid, d in depth.items() if d in ("RB1", "RB2", "WR1", "WR2", "WR3")}
    keep |= set(A.index[A.name.isin(mine_names)])
    name_of = {r.gsis_id: r.player_name for r in dc.itertuples()}
    espn_of = players.dropna(subset=["gsis_id", "espn_id"]).set_index("gsis_id").espn_id.astype(str).to_dict()
    espn_of.update({r.gsis_id: str(r.espn_id) for r in dc.itertuples() if r.gsis_id and r.espn_id})
    keep |= {g for g, n in name_of.items() if n in mine_names}
    found = {A.name.get(g) or name_of.get(g) for g in keep}

    # ---- per-player matchup and QB values (also used for the pools) ----------
    def team_for(gid):
        return team_of.get(gid) or (A.team.get(gid) if gid in A.index else None)

    def pos_for(gid):
        d = depth.get(gid, "")[:2]
        if d in POOL_N:
            return d
        return A.pos.get(gid) if gid in A.index else None

    def matchup(gid):
        team, pos = team_for(gid), pos_for(gid)
        wk_next, opp = nxt.get(team, (None, None))
        o = opp_pa[(opp_pa.opponent_team == (opp or "").lstrip("@")) & (opp_pa.position == pos)]
        pa, rk = (float(o.pa.iloc[0]), float(o["rank"].iloc[0])) if len(o) else (None, None)
        raw, shr = qb_scores.get(team, (None, None))
        return dict(team=team, pos=pos, wk_next=wk_next, opp=opp, pa=pa, rk=rk, raw=raw, shr=shr)

    pools = {pos: A[(A.pos == pos) & (A.gp >= POOL_MIN_GAMES)].sort_values("ppg", ascending=False).head(n)
             for pos, n in POOL_N.items()}
    pool_m = {pos: pd.DataFrame([matchup(g) for g in pool.index]) for pos, pool in pools.items()}
    cols = ["c15", "c4", "l5", "med", "msnap", "rz", "l5snap", "tch", "tgt"]
    n_weeks = max(18, int(games.week.max()))

    out = []
    for gid in keep:
        r = A.loc[gid] if gid in A.index else None
        m = matchup(gid)
        pos = m["pos"]
        if pos not in POOL_N:
            continue
        pool, pm = pools[pos], pool_m[pos]
        s = [z_score(r[c], pool[c], flip=(c == "c4")) if r is not None else None for c in cols]
        s.append(z_score(m["rk"], pm.rk.dropna()) if m["rk"] is not None else None)
        s.append(z_score(m["shr"], qb_ref) if m["shr"] is not None else None)
        wk = [None] * n_weeks
        if gid in weekly.index:
            for k, v in weekly.loc[gid].items():
                if pd.notna(v) and 1 <= k <= n_weeks:
                    wk[int(k) - 1] = round(float(v), 1)
        name = r["name"] if r is not None else name_of.get(gid, gid)
        team = m["team"]
        out.append({
            "name": name, "pos": pos, "team": team, "depth": depth.get(gid, ""),
            "mine": int(name in mine_names), "gp": int(r.gp) if r is not None else 0,
            "last": float(r["last"]) if r is not None else None,
            "nextWk": float(m["wk_next"]) if m["wk_next"] else None, "opp": m["opp"],
            "oppRank": m["rk"], "oppPA": round(m["pa"], 2) if m["pa"] is not None else None,
            "qb": qb1.get(team, (None, None))[1],
            "qbSR": round(m["raw"], 2) if m["raw"] is not None else None,
            "total": round(float(r.total), 1) if r is not None else None,
            "s": s, "wk": wk, "id": gid, "espn": espn_of.get(gid, "").split(".")[0] or None,
        })
    # players on your list with no data this season stay listed, empty
    for p in old:
        if p.get("mine") and p["name"] in mine_names and p["name"] not in found:
            out.append({**p, "team": None, "depth": "", "gp": 0, "last": None, "nextWk": None, "opp": None,
                        "oppRank": None, "oppPA": None, "qb": None, "qbSR": None, "total": None,
                        "s": [None] * 11, "wk": [None] * n_weeks})
    out.sort(key=lambda p: ({"RB": 0, "WR": 1, "TE": 2}[p["pos"]], -(p["total"] or 0), p["name"]))

    with open(old_path, "w", encoding="utf-8") as f:
        f.write("[\n" + ",\n".join(json.dumps(p, ensure_ascii=False) for p in out) + "\n]\n")

    # ---- meta ----------------------------------------------------------------
    played = games[games.game_id.isin(stat_games)]
    full_weeks = [wk for wk, g in games.groupby("week") if g.game_id.isin(stat_games).all()]
    through = f"Weeks 1–{max(full_weeks)}" if full_weeks else "No complete weeks"
    extra = played[played.week > (max(full_weeks) if full_weeks else 0)]
    if len(extra):
        through += " + " + ", ".join(f"{g.away_team}@{g.home_team}" for g in extra.itertuples())
    now = datetime.now(timezone.utc)
    meta = {
        "asOf": now.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d"),
        "builtAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "through": through,
        "statsWeek": int(w.week.max()),
        "depthChart": "ESPN depth charts, " + str(dc.dt.max())[:10],
        "components": COMPONENTS,
    }
    with open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    print(f"{len(out)} players, {through}", file=sys.stderr)


if __name__ == "__main__":
    main()
