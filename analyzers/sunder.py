from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional

from models import RaidReport, DebuffEvent, CastEvent

SUNDER_ARMOR_ID = 11597
EXPOSE_ARMOR_ID = 11198
DEMO_SHOUT_IDS = {1160, 6190, 11554, 11555, 11556}
BLOODTHIRST_IDS = {23881, 23892, 23893, 23894}
HEROIC_STRIKE_IDS = {78, 284, 285, 1608, 11564, 11565, 11566, 25286, 29707}
HAMSTRING_IDS = {1715, 7372, 7373, 25212}
RAGE_WASTE_IDS = BLOODTHIRST_IDS | HEROIC_STRIKE_IDS | HAMSTRING_IDS

SUNDER_MAX_STACKS = 5
SUNDER_DURATION_MS = 30_000
SUNDER_REFRESH_WINDOW_MS = 7_000   # sunder cast within last 7s before expiry = valid refresh
FIGHT_MIN_DURATION_MS = 8_000      # ignore trivial kills shorter than this
SLOW_SUNDER_MULTIPLIER = 2.0       # flag mobs whose time-to-5 exceeds this × median


# ---------------------------------------------------------------------------
# Stack timeline helpers
# ---------------------------------------------------------------------------

def _build_stack_timeline(events: list[DebuffEvent]) -> list[tuple[int, int]]:
    """Returns [(time_ms, stack_count)] for each change, sorted by time."""
    result = []
    current = 0
    for evt in sorted(events, key=lambda e: e.time):
        if evt.event_type == "applydebuff":
            current = 1
        elif evt.event_type == "applydebuffstack":
            current = evt.stack if evt.stack > 0 else min(current + 1, SUNDER_MAX_STACKS)
        elif evt.event_type == "refreshdebuff":
            pass  # stack count unchanged; caller uses this event to reset expiry timer
        elif evt.event_type == "removedebuffstack":
            current = evt.stack if evt.stack > 0 else max(0, current - 1)
        elif evt.event_type == "removedebuff":
            current = 0
        result.append((evt.time, current))
    return result


def _stack_at(timeline: list[tuple[int, int]], query_time: int) -> int:
    """Stack count at a specific moment, given a pre-sorted timeline."""
    stack = 0
    for t, count in timeline:
        if t > query_time:
            break
        stack = count
    return stack


def _last_application_time(events: list[DebuffEvent], before: int) -> Optional[int]:
    """Timestamp of the most recent applydebuff/applydebuffstack/refreshdebuff before `before`."""
    last = None
    for evt in sorted(events, key=lambda e: e.time):
        if evt.time >= before:
            break
        if evt.event_type in ("applydebuff", "applydebuffstack", "refreshdebuff"):
            last = evt.time
    return last


def _time_to_five_stacks(events: list[DebuffEvent]) -> Optional[int]:
    """
    Milliseconds from first sunder application to reaching 5 stacks.
    Returns None if 5 stacks were never reached.
    """
    sorted_events = sorted(events, key=lambda e: e.time)
    first_time: Optional[int] = None
    current = 0
    for evt in sorted_events:
        if first_time is None and evt.event_type in ("applydebuff", "applydebuffstack"):
            first_time = evt.time
        if evt.event_type == "applydebuff":
            current = 1
        elif evt.event_type == "applydebuffstack":
            current = evt.stack if evt.stack > 0 else min(current + 1, SUNDER_MAX_STACKS)
        if current == SUNDER_MAX_STACKS:
            return evt.time - first_time if first_time is not None else 0
    return None


def _sunder_fell_off(sunder_events: list[DebuffEvent], fight_end: int) -> bool:
    """
    True if sunder stacks dropped mid-fight (not just at fight-end cleanup).
    A removedebuff/removedebuffstack within 5s of fight end is considered end-of-fight.
    """
    for evt in sunder_events:
        if evt.event_type in ("removedebuff", "removedebuffstack"):
            if fight_end - evt.time > 5_000:
                return True
    return False


# ---------------------------------------------------------------------------
# Wasted-sunder classification
# ---------------------------------------------------------------------------

@dataclass
class SunderCastResult:
    cast: CastEvent
    wasted: bool
    reason: str = ""   # "at 5 stacks" | "expose armor" | ""


def _classify_sunder_casts(
    casts: list[CastEvent],
    sunder_timeline: list[tuple[int, int]],
    sunder_events: list[DebuffEvent],
    ea_timeline: list[tuple[int, int]],
) -> list[SunderCastResult]:
    results = []
    for cast in sorted(casts, key=lambda c: c.time):
        ea_stack = _stack_at(ea_timeline, cast.time)
        if ea_stack > 0:
            results.append(SunderCastResult(cast=cast, wasted=True, reason="expose armor"))
            continue

        current_stacks = _stack_at(sunder_timeline, cast.time)
        if current_stacks < SUNDER_MAX_STACKS:
            results.append(SunderCastResult(cast=cast, wasted=False))
            continue

        # At 5 stacks — check if it's a valid refresh (within last 7s of expiry)
        last_app = _last_application_time(sunder_events, cast.time)
        if last_app is not None:
            time_since_last = cast.time - last_app
            is_valid_refresh = time_since_last >= (SUNDER_DURATION_MS - SUNDER_REFRESH_WINDOW_MS)
        else:
            is_valid_refresh = False

        results.append(SunderCastResult(
            cast=cast,
            wasted=not is_valid_refresh,
            reason="at 5 stacks" if not is_valid_refresh else "",
        ))
    return results


# ---------------------------------------------------------------------------
# Per-target sunder summary
# ---------------------------------------------------------------------------

@dataclass
class TargetSunderSummary:
    target_name: str
    fight_id: int
    fight_name: str
    fight_duration_ms: int
    time_to_five_ms: Optional[int]       # None if never reached 5
    fell_off: bool
    sunder_cast_results: list[SunderCastResult] = field(default_factory=list)
    ea_events: list[DebuffEvent] = field(default_factory=list)

    @property
    def reached_five(self) -> bool:
        return self.time_to_five_ms is not None

    @property
    def has_expose_armor(self) -> bool:
        return bool(self.ea_events)


# ---------------------------------------------------------------------------
# Per-warrior aggregate stats
# ---------------------------------------------------------------------------

@dataclass
class WarriorStats:
    name: str
    is_demo_shout_warrior: bool = False
    total_sunders: int = 0
    wasted_at_five: int = 0
    wasted_expose_armor: int = 0
    rage_waste_casts: int = 0           # BT/HS/Hamstring before 5 sunders
    rage_waste_total_casts: int = 0     # total BT/HS/Hamstring casts on valid targets

    @property
    def total_wasted(self) -> int:
        return self.wasted_at_five + self.wasted_expose_armor

    @property
    def wasted_pct(self) -> float:
        if self.total_sunders == 0:
            return 0.0
        return 100.0 * self.total_wasted / self.total_sunders

    @property
    def rage_waste_pct(self) -> float:
        if self.rage_waste_total_casts == 0:
            return 0.0
        return 100.0 * self.rage_waste_casts / self.rage_waste_total_casts


# ---------------------------------------------------------------------------
# Main analyzer
# ---------------------------------------------------------------------------

class SunderAnalyzer:
    def analyze(
        self,
        raid_report: RaidReport,
        fight_id: int = None,
        player_name: str = None,
        events_to_print: int = 5,
    ) -> None:
        # Determine which fights are in scope
        fights_in_scope = {
            fid: fight for fid, fight in raid_report.fights.items()
            if fight_id is None or fid == fight_id
        }

        # Group debuff events by (fight_id, target, ability_id)
        sunder_by_target: dict[tuple[int, str], list[DebuffEvent]] = {}
        ea_by_target: dict[tuple[int, str], list[DebuffEvent]] = {}
        for evt in raid_report.debuff_events:
            if evt.fight_id not in fights_in_scope:
                continue
            key = (evt.fight_id, evt.target_name)
            if evt.ability_id == SUNDER_ARMOR_ID:
                sunder_by_target.setdefault(key, []).append(evt)
            elif evt.ability_id == EXPOSE_ARMOR_ID:
                ea_by_target.setdefault(key, []).append(evt)

        # Group warrior cast events by (fight_id, caster, ability_id)
        casts_by_fight_target: dict[tuple[int, str, str], list[CastEvent]] = {}
        ds_warriors: set[str] = set()
        for cast in raid_report.warrior_cast_events:
            if cast.fight_id not in fights_in_scope:
                continue
            if cast.ability_id in DEMO_SHOUT_IDS:
                ds_warriors.add(cast.caster_name)
            key = (cast.fight_id, cast.caster_name, cast.target_name)
            casts_by_fight_target.setdefault(key, []).append(cast)

        # Build per-target summaries
        all_targets: list[TargetSunderSummary] = []
        target_keys = set(sunder_by_target.keys()) | {k for k in ea_by_target.keys()}

        for (fid, target) in target_keys:
            fight = fights_in_scope.get(fid)
            if fight is None:
                continue
            duration = fight.end_time - fight.start_time
            if duration < FIGHT_MIN_DURATION_MS:
                continue

            sunder_events = sorted(sunder_by_target.get((fid, target), []), key=lambda e: e.time)
            ea_events = sorted(ea_by_target.get((fid, target), []), key=lambda e: e.time)

            sunder_tl = _build_stack_timeline(sunder_events)
            ea_tl = _build_stack_timeline(ea_events)

            t5 = _time_to_five_stacks(sunder_events)
            # If no 5 sunders but expose armor reached 5, treat as "covered"
            if t5 is None and ea_events:
                ea_t5 = _time_to_five_stacks(ea_events)
                if ea_t5 is not None:
                    t5 = ea_t5  # EA provided the armor reduction

            fell_off = _sunder_fell_off(sunder_events, fight.end_time)

            # Collect sunder casts on this target from each warrior
            sunder_casts_on_target: list[CastEvent] = []
            for (cf, caster, tgt), cast_list in casts_by_fight_target.items():
                if cf == fid and tgt == target:
                    sunder_casts_on_target.extend(
                        c for c in cast_list if c.ability_id == SUNDER_ARMOR_ID
                    )

            cast_results = _classify_sunder_casts(sunder_casts_on_target, sunder_tl, sunder_events, ea_tl)

            all_targets.append(TargetSunderSummary(
                target_name=target,
                fight_id=fid,
                fight_name=fight.name,
                fight_duration_ms=duration,
                time_to_five_ms=t5,
                fell_off=fell_off,
                sunder_cast_results=cast_results,
                ea_events=ea_events,
            ))

        # Build per-warrior aggregate stats
        warrior_stats: dict[str, WarriorStats] = {}

        def _get_warrior(name: str) -> WarriorStats:
            if name not in warrior_stats:
                warrior_stats[name] = WarriorStats(name=name, is_demo_shout_warrior=(name in ds_warriors))
            return warrior_stats[name]

        for summary in all_targets:
            fid = summary.fight_id
            for result in summary.sunder_cast_results:
                w = _get_warrior(result.cast.caster_name)
                w.total_sunders += 1
                if result.wasted:
                    if result.reason == "expose armor":
                        w.wasted_expose_armor += 1
                    else:
                        w.wasted_at_five += 1

            # Rage waste: BT/HS/Hamstring casts on this target while < 5 stacks
            sunder_tl_for_fight = _build_stack_timeline(
                sunder_by_target.get((fid, summary.target_name), [])
            )
            ea_tl_for_fight = _build_stack_timeline(
                ea_by_target.get((fid, summary.target_name), [])
            )
            for (cf, caster, tgt), cast_list in casts_by_fight_target.items():
                if cf != fid or tgt != summary.target_name:
                    continue
                for cast in cast_list:
                    if cast.ability_id not in RAGE_WASTE_IDS:
                        continue
                    w = _get_warrior(caster)
                    w.rage_waste_total_casts += 1
                    sa_stacks = _stack_at(sunder_tl_for_fight, cast.time)
                    ea_stacks = _stack_at(ea_tl_for_fight, cast.time)
                    if sa_stacks < SUNDER_MAX_STACKS and ea_stacks < SUNDER_MAX_STACKS:
                        w.rage_waste_casts += 1

        # Ensure every DS warrior appears even if they cast nothing else
        for name in ds_warriors:
            _get_warrior(name)

        _print_sunder_report(raid_report, all_targets, warrior_stats, fights_in_scope)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def _fmt_ms(ms: int) -> str:
    return f"{ms / 1000:.1f}s"


def _print_sunder_report(
    raid_report: RaidReport,
    all_targets: list[TargetSunderSummary],
    warrior_stats: dict[str, WarriorStats],
    fights_in_scope: dict,
) -> None:
    print(f"\n# Sunder Armor Report — {raid_report.name}\n")

    # Compute median time-to-5 for outlier detection
    times = [t.time_to_five_ms for t in all_targets if t.reached_five and not t.has_expose_armor]
    if times:
        times_sorted = sorted(times)
        median_t5 = times_sorted[len(times_sorted) // 2]
    else:
        median_t5 = None

    # Identify notable targets
    notable: list[TargetSunderSummary] = []
    for t in all_targets:
        if not t.reached_five:
            notable.append(t)
        elif t.fell_off:
            notable.append(t)
        elif median_t5 and t.time_to_five_ms > median_t5 * SLOW_SUNDER_MULTIPLIER:
            notable.append(t)

    # Group notable targets by fight
    notable_by_fight: dict[int, list[TargetSunderSummary]] = {}
    for t in notable:
        notable_by_fight.setdefault(t.fight_id, []).append(t)

    if notable_by_fight:
        print("## Notable Encounters\n")
        for fid, targets in sorted(notable_by_fight.items()):
            fight = fights_in_scope[fid]
            fight_url = f"https://vanilla.warcraftlogs.com/reports/{raid_report.id}?fight={fid}"
            print(f"### [{fight.name}]({fight_url})\n")

            for t in sorted(targets, key=lambda x: x.target_name):
                if not t.reached_five:
                    issue = "**never reached 5 stacks**"
                elif t.fell_off:
                    issue = "**stacks fell off mid-fight**"
                else:
                    issue = f"**slow to 5 stacks** ({_fmt_ms(t.time_to_five_ms)} vs ~{_fmt_ms(median_t5)} typical)"

                ea_note = " *(Expose Armor was present)*" if t.has_expose_armor else ""
                print(f"- **{t.target_name}** — {issue}{ea_note}")

                # Show per-warrior contribution on this target
                if t.sunder_cast_results:
                    by_caster: dict[str, list[SunderCastResult]] = {}
                    for r in t.sunder_cast_results:
                        by_caster.setdefault(r.cast.caster_name, []).append(r)
                    for caster, results in sorted(by_caster.items()):
                        total = len(results)
                        wasted = sum(1 for r in results if r.wasted)
                        ds_label = " `[Demo Shout]`" if caster in {
                            n for n, w in warrior_stats.items() if w.is_demo_shout_warrior
                        } else ""
                        print(f"  - {caster}{ds_label}: {total} sunder(s), {wasted} wasted")
                else:
                    print("  - *No sunder casts recorded on this target*")
                print()
    else:
        print("*No notable sunder issues detected.*\n")

    # Per-warrior summary
    print("---\n")
    print("## Warrior Summary (all fights)\n")

    header = f"{'Warrior':<20} {'Sunders':>8} {'Wasted':>8} {'Waste %':>8} {'Rage Waste':>12} {'RW %':>8}"
    print(header)
    print("-" * len(header))

    for name, w in sorted(warrior_stats.items(), key=lambda kv: kv[1].wasted_pct, reverse=True):
        ds_label = " [DS]" if w.is_demo_shout_warrior else ""
        wasted_detail = ""
        if w.wasted_expose_armor > 0:
            wasted_detail = f" ({w.wasted_expose_armor} vs EA)"
        rw_str = f"{w.rage_waste_casts}/{w.rage_waste_total_casts}" if w.rage_waste_total_casts > 0 else "—"
        rw_pct = f"{w.rage_waste_pct:.1f}%" if w.rage_waste_total_casts > 0 else "—"
        print(
            f"{name + ds_label:<20} {w.total_sunders:>8} {str(w.total_wasted) + wasted_detail:>8} "
            f"{w.wasted_pct:>7.1f}% {rw_str:>12} {rw_pct:>8}"
        )

    print()
