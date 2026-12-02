"""
Totem uptime analyzer — tracks Windfury, Grace of Air, and Tranquil Air uptime per player.

Key vanilla WoW logging behaviour:
- Totem buff events have sourceID == targetID == the recipient; there is no shaman sourceID.
- Shaman totems are not tracked as NPC pet actors, so petOwner cannot identify them.
- Shamans using mana oil do NOT receive Windfury from their own totems.

Group detection:
- "Likely shamans" = players who receive GoA/TA but NOT Windfury (mana oil prevents WF).
- Shaman groups are identified by clustering GoA/TA applybuff recipients who receive
  the buff within a short window of each other (same totem drop = same group).
"""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

from models import RaidReport, BuffEvent

WINDFURY_BUFF_IDS = {10610}
GRACE_OF_AIR_BUFF_IDS = {25289, 26121}  # 25289 = Rank 3 confirmed; 26121 = possible alt rank
TRANQUIL_AIR_BUFF_IDS = {24932}
GOA_TA_BUFF_IDS = GRACE_OF_AIR_BUFF_IDS | TRANQUIL_AIR_BUFF_IDS
ALL_TOTEM_BUFF_IDS = WINDFURY_BUFF_IDS | GOA_TA_BUFF_IDS

# Two recipients getting GoA within this window = same totem drop = same group
GROUP_CLUSTER_WINDOW_MS = 500  # fixed-width window from first event in each cluster


# ---------------------------------------------------------------------------
# Interval helpers
# ---------------------------------------------------------------------------

def _total_covered_ms(intervals: list[tuple[int, int]]) -> int:
    if not intervals:
        return 0
    merged = sorted(intervals)
    total = 0
    cur_s, cur_e = merged[0]
    for s, e in merged[1:]:
        if s <= cur_e:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    total += cur_e - cur_s
    return total


def _intersection_ms(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> int:
    total = 0
    for a_s, a_e in a:
        for b_s, b_e in b:
            ov_s = max(a_s, b_s)
            ov_e = min(a_e, b_e)
            if ov_e > ov_s:
                total += ov_e - ov_s
    return total


def _build_intervals(events: list[BuffEvent], fight_end: int) -> list[tuple[int, int]]:
    """Convert applybuff/refreshbuff/removebuff events into (start_ms, end_ms) intervals."""
    intervals: list[tuple[int, int]] = []
    open_start: Optional[int] = None
    for evt in sorted(events, key=lambda e: e.time):
        if evt.event_type in ("applybuff", "refreshbuff"):
            if open_start is None:
                open_start = evt.time
        elif evt.event_type == "removebuff":
            if open_start is not None:
                intervals.append((open_start, evt.time))
                open_start = None
    if open_start is not None:
        intervals.append((open_start, fight_end))
    return intervals


# ---------------------------------------------------------------------------
# Per-player uptime record
# ---------------------------------------------------------------------------

@dataclass
class PlayerTotemUptime:
    player_name: str
    fight_id: int
    fight_duration_ms: int
    is_likely_shaman: bool = False
    wf_intervals: list[tuple[int, int]] = field(default_factory=list)
    goa_ta_intervals: list[tuple[int, int]] = field(default_factory=list)

    @property
    def wf_ms(self) -> int:
        return _total_covered_ms(self.wf_intervals)

    @property
    def goa_ta_ms(self) -> int:
        return _total_covered_ms(self.goa_ta_intervals)

    @property
    def twist_ms(self) -> int:
        return _intersection_ms(self.wf_intervals, self.goa_ta_intervals)

    def _pct(self, ms: int) -> float:
        if self.fight_duration_ms <= 0:
            return 0.0
        return 100.0 * ms / self.fight_duration_ms

    @property
    def wf_pct(self) -> float:
        return self._pct(self.wf_ms)

    @property
    def goa_ta_pct(self) -> float:
        return self._pct(self.goa_ta_ms)

    @property
    def twist_pct(self) -> float:
        return self._pct(self.twist_ms)


# ---------------------------------------------------------------------------
# Group clustering by GoA/TA application timing
# ---------------------------------------------------------------------------

def _cluster_groups(
    records: list[PlayerTotemUptime],
    player_events: dict[tuple[int, str, str], list[BuffEvent]],
    fight_id: int,
) -> list[list[str]]:
    """
    Cluster players into shaman groups using GoA/TA applybuff timing.
    GoA/TA is applied far less frequently than WF (once per minute vs every few
    seconds), so each shaman's drops are well-separated in time. Players who
    receive GoA/TA within GROUP_CLUSTER_WINDOW_MS of the same drop share a group.

    Uses union-find: players who appear in the same drop event (or in drops
    that overlap with a common player) end up in the same group.
    """
    goa_applies: list[tuple[int, str]] = []
    for rec in records:
        evts = player_events.get((fight_id, rec.player_name, "goa_ta"), [])
        for evt in evts:
            if evt.event_type == "applybuff":
                goa_applies.append((evt.time, rec.player_name))

    if not goa_applies:
        return []

    goa_applies.sort()

    # Fixed-width window clusters: all applications within 500ms of the first
    # event in a cluster belong to the same totem drop.
    drop_events: list[list[str]] = []
    current_drop: list[tuple[int, str]] = []
    for ts, name in goa_applies:
        if current_drop and ts - current_drop[0][0] <= GROUP_CLUSTER_WINDOW_MS:
            current_drop.append((ts, name))
        else:
            if current_drop:
                drop_events.append([n for _, n in current_drop])
            current_drop = [(ts, name)]
    if current_drop:
        drop_events.append([n for _, n in current_drop])

    # Union-find: merge players who appear in the same drop event
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        if parent.setdefault(x, x) != x:
            parent[x] = find(parent[x])
        return parent[x]

    def union(x: str, y: str):
        parent[find(x)] = find(y)

    for drop in drop_events:
        for i in range(1, len(drop)):
            union(drop[0], drop[i])

    group_map: dict[str, list[str]] = defaultdict(list)
    for player in {n for _, n in goa_applies}:
        group_map[find(player)].append(player)

    return [sorted(members) for members in group_map.values() if members]


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------

class TotemUptimeAnalyzer:
    def analyze(
        self,
        raid_report: RaidReport,
        fight_id: int = None,
        player_name: str = None,
        events_to_print: int = 5,
    ) -> None:
        fights_in_scope = {
            fid: fight for fid, fight in raid_report.fights.items()
            if fight_id is None or fid == fight_id
        }

        if not raid_report.totem_buff_events:
            print("\n*No totem buff events found. Check that WINDFURY_BUFF_IDS, "
                  "GRACE_OF_AIR_BUFF_IDS, and TRANQUIL_AIR_BUFF_IDS in main.py match your logs.*\n")
            return

        # Build per-player per-fight buff event lists
        # Key: (fight_id, player_name, "wf"|"goa_ta")
        player_events: dict[tuple[int, str, str], list[BuffEvent]] = defaultdict(list)

        for evt in raid_report.totem_buff_events:
            if evt.fight_id not in fights_in_scope:
                continue
            if evt.ability_id not in ALL_TOTEM_BUFF_IDS:
                continue
            if player_name and evt.target_name.lower() != player_name.lower():
                continue
            category = "wf" if evt.ability_id in WINDFURY_BUFF_IDS else "goa_ta"
            player_events[(evt.fight_id, evt.target_name, category)].append(evt)

        # Aggregate uptime across all fights for a cross-fight summary
        aggregate: dict[str, dict[str, float]] = defaultdict(
            lambda: {"wf_ms": 0.0, "goa_ta_ms": 0.0, "twist_ms": 0.0, "dur_ms": 0.0}
        )

        _print_header(raid_report)

        for fid in sorted(fights_in_scope.keys()):
            fight = fights_in_scope[fid]
            duration = fight.end_time - fight.start_time

            players_with_wf = {p for (fi, p, c) in player_events if fi == fid and c == "wf"}
            players_with_goa = {p for (fi, p, c) in player_events if fi == fid and c == "goa_ta"}
            all_players = players_with_wf | players_with_goa

            if not all_players:
                continue

            likely_shamans = players_with_goa - players_with_wf

            records: list[PlayerTotemUptime] = []
            for p in sorted(all_players):
                rec = PlayerTotemUptime(
                    player_name=p,
                    fight_id=fid,
                    fight_duration_ms=duration,
                    is_likely_shaman=(p in likely_shamans),
                )
                rec.wf_intervals = _build_intervals(
                    player_events.get((fid, p, "wf"), []), fight.end_time
                )
                rec.goa_ta_intervals = _build_intervals(
                    player_events.get((fid, p, "goa_ta"), []), fight.end_time
                )
                records.append(rec)

                agg = aggregate[p]
                agg["wf_ms"] += rec.wf_ms
                agg["goa_ta_ms"] += rec.goa_ta_ms
                agg["twist_ms"] += rec.twist_ms
                agg["dur_ms"] += duration

            groups = _cluster_groups(records, player_events, fid)
            _print_fight(raid_report, fight, fid, records, groups)

        # Cross-fight aggregate (only if more than one fight)
        if len(fights_in_scope) > 1:
            _print_aggregate(aggregate)


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------

def _print_header(raid_report: RaidReport):
    print(f"\n# Totem Uptime Report — {raid_report.name}\n")
    print("WF = Windfury  |  GoA/TA = Grace of Air or Tranquil Air  |  Twist = both simultaneously\n")


def _row(name: str, wf: float, goa: float, twist: float, label: str = "") -> str:
    tag = f" {label}" if label else ""
    return f"  {name + tag:<24} {wf:>7.1f}%  {goa:>7.1f}%  {twist:>7.1f}%"


def _print_fight(
    raid_report: RaidReport,
    fight,
    fid: int,
    records: list[PlayerTotemUptime],
    groups: list[list[str]],
) -> None:
    fight_url = f"https://vanilla.warcraftlogs.com/reports/{raid_report.id}?fight={fid}"
    duration_s = fight.fight_duration_ms / 1000 if hasattr(fight, 'fight_duration_ms') else (fight.end_time - fight.start_time) / 1000
    print(f"## [{fight.name}]({fight_url}) — {duration_s:.0f}s\n")
    print(f"  {'Player':<24} {'WF':>8}  {'GoA/TA':>8}  {'Twist':>8}")
    print("  " + "-" * 52)

    rec_by_name = {r.player_name: r for r in records}

    if groups:
        # Print group by group (shamans labeled)
        shamans_printed: set[str] = set()
        for group in sorted(groups, key=lambda g: g[0]):
            for name in sorted(group):
                rec = rec_by_name.get(name)
                if rec is None:
                    continue
                label = "[Shaman?]" if rec.is_likely_shaman else ""
                if rec.is_likely_shaman:
                    shamans_printed.add(name)
                print(_row(name, rec.wf_pct, rec.goa_ta_pct, rec.twist_pct, label))
            print()

        # Any players not in a group (received WF only, no GoA/TA clustering)
        ungrouped = [r for r in records if r.player_name not in {n for g in groups for n in g}]
        if ungrouped:
            print("  (no GoA/TA received — WF only)")
            for rec in sorted(ungrouped, key=lambda r: r.player_name):
                print(_row(rec.player_name, rec.wf_pct, rec.goa_ta_pct, rec.twist_pct))
            print()
    else:
        # No GoA/TA clustering possible — print all players flat
        for rec in sorted(records, key=lambda r: r.player_name):
            label = "[Shaman?]" if rec.is_likely_shaman else ""
            print(_row(rec.player_name, rec.wf_pct, rec.goa_ta_pct, rec.twist_pct, label))
        print()

    # Fight average (melee only — exclude likely shamans from twist average)
    melee_recs = [r for r in records if not r.is_likely_shaman]
    if melee_recs:
        avg_wf = sum(r.wf_pct for r in melee_recs) / len(melee_recs)
        avg_goa = sum(r.goa_ta_pct for r in melee_recs) / len(melee_recs)
        avg_twist = sum(r.twist_pct for r in melee_recs) / len(melee_recs)
        print(_row("  MELEE AVERAGE", avg_wf, avg_goa, avg_twist))
    print()


def _print_aggregate(aggregate: dict[str, dict[str, float]]) -> None:
    print("---\n")
    print("## Aggregate — All Fights\n")
    print(f"  {'Player':<24} {'WF':>8}  {'GoA/TA':>8}  {'Twist':>8}")
    print("  " + "-" * 52)
    for name in sorted(aggregate.keys()):
        agg = aggregate[name]
        dur = agg["dur_ms"] or 1
        wf_pct = 100.0 * agg["wf_ms"] / dur
        goa_pct = 100.0 * agg["goa_ta_ms"] / dur
        twist_pct = 100.0 * agg["twist_ms"] / dur
        print(_row(name, wf_pct, goa_pct, twist_pct))
    print()
