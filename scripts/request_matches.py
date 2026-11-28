"""Request custom matches on aiarena.net via the GraphQL API.

Requires an AI Arena supporter account (Bronze+) for API match requests and
AIARENA_API_TOKEN from https://aiarena.net/profile/token/.

Examples:
    # Check remaining match request quota
    AIARENA_API_TOKEN=... python scripts/request_matches.py --quota

    # Request 3 games vs a specific opponent (rotating across 2026 Season 2 maps)
    AIARENA_API_TOKEN=... python scripts/request_matches.py \
        --opponent Chance --games 3

    # Request 1 game on a specific map vs multiple opponents (preview first)
    AIARENA_API_TOKEN=... python scripts/request_matches.py \
        --opponent Chance MicroMachine --map PylonAIE_v4 --games 2 --dry-run

    # Request 1 game each against 5 active Season 2 Terran bots near 1600-1900 Elo
    AIARENA_API_TOKEN=... python scripts/request_matches.py \
        --ladder --race T --min-elo 1600 --max-elo 1900 --opponents 5 --games 1
"""

import argparse
import base64
import random
import sys
from os import environ

import requests

GRAPHQL_URL = "https://aiarena.net/graphql/"
DEFAULT_BOT_ID = 772  # lishimin (PhoenixBot)
DEFAULT_COMPETITION_ID = 38  # Sc2 AI Arena 2026 Season 2

RACE_ALIASES = {
    "p": "Protoss",
    "protoss": "Protoss",
    "t": "Terran",
    "terran": "Terran",
    "z": "Zerg",
    "zerg": "Zerg",
    "r": "Random",
    "random": "Random",
}

QUOTA_QUERY = """
query Quota {
  viewer {
    requestMatchesLimit
    requestMatchesCountLeft
    user {
      username
      patreonLevel
    }
  }
}
"""

COMPETITION_INFO_QUERY = """
query CompetitionInfo($id: ID!, $after: String) {
  node(id: $id) {
    ... on CompetitionType {
      id
      name
      maps(first: 50) {
        edges {
          node {
            id
            name
          }
        }
      }
      participants(first: 100, after: $after) {
        pageInfo {
          hasNextPage
          endCursor
        }
        edges {
          node {
            active
            elo
            bot {
              id
              name
              playsRace {
                name
              }
            }
          }
        }
      }
    }
  }
}
"""

BOT_SEARCH_QUERY = """
query SearchBots($name: String!) {
  bots(name: $name, first: 25) {
    edges {
      node {
        id
        name
        playsRace {
          name
        }
      }
    }
  }
}
"""

REQUEST_MATCH_MUTATION = """
mutation RequestMatch($input: RequestMatchInput!) {
  requestMatch(input: $input) {
    errors {
      field
      messages
    }
    match {
      id
    }
  }
}
"""


def _global_id(type_name: str, db_id: str | int) -> str:
    return base64.b64encode(f"{type_name}:{db_id}".encode()).decode()


def _decode_db_id(global_id: str) -> str:
    decoded = base64.b64decode(global_id).decode()
    return decoded.split(":", 1)[1] if ":" in decoded else decoded


def gql(session: requests.Session, query: str, variables: dict | None = None) -> dict:
    resp = session.post(
        GRAPHQL_URL,
        json={"query": query, "variables": variables or {}},
        timeout=30,
    )
    if resp.status_code >= 300:
        sys.exit(f"HTTP {resp.status_code}: {resp.text[:500]}")
    payload = resp.json()
    if payload.get("errors"):
        sys.exit(f"GraphQL errors: {payload['errors']}")
    return payload["data"]


def fetch_quota(session: requests.Session) -> dict:
    viewer = gql(session, QUOTA_QUERY).get("viewer")
    if not viewer or not viewer.get("user"):
        sys.exit("Authentication failed — check AIARENA_API_TOKEN")
    return {
        "username": viewer["user"]["username"],
        "patreonLevel": viewer["user"]["patreonLevel"],
        "requestMatchesLimit": viewer["requestMatchesLimit"],
        "requestMatchesCountLeft": viewer["requestMatchesCountLeft"],
    }


def fetch_competition(session: requests.Session, competition_id: int) -> tuple[str, list[dict], list[dict]]:
    comp_gid = _global_id("CompetitionType", competition_id)
    after = None
    comp_name = ""
    maps: list[dict] = []
    participants: list[dict] = []
    while True:
        data = gql(session, COMPETITION_INFO_QUERY, {"id": comp_gid, "after": after})
        comp = data.get("node")
        if not comp:
            sys.exit(f"Competition {competition_id} not found")
        comp_name = comp["name"]
        if not maps:
            maps = [e["node"] for e in comp["maps"]["edges"]]
        part_conn = comp["participants"]
        participants.extend(e["node"] for e in part_conn["edges"])
        if not part_conn["pageInfo"]["hasNextPage"]:
            break
        after = part_conn["pageInfo"]["endCursor"]
    return comp_name, maps, participants


def resolve_opponent(session: requests.Session, ref: str, participants: list[dict]) -> dict:
    if ref.isdigit():
        gid = _global_id("BotType", ref)
        for p in participants:
            if p["bot"]["id"] == gid:
                return {
                    "id": gid,
                    "db_id": ref,
                    "name": p["bot"]["name"],
                    "race": p["bot"]["playsRace"]["name"],
                    "elo": p.get("elo"),
                }
        return {"id": gid, "db_id": ref, "name": f"bot#{ref}", "race": "?", "elo": None}

    lower = ref.lower()
    for p in participants:
        if p["bot"]["name"].lower() == lower:
            return {
                "id": p["bot"]["id"],
                "db_id": _decode_db_id(p["bot"]["id"]),
                "name": p["bot"]["name"],
                "race": p["bot"]["playsRace"]["name"],
                "elo": p.get("elo"),
            }

    edges = gql(session, BOT_SEARCH_QUERY, {"name": ref})["bots"]["edges"]
    exact = [e["node"] for e in edges if e["node"]["name"].lower() == lower]
    matches = exact or [e["node"] for e in edges]
    if not matches:
        sys.exit(f"Opponent not found: {ref}")
    if len(matches) > 1 and not exact:
        names = ", ".join(f"{m['name']} ({_decode_db_id(m['id'])})" for m in matches[:10])
        sys.exit(f"Ambiguous opponent '{ref}'. Matches: {names}")
    m = matches[0]
    return {
        "id": m["id"],
        "db_id": _decode_db_id(m["id"]),
        "name": m["name"],
        "race": m["playsRace"]["name"],
        "elo": None,
    }


def resolve_map(map_ref: str, comp_maps: list[dict]) -> dict:
    if map_ref.isdigit():
        gid = _global_id("MapType", map_ref)
        for m in comp_maps:
            if m["id"] == gid:
                return m
        return {"id": gid, "name": f"map#{map_ref}"}

    lower = map_ref.lower()
    for m in comp_maps:
        if m["name"].lower() == lower:
            return m
    partial = [m for m in comp_maps if lower in m["name"].lower()]
    if len(partial) == 1:
        return partial[0]
    avail = ", ".join(m["name"] for m in comp_maps)
    sys.exit(f"Map '{map_ref}' not found in competition maps ({avail}); pass numeric Map ID if outside pool.")


def pick_ladder_opponents(
    participants: list[dict],
    own_bot_gid: str,
    race: str | None,
    min_elo: int | None,
    max_elo: int | None,
    count: int,
    seed: int | None,
) -> list[dict]:
    race_name = RACE_ALIASES[race.lower()] if race else None
    pool = []
    for p in participants:
        if not p.get("active"):
            continue
        bot = p["bot"]
        if bot["id"] == own_bot_gid:
            continue
        if race_name and bot["playsRace"]["name"] != race_name:
            continue
        elo = p.get("elo")
        if min_elo is not None and (elo is None or elo < min_elo):
            continue
        if max_elo is not None and (elo is None or elo > max_elo):
            continue
        pool.append({
            "id": bot["id"],
            "db_id": _decode_db_id(bot["id"]),
            "name": bot["name"],
            "race": bot["playsRace"]["name"],
            "elo": elo,
        })
    if not pool:
        sys.exit("No active ladder opponents matched the filters.")
    rng = random.Random(seed)
    rng.shuffle(pool)
    return pool[:count]


def main() -> None:
    parser = argparse.ArgumentParser(description="Request custom matches on AI Arena.")
    parser.add_argument("--bot-id", type=int, default=DEFAULT_BOT_ID,
                        help=f"your bot ID (default: {DEFAULT_BOT_ID} / lishimin)")
    parser.add_argument("--competition-id", type=int, default=DEFAULT_COMPETITION_ID,
                        help=f"competition ID for map pool & --ladder opponents (default: {DEFAULT_COMPETITION_ID})")
    parser.add_argument("--quota", action="store_true",
                        help="print remaining match request quota and exit")
    parser.add_argument("--opponent", nargs="+", default=None,
                        help="one or more opponent bot names or numeric IDs")
    parser.add_argument("--ladder", action="store_true",
                        help="pick active opponents from --competition-id")
    parser.add_argument("--opponents", type=int, default=5,
                        help="number of opponents to sample with --ladder (default: 5)")
    parser.add_argument("--race", choices=sorted(RACE_ALIASES), default=None,
                        help="filter --ladder opponents by race (P/T/Z/R)")
    parser.add_argument("--min-elo", type=int, default=None,
                        help="minimum Elo filter for --ladder opponents")
    parser.add_argument("--max-elo", type=int, default=None,
                        help="maximum Elo filter for --ladder opponents")
    parser.add_argument("--games", type=int, default=1,
                        help="matches per opponent (default: 1)")
    parser.add_argument("--map", default=None,
                        help="specific map name or ID (default: rotate across competition maps)")
    parser.add_argument("--map-pool", type=int, default=None,
                        help="use a named AI Arena MapPool ID instead of competition maps")
    parser.add_argument("--seed", type=int, default=None,
                        help="random seed for opponent/map selection")
    parser.add_argument("--dry-run", action="store_true",
                        help="print planned match requests without submitting")
    args = parser.parse_args()

    token = environ.get("AIARENA_API_TOKEN")
    if not token:
        sys.exit("Set AIARENA_API_TOKEN (from https://aiarena.net/profile/token/)")

    session = requests.Session()
    session.headers["Authorization"] = f"Token {token}"

    user = fetch_quota(session)
    left = user["requestMatchesCountLeft"]
    limit = user["requestMatchesLimit"]
    print(f"Account: {user['username']} ({user['patreonLevel']}) — "
          f"{left}/{limit} match requests remaining")

    if args.quota:
        return

    if not args.opponent and not args.ladder:
        sys.exit("Specify --opponent <name|id>... or --ladder (or --quota)")
    if args.games < 1:
        sys.exit("--games must be >= 1")

    comp_name, comp_maps, participants = fetch_competition(session, args.competition_id)
    own_gid = _global_id("BotType", args.bot_id)

    opponents: list[dict] = []
    if args.opponent:
        opponents.extend(resolve_opponent(session, ref, participants) for ref in args.opponent)
    if args.ladder:
        opponents.extend(
            pick_ladder_opponents(
                participants, own_gid, args.race, args.min_elo, args.max_elo, args.opponents, args.seed
            )
        )

    total_games = len(opponents) * args.games
    if total_games > left and not args.dry_run:
        sys.exit(f"Requested {total_games} matches, but only {left} remaining in quota.")

    # Build match request plan
    plan: list[tuple[dict, int, str, dict | None]] = []
    if args.map_pool is not None:
        pool_obj = {"id": _global_id("MapPoolType", args.map_pool), "name": f"MapPool#{args.map_pool}"}
        for opp in opponents:
            plan.append((opp, args.games, "map_pool", pool_obj))
    elif args.map:
        chosen = resolve_map(args.map, comp_maps)
        for opp in opponents:
            plan.append((opp, args.games, "specific_map", chosen))
    else:
        if not comp_maps:
            sys.exit(f"No maps found for {comp_name}")
        rng = random.Random(args.seed)
        shuffled_maps = list(comp_maps)
        rng.shuffle(shuffled_maps)
        idx = 0
        for opp in opponents:
            for _ in range(args.games):
                chosen = shuffled_maps[idx % len(shuffled_maps)]
                idx += 1
                plan.append((opp, 1, "specific_map", chosen))

    mode = "DRY RUN" if args.dry_run else "SUBMITTING"
    print(f"\n[{mode}] {total_games} match(es) for bot {args.bot_id} ({comp_name}):")
    created_ids: list[str] = []

    for opp, count, sel_type, target in plan:
        elo_str = f"Elo {opp['elo']}" if opp["elo"] is not None else "unranked"
        print(f"  vs {opp['name']} ({opp['race']}, {elo_str}, id={opp['db_id']}) "
              f"x{count} on {target['name']}")
        if args.dry_run:
            continue

        inp = {
            "bot1": own_gid,
            "bot2": opp["id"],
            "matchCount": count,
            "mapSelectionType": sel_type,
        }
        if sel_type == "map_pool":
            inp["mapPool"] = target["id"]
        else:
            inp["chosenMap"] = target["id"]

        res = gql(session, REQUEST_MATCH_MUTATION, {"input": inp})["requestMatch"]
        if res.get("errors"):
            sys.exit(f"Request failed: {res['errors']}")
        for m in res.get("match") or []:
            created_ids.append(_decode_db_id(m["id"]))

    if args.dry_run:
        print(f"\nDry run complete ({total_games} matches would use {total_games}/{left} remaining quota).")
        return

    after = fetch_quota(session)
    print(f"\nCreated {len(created_ids)} match(es): {', '.join(created_ids)}")
    print(f"Remaining quota: {after['requestMatchesCountLeft']}/{after['requestMatchesLimit']}")


if __name__ == "__main__":
    main()
