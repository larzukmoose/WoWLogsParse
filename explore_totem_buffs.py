"""
Stub script to discover totem buff ability IDs and group compositions.
Usage: python explore_totem_buffs.py <report_id> [fight_id] [--shamans Name1,Name2,...]

Pass --shamans to specify the known shaman names (comma-separated, no spaces around commas).
This shows what buff IDs the shamans themselves receive, revealing GoA/TA IDs.
Also clusters Windfury recipients by timing to show group compositions.
"""

import json
import os
import sys
from collections import defaultdict

import warcraftlogs_client as wlc

CLIENT_JSON_FILE = "WarcraftLogsClient.json"
WINDFURY_ID = 10610
GROUP_WINDOW_MS = 500  # players receiving WF within 500ms of the *first* event in the cluster = same drop


def load_credentials():
    if os.path.exists(CLIENT_JSON_FILE):
        with open(CLIENT_JSON_FILE) as f:
            data = json.load(f)
        return data.get("ClientId", ""), data.get("ClientSecret", "")
    raise SystemExit(f"No {CLIENT_JSON_FILE} found.")


def main():
    if len(sys.argv) < 2:
        print("Usage: python explore_totem_buffs.py <report_id> [fight_id] [--shamans Name1,Name2,...]")
        sys.exit(1)

    report_id = sys.argv[1]
    fight_id_arg = None
    known_shamans = []

    for i, arg in enumerate(sys.argv[2:], 2):
        if arg.startswith("--shamans="):
            known_shamans = [n.strip() for n in arg[len("--shamans="):].split(",")]
        elif arg == "--shamans" and i + 1 < len(sys.argv):
            known_shamans = [n.strip() for n in sys.argv[i + 1].split(",")]
        elif arg.lstrip("-").isdigit():
            fight_id_arg = int(arg)

    client_id, client_secret = load_credentials()
    token = wlc.get_token(client_id, client_secret)

    print(f"Fetching metadata for {report_id}...")
    meta = wlc.fetch_report_metadata(token, report_id)
    report = meta["data"]["reportData"]["report"]

    actors_by_id = {a["id"]: a["name"] for a in report["masterData"]["actors"]}
    actor_id_by_name = {a["name"]: a["id"] for a in report["masterData"]["actors"]}

    fights = report["fights"]
    if fight_id_arg:
        fight = next((f for f in fights if f["id"] == fight_id_arg), None)
        if fight is None:
            print(f"Fight {fight_id_arg} not found. Available fights:")
            for f in fights:
                print(f"  {f['id']:>3}: {f['name']}  ({(f['endTime']-f['startTime'])//1000}s)")
            sys.exit(1)
    else:
        fight = max(fights, key=lambda f: f["endTime"] - f["startTime"])
        print(f"No fight_id given — using longest fight: [{fight['id']}] {fight['name']}")

    fight_id = fight["id"]
    fight_end = fight["endTime"]
    fight_start = fight["startTime"]
    duration_s = (fight_end - fight_start) / 1000

    print(f"Fetching all Buff events for fight {fight_id} ({fight['name']}, {duration_s:.0f}s)...")
    all_buffs = wlc._fetch_paginated(token, report_id, fight_id, 0, fight_end, "Buffs", 250, ability_id=None)
    print(f"  {len(all_buffs)} total buff events fetched.\n")

    # In vanilla WoW logs, buff sourceID = the recipient (not the applier).
    # We use targetID to find who received a buff, and sourceID = targetID.
    # For our purposes: treat sourceID as the player who HAS the buff.

    # --- Section 1: Buffs received BY known shamans ---
    if known_shamans:
        print("=" * 60)
        print("BUFFS RECEIVED BY KNOWN SHAMANS")
        print("(These reveal Grace of Air / Tranquil Air buff IDs)")
        print("=" * 60)

        for shaman in known_shamans:
            actor_id = actor_id_by_name.get(shaman)
            if actor_id is None:
                print(f"\n  {shaman}: NOT FOUND in actor list")
                continue

            shaman_buffs: dict[int, set[str]] = defaultdict(set)
            for evt in all_buffs:
                # targetID is the recipient; in vanilla logs sourceID == targetID for totem auras
                target_id = evt.get("targetID", evt.get("sourceID", 0))
                if target_id == actor_id:
                    aid = evt.get("abilityGameID", 0)
                    shaman_buffs[aid].add(evt.get("type", "?"))

            if not shaman_buffs:
                print(f"\n  {shaman} (actor_id={actor_id}): no buff events found")
                continue

            print(f"\n  {shaman} (actor_id={actor_id}) received these buffs:")
            for aid, types in sorted(shaman_buffs.items()):
                print(f"    ability_id={aid:<8}  types={sorted(types)}")
    else:
        print("(No --shamans specified; skipping per-shaman buff breakdown)")

    # --- Section 2: WF group clustering ---
    print("\n" + "=" * 60)
    print(f"WINDFURY (ID {WINDFURY_ID}) GROUP CLUSTERING")
    print(f"Players receiving WF within {GROUP_WINDOW_MS}ms of each other = same group")
    print("=" * 60)

    # Collect all WF applybuff events: (time, recipient_name)
    wf_applies: list[tuple[int, str]] = []
    for evt in all_buffs:
        if evt.get("abilityGameID") != WINDFURY_ID:
            continue
        if evt.get("type") != "applybuff":
            continue
        recipient_id = evt.get("targetID", evt.get("sourceID", 0))
        name = actors_by_id.get(recipient_id, str(recipient_id))
        wf_applies.append((evt["timestamp"], name))

    wf_applies.sort()

    # Cluster by time: fixed-width window from the *first* event in each cluster.
    # This correctly separates independent shaman drops that are seconds apart,
    # whereas a sliding window would merge them all into one growing cluster.
    groups: list[list[tuple[int, str]]] = []
    for ts, name in wf_applies:
        if groups and ts - groups[-1][0][0] <= GROUP_WINDOW_MS:
            groups[-1].append((ts, name))
        else:
            groups.append([(ts, name)])

    # Merge groups that have heavily overlapping members into "compositions"
    # (same set of players repeatedly receiving WF = one shaman group)
    def frozenset_names(g):
        return frozenset(name for _, name in g)

    composition_counts: dict[frozenset, int] = defaultdict(int)
    for g in groups:
        composition_counts[frozenset_names(g)] += 1

    print(f"\n  {len(wf_applies)} total WF applybuff events, {len(groups)} totem drop events\n")
    print("  Unique group compositions seen (most frequent first):")
    for comp, count in sorted(composition_counts.items(), key=lambda x: -x[1]):
        members = sorted(comp)
        shaman_markers = [f"**{m}**" if m in known_shamans else m for m in members]
        print(f"\n    ({count}x) {', '.join(shaman_markers)}")

    # --- Section 3: Per-ability timing co-occurrence with WF ---
    print("\n" + "=" * 60)
    print("BUFF IDs THAT CO-OCCUR WITH WINDFURY (applied within 2s)")
    print("(GoA/TA should appear here since they drop with the same totem swap)")
    print("=" * 60)

    wf_times = [ts for ts, _ in wf_applies]
    co_occur: dict[int, int] = defaultdict(int)
    for evt in all_buffs:
        if evt.get("type") != "applybuff":
            continue
        aid = evt.get("abilityGameID", 0)
        if aid == WINDFURY_ID:
            continue
        ts = evt["timestamp"]
        if any(abs(ts - wf_ts) <= GROUP_WINDOW_MS for wf_ts in wf_times):
            co_occur[aid] += 1

    if co_occur:
        print()
        for aid, count in sorted(co_occur.items(), key=lambda x: -x[1]):
            print(f"  ability_id={aid:<8}  co-occurring applybuff events={count}")
    else:
        print("  (none found)")

    # --- Section 4: Candidate GoA/TA IDs (non-obvious, not WF) ---
    print("\n" + "=" * 60)
    print("ALL BUFF IDs WITH applybuff+removebuff (candidates for persistent auras)")
    print("=" * 60)
    aura_ids: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for evt in all_buffs:
        aid = evt.get("abilityGameID", 0)
        aura_ids[aid][evt.get("type", "?")] += 1

    print()
    for aid, type_counts in sorted(aura_ids.items(), key=lambda x: -(x[1].get("applybuff", 0))):
        if "applybuff" in type_counts and "removebuff" in type_counts:
            total = sum(type_counts.values())
            print(f"  ability_id={aid:<8}  total={total:<6}  breakdown={dict(type_counts)}")


if __name__ == "__main__":
    main()
