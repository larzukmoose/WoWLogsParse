import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

TOKEN_URL = "https://www.warcraftlogs.com/oauth/token"
API_URL = "https://www.warcraftlogs.com/api/v2/client"
CLIENT_JSON_URL = "https://www.warcraftlogs.com/api/clients"

DAMAGE_TAKEN_QUERY_LIMIT = 250
HEALING_EVENT_QUERY_LIMIT = 250
BUFF_EVENT_QUERY_LIMIT = 250


def get_token(client_id: str, client_secret: str) -> str:
    resp = requests.post(
        TOKEN_URL,
        data={"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret},
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


_MAX_RETRIES = 6


def _gql(token: str, query: str) -> dict:
    for attempt in range(_MAX_RETRIES):
        resp = requests.post(
            API_URL,
            headers={"Authorization": f"Bearer {token}"},
            json={"query": query},
        )
        if resp.status_code == 429:
            wait = int(resp.headers.get("Retry-After", 1)) * (2 ** attempt)
            print(f"Rate limited (429), waiting {wait}s before retry {attempt + 1}/{_MAX_RETRIES}...")
            time.sleep(wait)
            continue
        resp.raise_for_status()
        return resp.json()
    resp.raise_for_status()  # re-raise after all retries exhausted


def fetch_report_metadata(token: str, report_id: str) -> dict:
    query = f"""
    {{
      reportData {{
        report(code: "{report_id}") {{
          title
          fights {{
            id
            name
            startTime
            endTime
          }}
          masterData {{
            actors {{
              id
              name
              type
              petOwner
            }}
          }}
        }}
      }}
    }}"""
    return _gql(token, query)


def fetch_ns_casts(token: str, report_id: str, fight_ids: list[int]) -> list[dict]:
    """Fetch Shaman and Druid NS casts in parallel, return combined flat list of raw event dicts."""
    from models import NaturesSwiftnessEvent
    ability_ids = [NaturesSwiftnessEvent.SHAMAN_NS_ABILITY_ID, NaturesSwiftnessEvent.DRUID_NS_ABILITY_ID]
    fight_id_list = ",".join(str(f) for f in fight_ids)

    def _fetch_for_ability(ability_id: int) -> list[dict]:
        query = f"""
        {{
          reportData {{
            report(code: "{report_id}") {{
              events(
                dataType: Casts
                abilityID: {ability_id}
                fightIDs: [{fight_id_list}]
              ) {{
                data
                nextPageTimestamp
              }}
            }}
          }}
        }}"""
        result = _gql(token, query)
        return result["data"]["reportData"]["report"]["events"]["data"]

    all_events = []
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = {executor.submit(_fetch_for_ability, aid): aid for aid in ability_ids}
        for future in as_completed(futures):
            all_events.extend(future.result())
    return all_events


def _fetch_paginated(token: str, report_id: str, fight_id: int, start_time: int, end_time: int, data_type: str, limit: int, ability_id: int = None) -> list[dict]:
    """Generic paginated fetch for any event data type."""
    all_events = []
    next_page_timestamp = 0
    ability_clause = f"abilityID: {ability_id}" if ability_id is not None else ""

    while True:
        query = f"""
        {{
          reportData {{
            report(code: "{report_id}") {{
              events(
                dataType: {data_type}
                fightIDs: [{fight_id}]
                includeResources: true
                startTime: {next_page_timestamp}
                endTime: {end_time}
                limit: {limit}
                {ability_clause}
              ) {{
                data
                nextPageTimestamp
              }}
            }}
          }}
        }}"""
        result = _gql(token, query)
        page = result["data"]["reportData"]["report"]["events"]
        all_events.extend(page["data"])
        next_page_timestamp = page.get("nextPageTimestamp") or 0
        if next_page_timestamp == 0:
            break
    return all_events


def fetch_heals_for_fight(token: str, report_id: str, fight_id: int, start_time: int, end_time: int) -> list[dict]:
    return _fetch_paginated(token, report_id, fight_id, start_time, end_time, "Healing", HEALING_EVENT_QUERY_LIMIT)


def fetch_damage_taken_for_fight(token: str, report_id: str, fight_id: int, start_time: int, end_time: int) -> list[dict]:
    return _fetch_paginated(token, report_id, fight_id, start_time, end_time, "DamageTaken", DAMAGE_TAKEN_QUERY_LIMIT)


def fetch_totem_buffs_for_fight(token: str, report_id: str, fight_id: int, start_time: int, end_time: int, ability_id: int) -> list[dict]:
    return _fetch_paginated(token, report_id, fight_id, start_time, end_time, "Buffs", BUFF_EVENT_QUERY_LIMIT, ability_id=ability_id)


def fetch_debuffs_for_fight(token: str, report_id: str, fight_id: int, start_time: int, end_time: int, ability_id: int) -> list[dict]:
    return _fetch_paginated(token, report_id, fight_id, start_time, end_time, "Debuffs", BUFF_EVENT_QUERY_LIMIT, ability_id=ability_id)


def fetch_casts_for_fight(token: str, report_id: str, fight_id: int, start_time: int, end_time: int, ability_id: int) -> list[dict]:
    return _fetch_paginated(token, report_id, fight_id, start_time, end_time, "Casts", BUFF_EVENT_QUERY_LIMIT, ability_id=ability_id)
