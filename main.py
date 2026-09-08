import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import warcraftlogs_client as wlc
from models import RaidReport, FightReport, NaturesSwiftnessEvent, HealEvent, HealthPointEvent, SpellCastRecord
from analyzers.natures_swiftness import NaturesSwiftnessAnalyzer
from analyzers.clutch_heals import ClutchHealsAnalyzer
from analyzers.unified_clutch import UnifiedClutchAnalyzer

CLIENT_JSON_FILE = "WarcraftLogsClient.json"
CLIENT_JSON_URL = "https://www.warcraftlogs.com/api/clients"

TOTEM_WINDFURY_ABILITY_ID = 10610
POWER_WORD_SHIELD_IDS = [17, 592, 600, 3747, 6065, 6066, 10898, 10899, 10900, 10901]
CHAIN_HEAL_IDS = {1064, 10622, 10623}


def mark_chain_heal_bounces(raid_report: RaidReport):
    """For every Chain Heal event, set is_chain_heal_bounce=False (direct target)
    or True (bounce). Groups events within the same ~5ms window per caster;
    the highest pre-crit heal amount in the group is the direct target."""
    for fight in raid_report.fights.values():
        for timeline in fight.heal_timelines.values():
            events = timeline.events
            i = 0
            while i < len(events):
                heal = events[i]
                if heal.ability_id not in CHAIN_HEAL_IDS:
                    i += 1
                    continue
                # Collect all chain heal events within ~5ms of this one
                group = [heal]
                j = i + 1
                while j < len(events) and events[j].ability_id in CHAIN_HEAL_IDS and abs(events[j].time - heal.time) < 5:
                    group.append(events[j])
                    j += 1
                # Highest pre-crit amount = direct target; rest are bounces
                group.sort(key=lambda h: h.get_pre_critical_heal_amount(), reverse=True)
                group[0].is_chain_heal_bounce = False
                for h in group[1:]:
                    h.is_chain_heal_bounce = True
                i = j


def load_credentials(client_id: str, client_secret: str) -> tuple[str, str]:
    if client_id and client_secret:
        return client_id, client_secret

    if os.path.exists(CLIENT_JSON_FILE):
        with open(CLIENT_JSON_FILE) as f:
            data = json.load(f)
        return data.get("ClientId", ""), data.get("ClientSecret", "")

    # Create empty file for user to fill in
    with open(CLIENT_JSON_FILE, "w") as f:
        json.dump({"ClientId": "", "ClientSecret": ""}, f, indent=2)
    raise SystemExit(
        f"No --client-id/--client-secret provided and no {CLIENT_JSON_FILE} found. "
        f"An empty file was created — fill in your credentials from {CLIENT_JSON_URL}."
    )


def build_raid_report(token: str, report_id: str, fight_id_filter: int = None) -> RaidReport:
    print(f"Fetching report metadata for {report_id}...")
    metadata = wlc.fetch_report_metadata(token, report_id)
    report_data = metadata["data"]["reportData"]["report"]

    raid_report = RaidReport(id=report_id, name=report_data["title"])

    for fight in report_data["fights"]:
        raid_report.add_fight(FightReport(
            id=fight["id"],
            name=fight["name"],
            start_time=fight["startTime"],
            end_time=fight["endTime"],
        ))

    for actor in report_data["masterData"]["actors"]:
        raid_report.add_actor(actor["id"], actor["name"])

    fight_ids = [fight_id_filter] if fight_id_filter else list(raid_report.fights.keys())

    # Fetch NS casts (Shaman + Druid in parallel inside fetch_ns_casts)
    print("Fetching Nature's Swiftness casts...")
    ns_events_raw = wlc.fetch_ns_casts(token, report_id, fight_ids)
    for raw in ns_events_raw:
        source_name = raid_report.get_actor(raw["sourceID"])
        ns_event = NaturesSwiftnessEvent(
            caster_name=source_name,
            time=raw["timestamp"],
            fight_id=raw["fight"],
        )
        raid_report.ns_events.append(ns_event)

    # Fetch heals, damage taken, and totem buffs per fight in parallel
    print("Fetching heal, damage, and buff events per fight...")

    def fetch_fight_data(fight_id: int):
        fight = raid_report.get_fight(fight_id)
        heals = wlc.fetch_heals_for_fight(token, report_id, fight_id, 0, fight.end_time)
        damage = wlc.fetch_damage_taken_for_fight(token, report_id, fight_id, 0, fight.end_time)
        windfury_buffs = wlc.fetch_totem_buffs_for_fight(token, report_id, fight_id, 0, fight.end_time, TOTEM_WINDFURY_ABILITY_ID)
        # Fetch PW:S buff applications sequentially — one per rank — to avoid rate-limit bursts
        pws_buffs = []
        for aid in POWER_WORD_SHIELD_IDS:
            pws_buffs.extend(wlc.fetch_totem_buffs_for_fight(token, report_id, fight_id, 0, fight.end_time, aid))
        return fight_id, heals, damage, windfury_buffs, pws_buffs

    # cap at 4 concurrent fights to stay well within the API rate limit
    with ThreadPoolExecutor(max_workers=min(4, len(fight_ids))) as executor:
        futures = {executor.submit(fetch_fight_data, fid): fid for fid in fight_ids}
        for future in as_completed(futures):
            fight_id, heals, damage, windfury_buffs, pws_buffs = future.result()
            fight = raid_report.get_fight(fight_id)

            for raw in heals:
                if raw.get("type") != "heal":
                    continue  # ignore absorbs
                source_name = raid_report.get_actor(raw["sourceID"])
                target_name = raid_report.get_actor(raw["targetID"])
                heal_amount = raw.get("amount", 0)
                overheal = raw.get("overheal", 0)
                critical = raw.get("hitType") == 2
                hot_tick = "tick" in raw
                ability_name = raid_report.get_ability(raw.get("abilityGameID", 0))

                heal_event = HealEvent(
                    time=raw["timestamp"],
                    damage_healed=heal_amount,
                    overheal=overheal,
                    caster_name=source_name,
                    target_name=target_name,
                    heal_name=ability_name,
                    critical_heal=critical,
                    hot_tick=hot_tick,
                    ability_id=raw.get("abilityGameID", 0),
                )
                fight.add_heal_event(heal_event)

                if heal_amount > 0 and raw.get("hitPoints") is not None:
                    hp_event = HealthPointEvent(
                        time=raw["timestamp"],
                        damage=-heal_amount,
                        percent=raw["hitPoints"],
                        name=target_name,
                        actor_id=raw["targetID"],
                    )
                    fight.add_hp_event(hp_event)

            for raw in damage:
                if not raw.get("amount"):
                    continue
                if raw.get("hitPoints") is None:
                    continue
                target_name = raid_report.get_actor(raw["targetID"])
                hp_event = HealthPointEvent(
                    time=raw["timestamp"],
                    damage=raw["amount"],
                    percent=raw["hitPoints"],
                    name=target_name,
                    actor_id=raw["targetID"],
                )
                fight.add_hp_event(hp_event)

            # windfury_buffs fetched but not yet processed (mirrors C# stub behavior)

            for raw in pws_buffs:
                if raw.get("type") != "applybuff":
                    continue
                caster_name = raid_report.get_actor(raw["sourceID"])
                target_name = raid_report.get_actor(raw["targetID"])
                ability_id = raw.get("abilityGameID", 0)
                record = SpellCastRecord(
                    caster_name=caster_name,
                    target_name=target_name,
                    ability_name=raid_report.get_ability(ability_id),
                    ability_id=ability_id,
                    time=raw["timestamp"],
                    fight_id=fight_id,
                )
                raid_report.spell_cast_records.append(record)

    return raid_report


def main():
    # DEBUG: uncomment to run without CLI args
    # sys.argv = ["main.py", "wqWkVPDMHmxXahR8"]

    parser = argparse.ArgumentParser(description="WoWLogsParse — WarcraftLogs raid analysis tool")
    parser.add_argument("report_id", help="WarcraftLogs report ID (e.g. TawjLt1kM48nxf6c)")
    parser.add_argument("--fight-id", type=int, default=None, help="Restrict analysis to a single fight ID")
    parser.add_argument("--player-name", type=str, default=None, help="Restrict output to one player's events")
    parser.add_argument("--events-to-print", type=int, default=5, help="Number of top events to display (default: 5)")
    parser.add_argument("--client-id", type=str, default=None, help="WarcraftLogs OAuth client ID")
    parser.add_argument("--client-secret", type=str, default=None, help="WarcraftLogs OAuth client secret")
    parser.add_argument(
        "--analyzer", choices=["ns", "clutch", "unified"], default="ns",
        help="ns: Nature's Swiftness only | clutch: all direct heals/shields | unified: combined ranked list (default: ns)"
    )
    parser.add_argument(
        "--include-low-entry", action="store_true", default=False,
        help="Include results where the target entered the fight already low (omitted by default as these are usually pets or non-critical targets)"
    )
    parser.add_argument(
        "--verbose", action="store_true", default=False,
        help="Show all events per clutch moment (default: cap at 5)"
    )
    args = parser.parse_args()

    print(f"Running report for {args.report_id}")
    client_id, client_secret = load_credentials(args.client_id, args.client_secret)
    token = wlc.get_token(client_id, client_secret)

    raid_report = build_raid_report(token, args.report_id, fight_id_filter=args.fight_id)
    mark_chain_heal_bounces(raid_report)

    kwargs = dict(fight_id=args.fight_id, player_name=args.player_name, events_to_print=args.events_to_print)

    if args.analyzer == "ns":
        NaturesSwiftnessAnalyzer().analyze(raid_report, **kwargs)
    elif args.analyzer == "clutch":
        ClutchHealsAnalyzer().analyze(raid_report, include_low_entry=args.include_low_entry, **kwargs)
    elif args.analyzer == "unified":
        UnifiedClutchAnalyzer().analyze(raid_report, include_low_entry=args.include_low_entry, verbose=args.verbose, **kwargs)


if __name__ == "__main__":
    main()
