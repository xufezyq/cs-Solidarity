"""Facts kept from the match detail response for the Steam reporting pipeline."""
from math import isfinite

AXES = (("adpr", "均伤"), ("entryKill", "首杀"), ("tradeFragCount", "补枪"),
        ("assist", "助攻"), ("flashSuccess", "闪白"), ("headShotRatio", "爆头率"))


def numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def attach_detail(group, base, players, *, perfect_world):
    by_id = {str(p["playerId"]): p for p in players if p.get("playerId")}
    peaks = {}
    if perfect_world and len(by_id) == 10:
        for field, _ in AXES:
            values = [p.get(field) for p in by_id.values()]
            if all(numeric(v) and v >= 0 for v in values):
                peaks[field] = max(values)

    for sid, data in group:
        player = by_id.get(str(sid), {})
        if data.get("team") is None and player.get("team") is not None:
            data["team"] = player["team"]
        for key in ("score1", "score2", "winTeam"):
            if data.get(key) is None and base.get(key) is not None:
                data[key] = base[key]
        data["_report_base"] = {key: base[key] for key in (
            "endTime", "duration", "greenMatch", "map", "mapEn", "mapUrl", "score1", "score2",
            "halfScore1", "halfScore2", "extraScore1", "extraScore2") if base.get(key) is not None}
        data["_report_peaks"] = peaks
        data["_report_detail"] = {key: player[key] for key in (
            "team", "avatar", "kill", "death", "assist", "rating", "pwRating", "we",
            "pvpScore", "pvpScoreChange", "pvpStars", "kast", "rws", "mvp", "fourKill",
            "threeKill", "fiveKill", "vs3", "vs4", "vs5", "entryKill", "entryDeath", "tradeFragCount",
            "adpr", "headShotRatio", "flashSuccess") if player.get(key) is not None}
