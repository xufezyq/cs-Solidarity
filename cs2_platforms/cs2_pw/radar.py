"""Perfect World ladder history used by the match and daily radar charts."""
import asyncio
from datetime import datetime, timedelta
from math import isfinite

import requests
from cs2_platforms.match_facts import RADAR_FIELDS, match_peaks


def _page(uid, token, player, until, page):
    from cs_demo_downloader.core.downloader_pwa import (
        PWA_USER_MATCH_LIST_GAME_TYPES, PWA_USER_MATCH_LIST_URL,
        PWA_SEASON_TIME_RANGES, build_pwa_list_headers, decrypt_pwa_et_payload,
    )

    params = {
        "uid": player, "access_token": token, "page": page, "page_size": 50,
        "game_types": PWA_USER_MATCH_LIST_GAME_TYPES, "ticket_id": "",
        "start_time": "2016-01-01 00:00:00", "end_time": until,
    }
    # Historical replays need the archived season selector on this endpoint.
    for season, (start, end) in PWA_SEASON_TIME_RANGES.items():
        if start <= until <= end:
            params["season"] = season
            break
    response = requests.get(PWA_USER_MATCH_LIST_URL, params=params,
                            headers=build_pwa_list_headers(uid, token), timeout=8)
    if response.status_code != 200:
        raise ValueError("完美网页历史请求失败")
    packet = response.json()
    if packet.get("code") != 0:
        raise ValueError("完美网页历史不可用")
    data = packet.get("data")
    if isinstance(data, dict) and "e" in data and "t" in data:
        data = decrypt_pwa_et_payload(str(data["e"]), str(data["t"]))
    if isinstance(data, dict):
        data = next((data[k] for k in ("list", "records", "matches", "items", "data")
                     if isinstance(data.get(k), list)), None)
    if not isinstance(data, list):
        raise ValueError("完美网页历史格式不完整")
    return data


def _totals(row):
    result = row["match_result"]
    rounds = int(result["ct_win_times"]) + int(result["t_win_times"])
    if rounds <= 0:
        raise ValueError("缺少回合数")
    totals = [float(row["adpr"]) * rounds, int(row["first_kill"]),
              int(row["trade_frag_count"]), int(row["awp_kill_num"]),
              int(row["grenade_dmg"]) + int(row["incendiary_dmg"]),
              sum(int(row[f"1v{i}"]) for i in range(1, 6))]
    if any(not isfinite(v) or v < 0 for v in totals):
        raise ValueError("无效六维数据")
    return rounds, totals


def summarize(rows):
    """Store the denominator and additive values; ADR is weighted by rounds."""
    if not rows:
        return None
    try:
        samples = [_totals(row) for row in rows]
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    return {"count": len(rows), "rounds": sum(r for r, _ in samples),
            "totals": [sum(column) for column in zip(*(v for _, v in samples))]}


def _history(uid, token, player, cutoff, count, match_id=None, finished=None):
    """The server may include later games on the end date. Filter each timestamp."""
    until = ((finished or cutoff) + timedelta(days=1)).strftime("%Y-%m-%d 00:00:00")
    rows = {}
    current = None
    page = 1
    seen_pages = set()
    while True:
        try:
            batch = _page(uid, token, player, until, page)
        except (requests.Timeout, requests.ConnectionError):
            if page > 1:
                break
            batch = _page(uid, token, player, until, page)
        signature = tuple(str(r.get("match", "")) for r in batch)
        if signature in seen_pages:
            break
        seen_pages.add(signature)
        for row in batch:
            if str(player) not in (str(row.get("user_id")), str(row.get("steam_id"))):
                continue
            mid = str(row.get("match") or "").removeprefix("PVP@")
            if not mid:
                continue
            if mid == match_id:
                current = row
            elif "天梯" in str(row.get("match_name") or ""):
                ended = datetime.fromisoformat(row["match_result"]["date"])
                if ended < cutoff:
                    rows[mid] = (ended, row)
        if len(rows) >= count or len(batch) < 50:
            break
        page += 1
    ordered = sorted(rows.values(), key=lambda item: item[0], reverse=True)
    return current, [row for _, row in ordered[:count]]


async def match_radar(uid, token, player, mid, start, end=None):
    cutoff = datetime.fromisoformat(start)
    current, prior = await asyncio.to_thread(
        _history, uid, token, player, cutoff, 20, mid.removeprefix("PVP@"),
        datetime.fromisoformat(end) if end else None)
    if current is None:
        return {}
    return {"current": summarize([current]),
            "prior": summarize(prior) if len(prior) == 20 else None}


async def match_radar_peaks(uid, token, roster, mid, end, current):
    """Reuse friends' current rows. Read just the match-day page for other players."""
    if len(roster) != 10 or len(set(roster)) != 10:
        return {}
    until = (datetime.fromisoformat(end) + timedelta(days=1)).strftime("%Y-%m-%d 00:00:00")
    mid = mid.removeprefix("PVP@")
    limit = asyncio.Semaphore(3)

    async def sample(sid):
        record = current.get(sid)
        if not record:
            async with limit:
                try:
                    rows = await asyncio.to_thread(_page, uid, token, sid, until, 1)
                    row = next((r for r in rows if str(r.get("match")).removeprefix("PVP@") == mid
                                and sid in (str(r.get("user_id")), str(r.get("steam_id")))), None)
                    record = summarize([row]) if row else None
                except (requests.RequestException, ValueError, TypeError, KeyError):
                    return {}
        if not record:
            return {}
        adr_total, *counts = record["totals"]
        return dict(zip(RADAR_FIELDS, (adr_total / record["rounds"], *counts)))

    samples = await asyncio.gather(*(sample(sid) for sid in roster))
    return match_peaks(dict(zip(roster, samples)), RADAR_FIELDS)


async def daily_radar(api, player, cutoff):
    try:
        profile = await asyncio.wait_for(api.get_userdetail(player), timeout=10)
    except (TimeoutError, asyncio.TimeoutError):
        profile = None
    season = (profile.get("data") or {}) if isinstance(profile, dict) else {}
    count = int(season.get("cnt") or 0)
    _, rows = await asyncio.to_thread(_history, api.uid, api.token, player, cutoff,
                                      max(20, count))
    recent = summarize(rows[:20]) if len(rows) >= 20 else None
    current = rows[:count]
    # The web history can span several seasons. Only label a season after
    # its count and independent season K/D/A agree with the selected games.
    verified = count > 0 and len(current) == count and season.get("seasonId")
    if verified:
        try:
            verified = all(sum(int(row[key]) for row in current) == int(season[field])
                           for key, field in (("kill", "kills"), ("death", "deaths"), ("assist", "assists")))
        except (KeyError, TypeError, ValueError):
            verified = False
    return {"recent": recent, "season": summarize(current) if verified else None,
            "season_id": season.get("seasonId") if verified else None}
