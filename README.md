# WoWLogsParse

A command-line tool that queries the [WarcraftLogs](https://vanilla.warcraftlogs.com) API to identify the most clutch heals in a WoW Classic raid log.

Three analysis modes are available:

| Mode | What it shows |
|---|---|
| `ns` | Most critical **Nature's Swiftness** heals (Shaman & Druid) — ranked by target HP% when the NS-empowered heal landed |
| `clutch` | Most critical direct heals and shields across all healers (Shaman, Priest, Druid) — ranked by target HP% at cast time |
| `unified` | Combined ranked list grouping every response to the same low-HP moment together, showing all casts in chronological order |

---

## Requirements

- Python 3.10 or later
- A [WarcraftLogs API client](https://www.warcraftlogs.com/api/clients) (free)

---

## Setup

**1. Install dependencies**

```bash
pip install -r requirements.txt
```

**2. Create your credentials file**

Create `WarcraftLogsClient.json` in the directory you run the tool from:

```json
{
  "ClientId": "your_client_id_here",
  "ClientSecret": "your_client_secret_here"
}
```

You can get a client ID and secret by registering a client at https://www.warcraftlogs.com/api/clients.

> The credentials file is listed in `.gitignore` and will never be committed.

Alternatively, pass credentials directly on the command line with `--client-id` and `--client-secret`.

---

## Usage

```
python main.py <report_id> [options]
```

| Argument | Description |
|---|---|
| `report_id` | The WarcraftLogs report ID (the code at the end of the report URL) |
| `--analyzer` | `ns` \| `clutch` \| `unified` — which analysis to run (default: `ns`) |
| `--events-to-print` | How many top results to display (default: `5`) |
| `--fight-id` | Restrict analysis to a single boss fight by ID |
| `--player-name` | Only show events involving this player |
| `--include-low-entry` | Include targets who entered the fight already low on health (omitted by default) |
| `--verbose` | Show all events per clutch moment in `unified` mode (default: capped at 5) |
| `--client-id` | WarcraftLogs OAuth client ID (overrides credentials file) |
| `--client-secret` | WarcraftLogs OAuth client secret (overrides credentials file) |

---

## Examples

**Top 5 Nature's Swiftness saves across a full raid:**
```bash
python main.py TawjLt1kM48nxf6c
```

**Top 10 clutch heals from all healers:**
```bash
python main.py TawjLt1kM48nxf6c --analyzer clutch --events-to-print 10
```

**Unified view of the 10 most critical heal moments (NS + direct heals combined):**
```bash
python main.py TawjLt1kM48nxf6c --analyzer unified --events-to-print 10
```

**Filter to one player's NS casts in a specific fight:**
```bash
python main.py TawjLt1kM48nxf6c --analyzer ns --player-name Vayk --fight-id 67
```

---

## Sample output

```
Top 5 Clutch Heal Moments of NAXX 9/7

1: Sol was at 15% during [Sapphiron](https://vanilla.warcraftlogs.com/...), after [hit to 14%](https://vanilla.warcraftlogs.com/...)
    +1.253s  Mochapoka → Power Word: Shield (Rank 10) (target at 15%)
    +2.528s  Vayk → Nature's Swiftness → Healing Wave (Rank 10) (target at 15%)
    +2.685s  Artormon → Nature's Swiftness → Lesser Healing Wave (Rank 6) (target at 59%)

2: Wambleejr was at 13% during [Spirit of Naxxramas](https://vanilla.warcraftlogs.com/...), after [hit to 13%](https://vanilla.warcraftlogs.com/...)
    +.573s  Solidrat → Power Word: Shield (Rank 10) (target at 13%)
    +.711s  Artormon → Chain Heal (Rank 3) (direct) (target at 13%)
    +.81s   Catducky → Nature's Swiftness → Healing Wave (Rank 10) (target at 34%)
```

---

## Supported abilities

**Nature's Swiftness analyzer (`ns`)**
- Shaman Nature's Swiftness + follow-up heal
- Druid Nature's Swiftness + follow-up heal

**Clutch heals / Unified (`clutch`, `unified`)**
- Shaman: Chain Heal (all ranks), Lesser Healing Wave (all ranks), Healing Wave (all ranks)
- Priest: Flash Heal (all ranks), Power Word: Shield (all ranks)
- Druid: Healing Touch (all ranks), Regrowth (all ranks, initial cast only), Swiftmend
