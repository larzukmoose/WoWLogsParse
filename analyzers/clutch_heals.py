from models import RaidReport, SpellCastRecord, HealthPointEvent, format_milliseconds

# Direct heals that appear in heal_timelines
CLUTCH_HEAL_ABILITY_IDS = {
    # Shaman - Chain Heal
    1064, 10622, 10623,
    # Shaman - Lesser Healing Wave
    8004, 8008, 8010, 10466, 10467, 10468,
    # Shaman - Healing Wave
    331, 332, 547, 913, 939, 959, 8005, 10395, 10396, 25357,
    # Priest - Flash Heal
    2061, 9472, 9473, 9474, 10915, 10916, 10917,
    # Druid - Healing Touch
    5185, 5186, 5187, 5188, 5189, 5190, 5191, 5192, 5193, 5194, 25297,
    # Druid - Regrowth (initial heal only; HoT ticks excluded by hot_tick filter below)
    8936, 8938, 8939, 8940, 8941, 9750, 9856, 9857, 9858, 26980,
    # Druid - Swiftmend
    18562,
}

# Buff applications that appear in spell_cast_records (fetched as applybuff events)
CLUTCH_BUFF_ABILITY_IDS = {
    # Priest - Power Word: Shield (all ranks)
    17, 592, 600, 3747, 6065, 6066, 10898, 10899, 10900, 10901,
}


def collect_clutch_records(
    raid_report: RaidReport,
    fight_id_filter: int = None,
    player_name: str = None,
) -> list[SpellCastRecord]:
    """Return SpellCastRecord objects for every clutch heal/buff cast in the report."""
    records: list[SpellCastRecord] = []

    # Heals from heal_timelines
    for fid, fight in raid_report.fights.items():
        if fight_id_filter is not None and fid != fight_id_filter:
            continue
        for caster_name, timeline in fight.heal_timelines.items():
            if player_name and caster_name.lower() != player_name.lower():
                continue
            for heal in timeline.events:
                if heal.ability_id not in CLUTCH_HEAL_ABILITY_IDS:
                    continue
                if heal.hot_tick:  # skip HoT ticks (e.g. Regrowth DoT portion)
                    continue
                ability_name = heal.heal_name
                if heal.is_chain_heal_bounce is False:
                    ability_name += " (direct)"
                elif heal.is_chain_heal_bounce is True:
                    ability_name += " (bounce)"
                records.append(SpellCastRecord(
                    caster_name=heal.caster_name,
                    target_name=heal.target_name,
                    ability_name=ability_name,
                    ability_id=heal.ability_id,
                    time=heal.time,
                    fight_id=fid,
                ))

    # Buffs (PW:S) from spell_cast_records
    for record in raid_report.spell_cast_records:
        if record.ability_id not in CLUTCH_BUFF_ABILITY_IDS:
            continue
        if fight_id_filter is not None and record.fight_id != fight_id_filter:
            continue
        if player_name and record.caster_name.lower() != player_name.lower():
            continue
        records.append(record)

    return records


def link_records(raid_report: RaidReport, records: list[SpellCastRecord]):
    """Populate hp_event and damage_event on each SpellCastRecord."""
    for fight in raid_report.fights.values():
        for timeline in fight.hp_timelines.values():
            timeline.sort_by_time()

    for record in records:
        fight = raid_report.get_fight(record.fight_id)
        if fight is None:
            continue
        hp_timeline = fight.get_hp_timeline(record.target_name)
        if hp_timeline is None:
            continue

        last_hp: HealthPointEvent = None
        last_damage: HealthPointEvent = None
        for hpe in hp_timeline.events:
            if hpe.time == 0:
                continue  # skip synthetic starting event
            if hpe.time < record.time:
                last_hp = hpe
                if hpe.damage > 0:
                    last_damage = hpe
        record.hp_event = last_hp
        record.damage_event = last_damage


class ClutchHealsAnalyzer:
    def analyze(
        self,
        raid_report: RaidReport,
        fight_id: int = None,
        player_name: str = None,
        events_to_print: int = 5,
        include_low_entry: bool = False,
    ) -> None:
        records = collect_clutch_records(raid_report, fight_id, player_name)
        link_records(raid_report, records)
        if not include_low_entry:
            records = [r for r in records if r.damage_event is not None]
        _print_most_clutch(raid_report, records, events_to_print)


def _print_most_clutch(raid_report: RaidReport, records: list[SpellCastRecord], events_to_print: int):
    def sort_key(r: SpellCastRecord):
        if r.hp_event is None:
            return (1, float('inf'))
        return (0, r.hp_event.percent)

    records.sort(key=sort_key)

    print(f"\nTop {events_to_print} Clutch Heals of {raid_report.name}\n")

    printed = 0
    i = 0
    while printed < events_to_print and i < len(records):
        record = records[i]
        i += 1

        if record.hp_event is None:
            continue

        fight = raid_report.get_fight(record.fight_id)
        damage_link = (
            f"https://vanilla.warcraftlogs.com/reports/{raid_report.id}"
            f"?fight={fight.id}&type=resources&source={record.hp_event.actor_id}&view=events"
        )
        fight_link = f"https://vanilla.warcraftlogs.com/reports/{raid_report.id}?fight={fight.id}"

        if record.damage_event is not None:
            delay_str = format_milliseconds(record.time - record.damage_event.time)
            hit_str = f", {delay_str} after they got [hit to {record.damage_event.percent}%]({damage_link})"
        else:
            hit_str = f" (entered fight low, [resources]({damage_link}))"

        print(
            f"{printed + 1}: {record.caster_name} cast {record.ability_name} on "
            f"{record.target_name} at {record.hp_event.percent}%"
            f"{hit_str} during [{fight.name}]({fight_link})"
        )
        printed += 1

    print()
