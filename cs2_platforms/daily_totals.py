"""Aggregate one player's matches using the same fields for live reports and archive replay."""
from datetime import datetime, timedelta, timezone

from cs2_platforms.match_facts import numeric


BEIJING = timezone(timedelta(hours=8))
NICKNAME = {"pw": "pw_nickname", "5e": "fivee_nickname", "official": "official_nickname"}
COMMON = {"kill": "kills", "death": "deaths", "assist": "assists", "rating": "rating"}
METRICS = {
    "pw": {**COMMON, "pwRating": "pw_rating", "we": "we", "pvpScoreChange": "score_change"},
    "5e": {**COMMON, "rws": "rws", "adr": "adr", "eloChange": "elo_change"},
    "official": {**COMMON, "rws": "rws", "kast": "kast"},
}


def finish_time(value):
    try:
        if numeric(value) or (isinstance(value, str) and value.isdecimal()):
            stamp = int(value)
            return datetime.fromtimestamp(stamp / 1000 if stamp > 10**11 else stamp, BEIJING)
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(BEIJING) if parsed.tzinfo else parsed.replace(tzinfo=BEIJING)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def add_match(stats, platform, mid, player):
    matches = stats.setdefault("matches", [])
    if mid in matches:
        return
    matches.append(mid)
    stats["match_count"] = stats.get("match_count", 0) + 1
    stats[NICKNAME[platform]] = player.get("nickname") or stats.get(NICKNAME[platform], "未知好友")
    for key, result in (("wins", "胜利"), ("losses", "失败"), ("draws", "平局")):
        stats[key] = stats.get(key, 0) + (player.get("result") == result)
    values = {suffix: player.get(field) for field, suffix in METRICS[platform].items()}
    if platform == "pw":
        stars, previous = player.get("pvpStars"), player.get("_prev_pvpStars")
        values["stars_change"] = stars - previous if numeric(stars) and numeric(previous) else None
    for key, value in values.items():
        total = "total_" + key
        if not numeric(value):
            missing = stats.setdefault("_missing", [])
            if total not in missing:
                missing.append(total)
        stats[total] = stats.get(total, 0) + (value if numeric(value) else 0)


def update_live(platform, daily, entries):
    for sid, data, _, _, _, nickname, result in entries:
        mid = data.get("matchId") or data.get("match_id")
        if not mid:
            continue
        ended = finish_time(data.get("_report_base", {}).get("endTime") or data.get("endTime"))
        day = (ended or datetime.now(BEIJING)).date().isoformat()
        stats = daily.setdefault(sid, {})
        if stats.get("_day", day) > day:
            continue  # Late observations still go into the dated match archive.
        if stats.get("_day", day) < day:
            stats.clear()
        stats["_day"] = day
        player = {**data, **data.get("_report_detail", {}), "nickname": nickname, "result": result}
        for field in data.get("_report_missing", ()):
            player.pop(field, None)
        add_match(stats, platform, str(mid), player)
