"""One structured record and group card per platform and match."""
from dataclasses import dataclass
from html import escape
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import sqlite3
from string import Template

from cs2_platforms.match_facts import AXES, report_sides, match_periods, is_match_best, is_pw_s_promotion, numeric
from utils.steam_report_image import artwork, avatar
from instances.cs2_radar import player_color, radar_section


PLATFORMS = {"pw": "完美平台", "5e": "5E", "official": "官匹"}
PLAYER_FIELDS = ("team", "kill", "death", "assist", "pwRating", "rating", "we",
                 "pvpScore", "_prev_pvpScore", "pvpScoreChange", "pvpStars", "_prev_pvpStars", "adr",
                 "rws", "kast", "elo", "eloChange", "mvp", "pvpMvp", "isMvp", "isSvp",
                 "fiveKill", "fourKill", "threeKill", "kill5", "kill4", "kill3", "vs3",
                 "vs4", "vs5", "firstKill", "awpKill", "entryDeath", "headShotRatio",
                 "adpr", "entryKill", "tradeFragCount", "flashSuccess", "radar")


@dataclass
class Card:
    match: dict
    fallback: str
    records: tuple = ()


def collect_matches(platform, entries, avatar_for):
    reports = {}
    for sid, data, map_name, score1, score2, nickname, result in entries:
        mid = str(data.get("matchId") or data.get("match_id") or "")
        if not mid:
            continue
        base = data.get("_report_base", {})
        match = reports.setdefault(mid, {"platform": platform, "match_id": mid, "players": {}})
        metadata = {"map": base.get("map") or map_name, "mapUrl": base.get("mapUrl") or data.get("mapUrl"),
                    "mapEn": base.get("mapEn") or data.get("mapEn") or data.get("map_name"),
                    "score1": base.get("score1", score1), "score2": base.get("score2", score2),
                    "endTime": base.get("endTime") or data.get("endTime"),
                    "duration": base.get("duration") or data.get("duration"),
                    **{k: v for k, v in base.items() if k.startswith(("halfScore", "secondHalfScore", "extraScore"))}}
        for key in ("score1", "score2", "halfScore1", "halfScore2", "secondHalfScore1", "secondHalfScore2", "extraScore1", "extraScore2"):
            value = metadata.get(key)
            if isinstance(value, str) and value.strip().isdecimal():
                metadata[key] = int(value)
        match.update({k: v for k, v in metadata.items() if v is not None and v != ""})
        if all(numeric(match.get(k)) for k in ("score1", "score2")):
            match["rounds"] = match["score1"] + match["score2"]
        if base.get("greenMatch") is True:
            match["greenMatch"] = True
        if data.get("_report_mvp"):
            match["mvp_info"] = data["_report_mvp"]
        if data.get("_report_peaks"):
            match["peaks"] = data["_report_peaks"]
        facts = {**data, **data.get("_report_detail", {})}
        player = {k: facts[k] for k in PLAYER_FIELDS if facts.get(k) is not None}
        for key in data.get("_report_missing", ()):
            player.pop(key, None)
        player.update(nickname=nickname, result=result, steamid=str(sid),
                      steam_avatar=data.get("steamAvatar") or avatar_for(sid, "steam"),
                      avatar=facts.get("avatar") or data.get("_fivee_avatar") or avatar_for(sid, platform))
        match["players"][str(sid)] = {k: v for k, v in player.items() if v != "" and v is not None}
    return reports


def archive_match(data_path, match):
    """Atomically merge later player observations. Return True on first collection."""
    path = Path(data_path).with_name("cs2_matches.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS matches (platform TEXT, match_id TEXT, facts TEXT NOT NULL, PRIMARY KEY(platform,match_id))")
            db.execute("BEGIN IMMEDIATE")
            key = (match["platform"], match["match_id"])
            row = db.execute("SELECT facts FROM matches WHERE platform=? AND match_id=?", key).fetchone()
            old = json.loads(row[0]) if row else {}
            players = old.get("players", {})
            for sid, fields in match["players"].items():
                players.setdefault(sid, {}).update({k: v for k, v in fields.items() if v != "" and v is not None})
            merged = {**old, **match, "players": players}
            db.execute("INSERT OR REPLACE INTO matches VALUES(?,?,?)",
                       (*key, json.dumps(merged, ensure_ascii=False, allow_nan=False)))
        return row is None
    finally:
        db.close()


def text(value):
    return escape(str(value if value is not None else "—"))


def number(value, digits=None):
    if not numeric(value):
        return "—"
    return f"{value:.{digits}f}" if digits is not None else f"{value:g}"


def change(value):
    return f" ({value:+g})" if numeric(value) else ""


def points(levels):
    return " ".join(f"{31 + 26.5 * r * math.sin(i * math.tau / 6):.2f},{29 - 26.5 * r * math.cos(i * math.tau / 6):.2f}"
                    for i, r in enumerate(levels))


def six_axes(players, peaks):
    if not any(numeric(p.get(k)) for p in players for k in ("adpr", "tradeFragCount", "flashSuccess", "entryKill")):
        return ""
    complete = all(numeric(peaks.get(k)) for k, _ in AXES)
    parts = ['<section class="section compare"><h2>六维表现</h2>']
    for start in range(0, len(players), 5):
        group = players[start:start + 5]
        names = "".join(f'<th>{text(p["nickname"])}</th>' for p in group)
        graphs = []
        for index, player in enumerate(group, start):
            if not complete or not all(numeric(player.get(k)) for k, _ in AXES):
                graphs.append("<td>—</td>")
                continue
            rings = "".join(f'<polygon class="ring" points="{points([v] * 6)}"/>' for v in (.33, .66, 1))
            shape = points([player[k] / peaks[k] if peaks[k] else 0 for k, _ in AXES])
            graphs.append(f'<td><svg viewBox="0 0 62 58">{rings}<polygon class="shape" style="stroke:{player_color(index)};fill:{player_color(index)}40" points="{shape}"/></svg></td>')
        parts.append(f'<table class="comparison"><thead><tr><th>指标</th>{names}</tr></thead><tbody><tr class="radar-row"><td></td>{"".join(graphs)}</tr>')
        for (k, label), direction in zip(AXES, "↑↗↘↓↙↖"):
            cells = []
            if peaks.get(k) == 0:
                label += " · 全场 0"
            for p in group:
                value = f"{p[k] * 100:.1f}%" if k == "headShotRatio" and numeric(p.get(k)) else number(p.get(k))
                best = ' class="top"' if is_match_best(p.get(k), peaks.get(k)) else ""
                cells.append(f"<td{best}>{value}</td>")
            parts.append(f'<tr data-metric="{k}"><th>{direction} {label}</th>{"".join(cells)}</tr>')
        parts.append("</tbody></table>")
    return "".join(parts) + "</section>"


def highlights(p):
    labels = []
    if p.get("mvp") or p.get("pvpMvp") or p.get("isMvp"):
        labels.append("MVP")
    if p.get("isSvp"):
        labels.append("SVP")
    for first, other, label in (("fiveKill","kill5","五杀"), ("fourKill","kill4","四杀"),
                                ("threeKill","kill3","三杀"), ("vs5","vs5","1v5"),
                                ("vs4","vs4","1v4"), ("vs3","vs3","1v3")):
        v = p.get(first) or p.get(other)
        if numeric(v) and v > 0:
            labels.append(f"{label} ×{number(v)}")
    return labels


def comment(players):
    for team in (1, 2):
        friends = [p for p in players if str(p.get("team")) == str(team)]
        for key in ("entryKill", "tradeFragCount"):
            if not friends or any(not numeric(p.get(key)) for p in friends):
                break
        else:
            opener = max(friends, key=lambda p: p["entryKill"])
            trader = max(friends, key=lambda p: p["tradeFragCount"])
            if opener is not trader and opener["entryKill"] > 0 and trader["tradeFragCount"] > 0:
                return f'{text(opener["nickname"])}拿了 {number(opener["entryKill"])} 个首杀，{text(trader["nickname"])}拿了 {number(trader["tradeFragCount"])} 个补枪击杀。'
    for p in players:
        for tag in highlights(p):
            tag = tag.split(" ×")[0]
            if tag in ("四杀", "五杀", "MVP"):
                verb = "拿到" if tag == "MVP" else "打出"
                return f'{text(p["nickname"])}这场{verb}{tag}。'
    return ""


def attach_records(output, entries, changes, notifications, avatar_for):
    """Place each change only when its holder and exact metric identify one match."""
    fields = {"kills": "kill", "deaths": "death", "rating": "rating",
              "pw_rating": "pwRating", "we": "we", "score": "pvpScore"}
    cards = {item.match["match_id"]: item for item in output if isinstance(item, Card)}
    independent = Card({}, "🏆 记录刷新！")
    for (key, label, old, new), message in zip(changes, notifications, strict=True):
        field = fields[key.split("_", 1)[1]]
        matching = set()
        for sid, data, *_ in entries:
            if str(sid) == str(new["steamid"]) and data.get(field) == new["value"]:
                matching.add(str(data.get("matchId")))
        card = cards.get(next(iter(matching))) if len(matching) == 1 else None
        target = card or independent
        if card and not target.records:
            target.fallback += "\n🏆 记录刷新！"
        def portrait(entry):
            return {**entry, "steam_avatar": avatar_for(entry.get("steamid"))} if entry else None
        target.records += ((label, portrait(old), portrait(new)),)
        target.fallback += "\n" + message
    if independent.records:
        output.append(independent)


def handovers(records):
    if not records:
        return ""
    parts = ['<section class="section"><h2>纪录交接</h2>']
    for label, old, new in records:
        def holder(entry):
            name = entry.get("pw_nickname") or "未知好友"
            return f'<span class="holder">{avatar(name, entry.get("avatar"), entry.get("steam_avatar"))}{text(name)} <b>{text(entry["value"])}</b></span>'
        if not old:
            line = "首次立榜　" + holder(new)
        elif old["steamid"] == new["steamid"]:
            line = holder({**new, "value": old["value"]}) + " → " + text(new["value"])
        else:
            line = holder(old) + " → " + holder(new)
        parts.append(f'<div class="exchange">{text(label)}　{line}</div>')
    return "".join(parts) + "</section>"


def half_scores(match, sides):
    cells = []
    for label, (a, b) in match_periods(match, sides):
        cells.append(
            f'<div class="period" aria-label="{label} {a}:{b}"><small>{label}</small>'
            f'<span class="period-score"><b>{a}</b><i>:</i><b>{b}</b></span></div>'
        )
    return f'<div class="halves">{"".join(cells)}</div>' if cells else ""


def hero(match, players, sides):
    same = len({str(p.get("team")) for p in players}) == 1 and str(players[0].get("team")) in ("1", "2")
    names = ("好友队", "对手") if same else ("一队", "二队")
    score = " <strong>:</strong> ".join(f'<div class="team"><strong>{text(match.get(f"score{i}"))}</strong><small>{name}</small></div>'
                                       for i, name in zip(sides, names))
    duration = match.get("duration")
    meta = ["CS2"]
    if duration:
        meta.append(f"{text(duration)} 分钟")
    if match.get("greenMatch"):
        meta.append("绿色对局")
    result = players[0]["result"] if same else ""
    tone = {"胜利": "win", "失败": "loss", "平局": "draw"}.get(result, "")
    outcome = f'<span class="result">{text(result)}</span>' if result else ""
    map_code = str(match.get("mapEn") or match.get("map") or "").lower()
    maps = {"炙热沙城ⅱ": "dust2", "荒漠迷城": "mirage", "炼狱小镇": "inferno", "核子危机": "nuke",
            "远古遗迹": "ancient", "死亡游乐园": "overpass", "阿努比斯": "anubis", "殒命大厦": "vertigo",
            "列车停放站": "train"}
    slug = maps.get(map_code, map_code.removeprefix("de_"))
    backup = f"https://www.csgo.com.cn/images/maps/bg/map_{slug}_bg.jpg" if slug in maps.values() else ""
    name = ("DUST II" if slug == "dust2" else slug.upper()) if slug in maps.values() else match.get("map")
    return (f'<section class="hero {tone}">{artwork(match.get("mapUrl"), "cover", backup)}'
            f'<div class="match-meta">{" · ".join(meta)}</div><h1>{text(name)}</h1>'
            f'<div class="score">{score}{outcome}{half_scores(match, sides)}</div></section>')


def scoreboard(platform, players, peaks):
    rating = "pwRating" if platform == "pw" else "rating"
    last = {"pw": ("we", "WE", 1), "official": ("rws", "RWS", 1), "5e": ("rws", "RWS", 2)}[platform]
    fields = [(rating, "完美 Rating" if platform == "pw" else "Rating", 2),
              ("kill", "击杀", None), ("death", "死亡", None), ("assist", "助攻", None), last]
    teams = {str(p.get("team")) for p in players}
    cards = []
    for index, p in enumerate(players):
        name = p["nickname"]
        tags = highlights(p)
        if len(teams) > 1 and str(p.get("team")) in ("1", "2"):
            tags.insert(0, f'{p["team"]} 队 · {p["result"]}')
        extras = []
        if platform == "pw":
            score = p.get("pvpScore")
            extras.append("天梯 " + number(score) + change(p.get("pvpScoreChange")))
            if is_pw_s_promotion(p.get("_prev_pvpScore"), score):
                extras.append('<small class="rank-promotion">晋级 S 段</small>')
            if numeric(p.get("pvpStars")) and p["pvpStars"] > 0:
                stars = p["pvpStars"]
                delta = change(stars - p["_prev_pvpStars"]) if numeric(p.get("_prev_pvpStars")) else ""
                extras.append(f'{number(stars)} 星{delta}')
        elif platform == "5e":
            extras.extend(["ADR " + number(p.get("adr"), 1),
                           "ELO " + number(p.get("elo")) + change(p.get("eloChange"))])
        else:
            kast = p.get("kast")
            extras.append("KAST " + (number(kast, 1) + "%" if numeric(kast) else "—"))
            if numeric(p.get("entryKill")):
                extras.append(number(p["entryKill"]) + " 首杀")
        metrics = []
        for k, label, digits in fields:
            value = p.get(k)
            best = ' class="best"' if k != "death" and is_match_best(value, peaks.get(k)) else ""
            metrics.append(f'<div class="metric"><small>{label}</small><b{best}>{number(value, digits)}</b></div>')
        portrait = avatar(name, p.get("avatar"), p.get("steam_avatar"))
        cards.append(f'<article class="friend" style="--player:{player_color(index)}">'
                     f'<div class="identity">{portrait}<div><b>{text(name)}</b><small>{text(" · ".join(tags))}</small></div></div>'
                     + "".join(metrics) + f'<div class="extra">{"　".join(extras)}</div></article>')
    return (f'<section class="section"><h2 class="friend-title">本场好友<span>{len(players)} 位好友</span></h2>'
            + "".join(cards) + '</section>')


def card_html(card):
    platform = card.match.get("platform", "pw")
    body = ""
    if card.match:
        key = "pwRating" if platform == "pw" else "rating"
        players = sorted(card.match["players"].values(), key=lambda p: -(p[key] if numeric(p.get(key)) else -1))
        sides = report_sides(players)
        peaks = card.match.get("peaks", {})
        body = hero(card.match, players, sides) + scoreboard(platform, players, peaks)
        mvp = card.match.get("mvp_info", {})
        title = mvp.get("statsDesc")
        if mvp.get("mvp_nickname") and title:
            fact = re.sub(r"<[^>]+>", "", str(mvp.get("dataDesc") or ""))
            body += f'<section class="section"><p class="comment">MVP · {text(mvp["mvp_nickname"])}　{text(title)} {text(fact)}</p></section>'
        note = comment(players)
        if note:
            body += f'<div class="review"><p>{note}</p></div>'
        if platform == "pw":
            body += radar_section(players, peaks=peaks) or six_axes(players, peaks)
    body += handovers(card.records)
    ended = card.match.get("endTime")
    if ended:
        if isinstance(ended, (int, float)) or str(ended).isdecimal():
            try:
                ended = datetime.fromtimestamp(int(ended), timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
            except (OverflowError, OSError, ValueError):
                ended = None
        if ended:
            body += f'<footer>{text(ended)}</footer>'
    template = Path(__file__).with_name("templates") / "cs2_match_card.html"
    return Template(template.read_text(encoding="utf8")).substitute(
        title="赛后战报" if card.match else "完美好友排行榜", platform=PLATFORMS[platform], content=body)
