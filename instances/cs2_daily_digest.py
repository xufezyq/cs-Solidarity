"""Read-only summaries of the matches collected by this Steam instance."""
from collections import defaultdict
from contextlib import closing
from copy import deepcopy
from cs2_platforms.daily_totals import BEIJING, METRICS, finish_time, add_match
import json
import logging
from pathlib import Path
import sqlite3

from cs2_platforms.match_facts import numeric
from instances.cs2_match_report import PLATFORMS


PLAYER_FIELDS = {"nickname", "team", "result", "pvpScore", "_prev_pvpScore", "elo",
                 "pvpStars", "_prev_pvpStars"}.union(*METRICS.values())


def daily_totals(platform, live, archived, day):
    # Copy the live counters so rendering or replaying twice cannot change them.
    totals = {sid: deepcopy(stats) for sid, stats in (live or {}).items()
              if stats.get("_day", day.isoformat()) == day.isoformat()}
    for (source, sid), games in archived.items():
        if source != platform:
            continue
        stats = totals.setdefault(sid, {})
        known = set(map(str, stats.get("matches", ())))
        archived_ids = {match["match_id"] for match, _ in games}
        if known - archived_ids:
            # A live-only observation has no archived fields to rebuild it from.
            for match, player in games:
                if match["match_id"] not in known:
                    add_match(stats, platform, match["match_id"], player)
            continue
        if not known and len(games) < stats.get("match_count", 0):
            continue  # Legacy counters with no IDs cannot safely be added together.
        rebuilt = {}
        extra = {}
        for match, player in games:
            mid = match["match_id"]
            add_match(rebuilt, platform, mid, player)
            if known and mid not in known:
                add_match(extra, platform, mid, player)
        if known or len(games) == stats.get("match_count"):
            for key in tuple(rebuilt.get("_missing", ())):
                if (numeric(stats.get(key)) and key not in stats.get("_missing", ())
                        and key not in extra.get("_missing", ())):
                    rebuilt[key] = stats[key] + extra.get(key, 0)
                    rebuilt["_missing"].remove(key)
        totals[sid] = rebuilt
    return totals


def metric(stats, value, spec, *required):
    if any(key in stats.get("_missing", ()) for key in required):
        return "—"
    return format(value, spec)


def read_matches(data_path, day):
    path = Path(data_path).with_name("cs2_matches.sqlite3")
    if not path.is_file():
        return []
    rows = []
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for platform, mid, facts in db.execute("SELECT platform, match_id, facts FROM matches"):
                try:
                    match = json.loads(facts)
                except (ValueError, TypeError):
                    continue
                if not isinstance(match, dict) or not isinstance(match.get("players"), dict):
                    continue
                ended = finish_time(match.get("endTime"))
                if ended and ended.date() == day and platform in PLATFORMS:
                    players = {sid: {k: p[k] for k in PLAYER_FIELDS if k in p}
                               for sid, p in match["players"].items() if isinstance(p, dict)}
                    if players:
                        rows.append(dict(platform=platform, match_id=mid, ended=ended,
                                         map=match.get("map"), players=players))
    except sqlite3.Error as exc:
        logging.getLogger(__name__).warning("日报无法读取比赛归档 (%s)", type(exc).__name__)
        return []
    return sorted(rows, key=lambda m: (m["ended"], m["platform"], m["match_id"]))


def player_matches(data_path, day):
    games = defaultdict(list)
    for match in read_matches(data_path, day):
        for sid, player in match["players"].items():
            games[match["platform"], sid].append((match, player))
    return games


def score_line(platform, players):
    if platform not in ("pw", "5e") or not players:
        return ""
    score, change = ("pvpScore", "pvpScoreChange") if platform == "pw" else ("elo", "eloChange")
    ends = [p.get(score) for p in players]
    if not all(numeric(v) and v > 0 for v in ends):
        return ""
    first = players[0]
    start = first.get("_prev_pvpScore") if platform == "pw" else None
    if numeric(first.get(change)):
        start = ends[0] - first[change]
    if not numeric(start) or start <= 0:
        return ""
    points = [start, *ends]
    diff = ends[-1] - start
    summary = f'{start:g} → {ends[-1]:g}（{diff:+g}）'
    graph = ""
    if len(players) > 1:
        low, high = min(points), max(points)
        coords = [(4 + 184 * i / (len(points)-1), 15 if low == high else 26 - 21*(v-low)/(high-low))
                  for i, v in enumerate(points)]
        vertices = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
        dots = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.5"/>' for x, y in coords)
        graph = (f'<svg class="dg-chart" viewBox="0 0 192 32" role="img" aria-label="{summary}">'
                 f'<polyline points="{vertices}"/>{dots}</svg>')
    return f'<div class="dg-track"><small>今日{"天梯分" if platform == "pw" else " ELO"}</small> {summary}{graph}</div>'


def personal_card(platform, games, stats):
    # A late or missing match must not look like a complete daily trajectory.
    count = stats.get("match_count", 0)
    listed = stats.get("matches")
    complete = bool(games) and len(games) == count and (
        not listed or {m["match_id"] for m, _ in games} == set(map(str, listed)))
    players = [p for _, p in games] if complete else []
    assists = [p.get("assist") for p in players]
    kills = stats.get("total_kills")
    deaths = stats.get("total_deaths")
    total_assists = stats.get("total_assists")
    if players:
        def total(field):
            values = [p.get(field) for p in players]
            return sum(values) if all(numeric(v) for v in values) else None
        kills, deaths, total_assists = (total(k) for k in ("kill", "death", "assist"))
    if (len(assists) > 1 and all(numeric(v) for v in assists) and sum(assists) > 0
            and assists[-1] >= 4 and assists[-1] / sum(assists) >= .5):
        line = f"全天 {sum(assists):g} 次助攻，收官局贡献 {assists[-1]:g} 次"
    elif (numeric(kills) and numeric(deaths) and kills > deaths
          and not {"total_kills", "total_deaths"}.intersection(stats.get("_missing", ()))):
        line = f'全天 {kills:g} 杀，击杀比死亡多 {kills-deaths:g} 次'
    elif numeric(total_assists) and "total_assists" not in stats.get("_missing", ()):
        line = f'当日 {count} 场合计贡献 {total_assists:g} 次助攻'
    else:
        line = f'当日 {count} 场取得 {stats.get("wins", 0)} 胜'
    return f'<div class="dg-note">{line}</div>' + score_line(platform, players)
