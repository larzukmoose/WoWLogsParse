from dataclasses import dataclass, field

from models import RaidReport, HealthPointEvent, format_milliseconds
from analyzers.natures_swiftness import link_ns_events
from analyzers.clutch_heals import collect_clutch_records, link_records


@dataclass
class _UnifiedEvent:
    time: int         # absolute timestamp (used for sort)
    relative_ms: int  # ms after the triggering damage event
    caster_name: str
    description: str  # "Nature's Swiftness → {heal}" or "{ability_name}"
    hp_percent: float # target HP% at this event


@dataclass
class _ClutchMoment:
    fight_id: int
    target_name: str
    min_hp_percent: float            # lowest HP% across all casts in this moment
    damage_event: HealthPointEvent   # the hit that triggered the response
    events: list[_UnifiedEvent] = field(default_factory=list)


def _deduplicate_events(events: list[_UnifiedEvent]) -> list[_UnifiedEvent]:
    """Within a moment, if the same caster has both a plain heal and an NS entry at the
    same timestamp, keep only the NS version (the plain heal is the same cast, just shown twice
    because it also appears in the heal_timelines data)."""
    best: dict[tuple, _UnifiedEvent] = {}
    for event in events:
        key = (event.caster_name, event.time)
        existing = best.get(key)
        if existing is None:
            best[key] = event
        elif "Nature's Swiftness" in event.description:
            best[key] = event  # prefer the NS description over the plain heal
    return list(best.values())


class UnifiedClutchAnalyzer:
    def analyze(
        self,
        raid_report: RaidReport,
        fight_id: int = None,
        player_name: str = None,
        events_to_print: int = 5,
        include_low_entry: bool = False,
        verbose: bool = False,
    ) -> None:
        link_ns_events(raid_report)
        # Collect ALL casters' heal/buff records (no player filter here —
        # we want the full picture of who responded to each clutch moment)
        records = collect_clutch_records(raid_report, fight_id_filter=fight_id)
        link_records(raid_report, records)

        moments: dict[tuple, _ClutchMoment] = {}

        # --- NS events ---
        for ns_event in raid_report.ns_events:
            if fight_id is not None and ns_event.fight_id != fight_id:
                continue
            if ns_event.heal_event is None or ns_event.heal_hp_event is None or ns_event.ns_damage_event is None:
                continue
            if ns_event.ns_damage_event.time == 0 and not include_low_entry:
                continue

            key = (ns_event.fight_id, ns_event.heal_event.target_name, ns_event.ns_damage_event.time)
            if key not in moments:
                moments[key] = _ClutchMoment(
                    fight_id=ns_event.fight_id,
                    target_name=ns_event.heal_event.target_name,
                    min_hp_percent=ns_event.heal_hp_event.percent,
                    damage_event=ns_event.ns_damage_event,
                )
            moment = moments[key]
            moment.min_hp_percent = min(moment.min_hp_percent, ns_event.heal_hp_event.percent)
            moment.events.append(_UnifiedEvent(
                time=ns_event.heal_event.time,
                relative_ms=ns_event.heal_event.time - ns_event.ns_damage_event.time,
                caster_name=ns_event.caster_name,
                description=f"Nature's Swiftness → {ns_event.heal_event.heal_name}",
                hp_percent=ns_event.heal_hp_event.percent,
            ))

        # --- Direct heals and buffs ---
        for record in records:
            if record.hp_event is None or record.damage_event is None:
                continue

            key = (record.fight_id, record.target_name, record.damage_event.time)
            if key not in moments:
                moments[key] = _ClutchMoment(
                    fight_id=record.fight_id,
                    target_name=record.target_name,
                    min_hp_percent=record.hp_event.percent,
                    damage_event=record.damage_event,
                )
            moment = moments[key]
            moment.min_hp_percent = min(moment.min_hp_percent, record.hp_event.percent)
            moment.events.append(_UnifiedEvent(
                time=record.time,
                relative_ms=record.time - record.damage_event.time,
                caster_name=record.caster_name,
                description=record.ability_name,
                hp_percent=record.hp_event.percent,
            ))

        for moment in moments.values():
            moment.events = _deduplicate_events(moment.events)
            moment.events.sort(key=lambda e: e.time)

        ranked = sorted(moments.values(), key=lambda m: m.min_hp_percent)
        self._print(raid_report, ranked, events_to_print, player_name, verbose)

    def _print(self, raid_report: RaidReport, moments: list[_ClutchMoment], events_to_print: int, player_name: str, verbose: bool = False):
        max_per_moment = None if verbose else 5
        print(f"\nTop {events_to_print} Clutch Heal Moments of {raid_report.name}\n")

        printed = 0
        for moment in moments:
            if printed >= events_to_print:
                break
            if player_name and not any(e.caster_name.lower() == player_name.lower() for e in moment.events):
                continue

            fight = raid_report.get_fight(moment.fight_id)
            damage_link = (
                f"https://vanilla.warcraftlogs.com/reports/{raid_report.id}"
                f"?fight={fight.id}&type=resources&source={moment.damage_event.actor_id}&view=events"
            )
            fight_link = f"https://vanilla.warcraftlogs.com/reports/{raid_report.id}?fight={fight.id}"

            print(
                f"{printed + 1}: {moment.target_name} was at {moment.min_hp_percent}% "
                f"during [{fight.name}]({fight_link}), after [hit to {moment.damage_event.percent}%]({damage_link})"
            )
            visible = moment.events if max_per_moment is None else moment.events[:max_per_moment]
            hidden = len(moment.events) - len(visible)
            for event in visible:
                rel_str = format_milliseconds(event.relative_ms)
                print(f"\t+{rel_str}  {event.caster_name} → {event.description} (target at {event.hp_percent}%)")
            if hidden > 0:
                print(f"\t... and {hidden} more (use --verbose to show all)")

            printed += 1

        print()
