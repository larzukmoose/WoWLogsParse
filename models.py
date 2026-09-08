from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class HealEvent:
    time: int
    damage_healed: int
    overheal: int
    caster_name: str
    target_name: str
    heal_name: str
    critical_heal: bool
    hot_tick: bool
    ability_id: int = 0
    is_chain_heal_bounce: Optional[bool] = None  # None = not a chain heal; False = direct target; True = bounce

    @property
    def friendly_name(self) -> str:
        return f"{self.heal_name} (tick)" if self.hot_tick else self.heal_name

    def get_pre_critical_heal_amount(self) -> int:
        if self.critical_heal:
            return (self.damage_healed + self.overheal) // 2
        return self.damage_healed + self.overheal

    def __str__(self) -> str:
        overheal = f" ({self.overheal} overheal)" if self.overheal > 0 else ""
        critical = " (critical)" if self.critical_heal else ""
        return f"{self.caster_name} healed {self.target_name} {self.damage_healed}{overheal}{critical} with {self.friendly_name} at {self.time}"


@dataclass
class HealthPointEvent:
    time: int
    damage: int        # positive = damage taken, negative = healed
    percent: float
    name: str
    actor_id: int

    def set_sub_one_hundred_starting_health(self):
        self.damage = 1
        self.percent = 99

    def __str__(self) -> str:
        direction = "up" if self.damage < 0 else "down"
        return f"{self.time} - {self.name} {self.damage} {direction} to {self.percent}"


@dataclass
class HealTimeline:
    name: str
    events: list[HealEvent] = field(default_factory=list)

    def add_event(self, heal_event: HealEvent):
        # Chain heal bounces land at approximately the same time.
        # Sort within a ~5ms window descending by pre-crit heal amount
        # so the main bounce (highest heal) comes first.
        sorting_chain_heal = False
        for i in range(len(self.events) - 1, -1, -1):
            other = self.events[i]
            if times_approximately_match(other.time, heal_event.time):
                if heal_event.get_pre_critical_heal_amount() < other.get_pre_critical_heal_amount():
                    self.events.insert(i + 1, heal_event)
                    return
                else:
                    sorting_chain_heal = True
            elif sorting_chain_heal:
                self.events.insert(i + 1, heal_event)
                return
            else:
                break
        self.events.append(heal_event)


@dataclass
class HealthPointTimeline:
    name: str
    actor_id: int
    events: list[HealthPointEvent] = field(default_factory=list)

    def __post_init__(self):
        # Assume the player starts at full health at the start of the fight
        self.events.append(HealthPointEvent(time=0, damage=0, percent=100, name=self.name, actor_id=self.actor_id))

    def add_event(self, hpe: HealthPointEvent):
        # If the very first real event is a heal, the player must have started below 100%
        if len(self.events) == 1 and hpe.damage < 0:
            self.events[0].set_sub_one_hundred_starting_health()
        self.events.append(hpe)

    def sort_by_time(self):
        def sort_key(e: HealthPointEvent):
            # Primary: time ascending
            # Secondary for same-time damage taken: higher percent first (sort desc → negate)
            # Secondary for same-time heals: lower percent first
            if e.damage > 0:
                return (e.time, 0, -e.percent)
            elif e.damage < 0:
                return (e.time, 1, e.percent)
            else:
                return (e.time, 2, 0)
        self.events.sort(key=sort_key)


@dataclass
class NaturesSwiftnessEvent:
    SHAMAN_NS_ABILITY_ID = 16188
    DRUID_NS_ABILITY_ID = 17116

    caster_name: str
    time: int
    fight_id: int
    heal_event: Optional[HealEvent] = None
    ns_damage_event: Optional[HealthPointEvent] = None
    ns_hp_event: Optional[HealthPointEvent] = None
    heal_damage_event: Optional[HealthPointEvent] = None
    heal_hp_event: Optional[HealthPointEvent] = None

    @property
    def heal_time(self) -> int:
        return self.heal_event.time if self.heal_event else 0


@dataclass
class SpellCastRecord:
    """Generic record for a direct spell cast on a target, used by clutch-cast analyzers."""
    caster_name: str
    target_name: str
    ability_name: str
    ability_id: int
    time: int
    fight_id: int
    hp_event: Optional[HealthPointEvent] = None      # target's HP just before cast, filled by analyzer
    damage_event: Optional[HealthPointEvent] = None  # last real damage before cast, filled by analyzer


@dataclass
class FightReport:
    id: int
    name: str
    start_time: int
    end_time: int
    hp_timelines: dict[str, HealthPointTimeline] = field(default_factory=dict)
    heal_timelines: dict[str, HealTimeline] = field(default_factory=dict)

    def add_hp_event(self, hpe: HealthPointEvent):
        if hpe.name not in self.hp_timelines:
            self.hp_timelines[hpe.name] = HealthPointTimeline(name=hpe.name, actor_id=hpe.actor_id)
        self.hp_timelines[hpe.name].add_event(hpe)

    def add_heal_event(self, heal: HealEvent):
        if heal.caster_name not in self.heal_timelines:
            self.heal_timelines[heal.caster_name] = HealTimeline(name=heal.caster_name)
        self.heal_timelines[heal.caster_name].add_event(heal)

    def get_hp_timeline(self, name: str) -> Optional[HealthPointTimeline]:
        return self.hp_timelines.get(name)

    def get_heal_timeline(self, name: str) -> Optional[HealTimeline]:
        return self.heal_timelines.get(name)


@dataclass
class RaidReport:
    id: str
    name: str
    fights: dict[int, FightReport] = field(default_factory=dict)
    ns_events: list[NaturesSwiftnessEvent] = field(default_factory=list)
    spell_cast_records: list[SpellCastRecord] = field(default_factory=list)
    actors_by_id: dict[int, str] = field(default_factory=dict)
    abilities_by_id: dict[int, str] = field(default_factory=dict)

    def __post_init__(self):
        self._populate_abilities()

    def add_fight(self, fight: FightReport):
        self.fights[fight.id] = fight

    def get_fight(self, fight_id: int) -> Optional[FightReport]:
        return self.fights.get(fight_id)

    def add_actor(self, actor_id: int, name: str):
        self.actors_by_id[actor_id] = name

    def get_actor(self, actor_id: int) -> str:
        return self.actors_by_id.get(actor_id, str(actor_id))

    def get_ability(self, ability_id: int) -> str:
        return self.abilities_by_id.get(ability_id, str(ability_id))

    def _populate_abilities(self):
        abilities = {
            1064: "Chain Heal (Rank 1)", 10622: "Chain Heal (Rank 2)", 10623: "Chain Heal (Rank 3)",
            8004: "Lesser Healing Wave (Rank 1)", 8008: "Lesser Healing Wave (Rank 2)",
            8010: "Lesser Healing Wave (Rank 3)", 10466: "Lesser Healing Wave (Rank 4)",
            10467: "Lesser Healing Wave (Rank 5)", 10468: "Lesser Healing Wave (Rank 6)",
            331: "Healing Wave (Rank 1)", 332: "Healing Wave (Rank 2)", 547: "Healing Wave (Rank 3)",
            913: "Healing Wave (Rank 4)", 939: "Healing Wave (Rank 5)", 959: "Healing Wave (Rank 6)",
            8005: "Healing Wave (Rank 7)", 10395: "Healing Wave (Rank 8)", 10396: "Healing Wave (Rank 9)",
            25357: "Healing Wave (Rank 10)",
            2061: "Flash Heal (Rank 1)", 9472: "Flash Heal (Rank 2)", 9473: "Flash Heal (Rank 3)",
            9474: "Flash Heal (Rank 4)", 10915: "Flash Heal (Rank 5)", 10916: "Flash Heal (Rank 6)",
            10917: "Flash Heal (Rank 7)",
            17: "Power Word: Shield (Rank 1)", 592: "Power Word: Shield (Rank 2)",
            600: "Power Word: Shield (Rank 3)", 3747: "Power Word: Shield (Rank 4)",
            6065: "Power Word: Shield (Rank 5)", 6066: "Power Word: Shield (Rank 6)",
            10898: "Power Word: Shield (Rank 7)", 10899: "Power Word: Shield (Rank 8)",
            10900: "Power Word: Shield (Rank 9)", 10901: "Power Word: Shield (Rank 10)",
            5185: "Healing Touch (Rank 1)", 5186: "Healing Touch (Rank 2)",
            5187: "Healing Touch (Rank 3)", 5188: "Healing Touch (Rank 4)",
            5189: "Healing Touch (Rank 5)", 5190: "Healing Touch (Rank 6)",
            5191: "Healing Touch (Rank 7)", 5192: "Healing Touch (Rank 8)",
            5193: "Healing Touch (Rank 9)", 5194: "Healing Touch (Rank 10)",
            25297: "Healing Touch (Rank 11)",
            8936: "Regrowth (Rank 1)", 8938: "Regrowth (Rank 2)", 8939: "Regrowth (Rank 3)",
            8940: "Regrowth (Rank 4)", 8941: "Regrowth (Rank 5)", 9750: "Regrowth (Rank 6)",
            9856: "Regrowth (Rank 7)", 9857: "Regrowth (Rank 8)", 9858: "Regrowth (Rank 9)",
            26980: "Regrowth (Rank 10)",
            18562: "Swiftmend",
        }
        self.abilities_by_id.update(abilities)


def times_approximately_match(t1: int, t2: int) -> bool:
    return abs(t1 - t2) < 5


def format_milliseconds(ms: int) -> str:
    seconds = ms / 1000.0
    formatted = f"{seconds:.3f}".rstrip('0').rstrip('.')
    if formatted.startswith('0'):
        formatted = formatted[1:]
    return f"{formatted}s"
