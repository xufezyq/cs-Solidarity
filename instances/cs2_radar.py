"""Render Perfect World radar panels inside existing HTML reports."""
from html import escape
import math
from pathlib import Path

from cs2_platforms.match_facts import RADAR_FIELDS, is_match_best, numeric


AXES = ("火力", "开局", "补枪", "狙击", "道具", "残局")
LABELS = ("ADR", "首杀", "补枪击杀", "AWP 击杀", "道具伤害", "残局取胜")
OUTER = (120, 20, 50, 30, 8, 10)
CSS = Path(__file__).with_name("templates") / "cs2_radar.css"
PLAYER_COLORS = ("#a7e3cc", "#ffbd89", "#bfb3ff", "#80caff", "#f7a9c4",
                 "#f0d27a", "#82dcd9", "#e4b897", "#b6d687", "#a9b9ef")


def player_color(index):
    return PLAYER_COLORS[index % len(PLAYER_COLORS)]


def _rates(sample):
    if not isinstance(sample, dict) or not numeric(sample.get("rounds")) or sample["rounds"] <= 0:
        return None
    totals = sample.get("totals")
    if not isinstance(totals, list) or len(totals) != 6 or not all(numeric(v) and v >= 0 for v in totals):
        return None
    return [v / sample["rounds"] * (1 if i in (0, 4) else 100) for i, v in enumerate(totals)]


def _point(index, radius):
    angle = index * math.tau / 6 - math.pi / 2
    return 92 + radius * math.cos(angle), 75 + radius * math.sin(angle)


def _polygon(radii, style):
    points = " ".join("%.2f,%.2f" % _point(i, r) for i, r in enumerate(radii))
    return f'<polygon class="{style}" points="{points}"/>'


def _chart(series, outer):
    shapes = [_polygon([r] * 6, "rr-ring") for r in (13, 26, 39, 52)]
    for i, label in enumerate(AXES):
        x, y = _point(i, 52)
        shapes.append(f'<path class="rr-ring" d="M92 75L{x:.2f} {y:.2f}"/>')
        x, y = _point(i, 68 if i in (0, 3) else 79)
        shapes.append(f'<text x="{x:.2f}" y="{y+4:.2f}" text-anchor="middle">{label}</text>')
    for rates, style in zip(series, ("rr-solid", "rr-dash")):
        if rates is not None:
            shapes.append(_polygon([52 * v / cap for v, cap in zip(rates, outer)], style))
    return '<svg viewBox="0 0 184 150">' + "".join(shapes) + "</svg>"


def radar_section(players, *, daily=False, peaks=None):
    keys = ("recent", "season") if daily else ("current", "prior")
    series = [[_rates(p.get("radar", {}).get(key)) for key in keys] for p in players]
    if not any(line for pair in series for line in pair):
        return ""
    outer = list(OUTER)
    for pair in series:
        for line in pair:
            if line is not None:
                outer = [max(cap, math.ceil(v)) for cap, v in zip(outer, line)]
    first, second = ("最近 20 场", "赛季") if daily else ("本场", "赛前 20 场")
    title = "完美六维对照" if daily else "本场六维"
    theme = "rr-day" if daily else "rr-match"
    heading = "" if daily else f"<h2>{title}</h2>"
    html = [f'<style>{CSS.read_text(encoding="utf8")}</style><div class="rr {theme}">{heading}',
            f'<p class="rr-legend"><i></i>{first}　<em></em>{second}</p>']
    raw = []
    peaks = peaks or {}
    if not daily:
        for p, pair in zip(players, series):
            raw.append([pair[0][0], *p["radar"]["current"]["totals"][1:]] if pair[0] else [None] * 6)
    # Group in fives so larger daily rosters retain readable charts and tables.
    for start in range(0, len(players), 5):
        group = players[start:start+5]
        pairs = series[start:start+5]
        html.append(f'<div class="rr-grid rr-n{len(group)}">')
        names = [escape(str(p["nickname"])) for p in group]
        for index, (p, name, pair) in enumerate(zip(group, names, pairs), start):
            accent = "" if daily else f' style="--player:{player_color(index)}"'
            html.append(f'<div class="rr-person"{accent}><b>{name}</b>{_chart(pair, outer)}')
            meta = []
            if daily and pair[1]:
                radar = p["radar"]
                meta.append(f'{escape(str(radar["season_id"]))} · {int(radar["season"]["count"])} 场')
            for label, line in zip((first, second), pair):
                if line is None:
                    meta.append(label + "数据不足")
            if meta:
                html.append('<small>' + "　".join(meta) + '</small>')
            html.append('</div>')
        cols = 2 if daily else 1
        html.append('</div><table class="rr-data"><thead><tr><th>指标</th>')
        for index, name in enumerate(names, start):
            accent = "" if daily else f' style="color:{player_color(index)}"'
            html.append(f'<th colspan="{cols}"{accent}>{name}</th>')
        html.append('</tr>')
        if daily:
            html.append('<tr><th></th>' + '<th>近20</th><th>赛季</th>' * len(group) + '</tr>')
        html.append('</thead><tbody>')
        for i, label in enumerate(LABELS):
            if daily and i:
                label += " / 回合" if i == 4 else " / 百回合"
            html.append(f'<tr><th>{label}</th>')
            for index, pair in enumerate(pairs, start):
                if daily:
                    cells = [f"{line[i]:.2f}" if line else "—" for line in pair]
                elif pair[0]:
                    value = raw[index][i]
                    cell = f"{value:g}"
                    if is_match_best(value, peaks.get(RADAR_FIELDS[i])):
                        cell = f'<b class="rr-best" style="--player:{player_color(index)}">{cell}</b>'
                    cells = [cell]
                else:
                    cells = ["—"]
                html.extend(f'<td>{cell}</td>' for cell in cells)
            html.append('</tr>')
        html.append('</tbody></table>')
    html.append('</div>')
    return "".join(html)
