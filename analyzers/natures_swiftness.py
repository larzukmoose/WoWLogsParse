from models import (
    RaidReport,
    NaturesSwiftnessEvent,
    HealthPointEvent,
    times_approximately_match,
    format_milliseconds,
)


class NaturesSwiftnessAnalyzer:
    def analyze(self, raid_report: RaidReport, fight_id: int = None, player_name: str = None, events_to_print: int = 5) -> None:
        link_ns_events(raid_report)
        _print_most_critical(raid_report, events_to_print, player_name)


def link_ns_events(raid_report: RaidReport):
    # Sort all HP timelines first
    for fight in raid_report.fights.values():
        for timeline in fight.hp_timelines.values():
            timeline.sort_by_time()

    for ns_event in raid_report.ns_events:
        fight = raid_report.get_fight(ns_event.fight_id)
        if fight is None:
            continue

        heal_timeline = fight.get_heal_timeline(ns_event.caster_name)
        if heal_timeline is None:
            continue

        # Walk forward from NS cast time to find the first non-HoT, non-duplicate heal
        current_timestamp = 0
        for heal in heal_timeline.events:
            if times_approximately_match(heal.time, current_timestamp):
                continue
            current_timestamp = heal.time

            if heal.time < ns_event.time:
                continue
            if heal.hot_tick:
                continue

            ns_event.heal_event = heal
            break

        if ns_event.heal_event is None:
            print(f"Never found HealEvent for {ns_event.caster_name} at t={ns_event.time}, might be worth looking into")
            continue

        # Walk the heal target's HP timeline to find last-damage and last-HP before NS and before heal
        hp_timeline = fight.get_hp_timeline(ns_event.heal_event.target_name)
        if hp_timeline is None:
            print(f"null hp_timeline for fight {fight.id} for {ns_event.heal_event.target_name}")
            continue

        hp_before_ns: HealthPointEvent = None
        hp_before_heal: HealthPointEvent = None
        damage_before_ns: HealthPointEvent = None
        damage_before_heal: HealthPointEvent = None

        for hpe in hp_timeline.events:
            # Skip synthetic t=0 event — may have damage=1 if player entered fight below 100%,
            # which would produce spurious multi-thousand-second elapsed times
            if hpe.time == 0:
                continue

            if hpe.time < ns_event.time:
                hp_before_ns = hpe
                if hpe.damage > 0:
                    damage_before_ns = hpe

            if hpe.time < ns_event.heal_time:
                hp_before_heal = hpe
                if hpe.damage > 0:
                    damage_before_heal = hpe

        ns_event.ns_damage_event = damage_before_ns
        ns_event.ns_hp_event = hp_before_ns
        ns_event.heal_damage_event = damage_before_heal
        ns_event.heal_hp_event = hp_before_heal


def _print_most_critical(raid_report: RaidReport, events_to_print: int, player_name: str = None):
    events = [e for e in raid_report.ns_events if player_name is None or e.caster_name.lower() == player_name.lower()]

    # Sort ascending by HP% at heal time (lowest = most critical), nulls last
    def sort_key(e: NaturesSwiftnessEvent):
        if e.heal_hp_event is None:
            return (1, float('inf'))
        return (0, e.heal_hp_event.percent)

    events.sort(key=sort_key)

    print(f"\nTop {events_to_print} Nature's Swiftnesses of {raid_report.name}\n")

    printed = 0
    i = 0
    while printed < events_to_print and i < len(events):
        ns_event = events[i]
        i += 1

        if ns_event.heal_event is None:
            continue

        fight = raid_report.get_fight(ns_event.fight_id)
        damage_link = (
            f"https://vanilla.warcraftlogs.com/reports/{raid_report.id}"
            f"?fight={fight.id}&type=resources&source={ns_event.heal_hp_event.actor_id}&view=events"
        )
        fight_link = f"https://vanilla.warcraftlogs.com/reports/{raid_report.id}?fight={fight.id}"

        if ns_event.ns_damage_event is not None:
            heal_delay_str = format_milliseconds(ns_event.heal_event.time - ns_event.ns_damage_event.time)
            context_str = f"{heal_delay_str} after they got [hit to {ns_event.ns_damage_event.percent}%]({damage_link})"
        else:
            context_str = f"(entered fight low, [resources]({damage_link}))"

        line = (
            f"{printed + 1}: {ns_event.caster_name} NS'ed {ns_event.heal_event.target_name} "
            f"at {ns_event.heal_hp_event.percent}%, {context_str} "
            f"during [{fight.name}]({fight_link})"
        )
        print(line)

        # Find follow-up NS casts from other healers on the same target within 2 seconds
        follow_ups = [
            e for e in events
            if e.fight_id == fight.id
            and e.heal_event is not None
            and e.heal_event.target_name == ns_event.heal_event.target_name
            and e.caster_name != ns_event.caster_name
            and 0 <= (e.heal_time - ns_event.heal_time) < 2000
        ]
        follow_ups.sort(key=lambda e: e.heal_time)

        for follow_up in follow_ups:
            delay_str = format_milliseconds(follow_up.heal_time - ns_event.heal_time)
            hp_str = follow_up.heal_hp_event.percent if follow_up.heal_hp_event else "?"
            print(f"\t{follow_up.caster_name} followed up with an NS {delay_str} later, when {ns_event.heal_event.target_name} was at {hp_str}%")
            # Remove follow-ups from ranking so they don't appear as top entries themselves
            if follow_up in events:
                events.remove(follow_up)

        printed += 1

    print()
