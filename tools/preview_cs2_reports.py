"""Re-render the verified five-player match and daily digest without starting the bot."""
import argparse
import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from instances import cs2_match_report as reports
from instances.steam_auto import SteamAuto
from utils.steam_report_image import render_png


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="用真实比赛快照生成单局和日报 PNG")
    parser.add_argument("--output", type=Path, default=ROOT / "instconfig/generated/preview")
    output = parser.parse_args().output.resolve()
    fixture = ROOT / "docs/assets/pw-data-audit/radar-replay.json"
    snapshot = json.loads(fixture.read_bytes())

    match = reports.card_html(reports.Card(snapshot["match"], ""))
    archive = json.loads(fixture.with_name("daily-archive-replay.json").read_bytes())
    day = date.fromisoformat(snapshot["daily_date"])
    with TemporaryDirectory() as work:
        bot = SteamAuto(data_path=str(Path(work) / "steam_data.json"))
        seasons = snapshot["daily_radar"]
        for game in archive["matches"]:
            reports.archive_match(bot.data_path, game)
        bot.friend_pw_daily_stats = snapshot["day"]
        bot.friend_pw_history_stats = snapshot["history"]
        players = [{"nickname": name, "radar": data} for name, data in seasons.items()]
        sections = bot.build_daily_sections(reports.radar_section(players, daily=True), day)
        daily = bot._build_daily_stats_html(f'每日统计日报　{day} · 三位好友回放', sections)

    print(render_png(match, output / "match-five.png", "#match-card", 448))
    print(render_png(daily, output / "daily.png", "#daily-card", 900))


if __name__ == "__main__":
    main()
