"""Facts kept from the match detail response for the Steam reporting pipeline."""
from math import isfinite

AXES = (("adpr", "均伤"), ("entryKill", "首杀"), ("tradeFragCount", "补枪"),
        ("assist", "助攻"), ("flashSuccess", "闪白"), ("headShotRatio", "爆头率"))
RADAR_FIELDS = ("radarAdr", "radarOpening", "radarTrade", "radarAwp", "radarUtility", "radarClutch")


def numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def is_pw_s_promotion(previous, current):
    return numeric(previous) and numeric(current) and 0 <= previous < 2401 <= current


def match_peaks(by_id, fields):
    """A column is comparable only when every participant has a value."""
    peaks = {}
    if len(by_id) == 10:
        for field in fields:
            values = [p.get(field) for p in by_id.values()]
            if all(numeric(v) and v >= 0 for v in values):
                peaks[field] = max(values)
    return peaks


def is_match_best(value, peak):
    return numeric(value) and value > 0 and value == peak


def attach_detail(group, base, players, *, perfect_world):
    by_id = {str(p["playerId"]): p for p in players if p.get("playerId")}
    fields = ("kill", "assist", "pwRating", "we") if perfect_world else ("kill", "assist", "rating", "rws")
    if perfect_world:
        fields += tuple(key for key, _ in AXES if key not in fields)
    peaks = match_peaks(by_id, fields)

    for sid, data in group:
        player = by_id.get(str(sid), {})
        if data.get("team") is None and player.get("team") is not None:
            data["team"] = player["team"]
        for key in ("score1", "score2", "winTeam"):
            if data.get(key) is None and base.get(key) is not None:
                data[key] = base[key]
        data["_report_base"] = {key: base[key] for key in (
            "startTime", "endTime", "duration", "greenMatch", "map", "mapEn", "mapUrl", "score1", "score2",
            "halfScore1", "halfScore2", "extraScore1", "extraScore2") if base.get(key) is not None}
        data["_report_peaks"] = peaks
        data["_report_detail"] = {key: player[key] for key in (
            "team", "avatar", "kill", "death", "assist", "rating", "pwRating", "we",
            "pvpScore", "pvpScoreChange", "pvpStars", "kast", "rws", "mvp", "fourKill",
            "threeKill", "fiveKill", "vs3", "vs4", "vs5", "entryKill", "entryDeath", "tradeFragCount",
            "adpr", "headShotRatio", "flashSuccess") if player.get(key) is not None}


def match_periods(match, sides=(1, 2)):
    def pair(field):
        values = [match.get(f"{field}{i}") for i in sides]
        values = [int(v) if isinstance(v, str) and v.isdecimal() else v for v in values]
        return values if all(numeric(v) and v >= 0 and int(v) == v for v in values) else None

    total, first, second, extra = map(pair, ("score", "halfScore", "secondHalfScore", "extraScore"))
    if total and first and any(h > t for h, t in zip(first, total)):
        first = None
    if total and first and any(first):
        half_length = sum(first)
        if second and extra is None:
            extra = [t - h - s for t, h, s in zip(total, first, second)]
        elif not second and half_length in (12, 15) and not any(extra or []):
            # MR12/MR15 overtime starts with both teams on the regulation tie.
            if min(total) >= half_length:
                extra = [t - half_length for t in total]
            elif max(total) <= half_length + 1:
                extra = [0, 0]
        if second is None and extra is not None:
            second = [t - h - e for t, h, e in zip(total, first, extra)]
    return [(label, values) for label, values in (("上半场", first), ("下半场", second), ("加时", extra))
            if values and min(values) >= 0 and any(values)]


def report_sides(players):
    teams = {str(p.get("_report_detail", {}).get("team", p.get("team"))) for p in players}
    return (2, 1) if teams == {"2"} else (1, 2)


def text_score(match, sides=(1, 2)):
    score = ":".join(str(match.get(f"score{i}") if match.get(f"score{i}") is not None else "—") for i in sides)
    periods = {label: f"{a}:{b}" for label, (a, b) in match_periods(match, sides)}
    parts = []
    if "上半场" in periods and "下半场" in periods:
        parts.append("半场 " + periods.pop("上半场") + "/" + periods.pop("下半场"))
    parts.extend(f"{label} {value}" for label, value in periods.items())
    return score + (" (" + " | ".join(parts) + ")" if parts else "")
