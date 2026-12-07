"""Delete objects from the R2 bucket that no recent commit can reach.

Kept: everything reachable from refs/main and from every c/<sha> younger than --keep-days (a browser
session can be pinned to an older commit). Deleted: the rest of b/, t/ and c/, but only objects older
than --grace-hours (an upload in flight is not yet referenced by any c/ record). refs/ is never touched.
Aborts without deleting when refs/main or any referenced tree is missing.

    python scripts/gc_r2.py [--dry-run] [--keep-days 3] [--grace-hours 24]

Exit 0 = done, 1 = aborted or failed, 2 = no credentials.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r2_s3 import R2Client, load_env_file  # noqa: E402

WORKERS = 16


class Abort(RuntimeError):
    pass


def reachable(client, commits: list[str]) -> set[str]:
    """Object keys (b/..., t/...) reachable from the c/ records of the given commits."""
    keep: set[str] = set()
    seen_trees: set[str] = set()
    for sha in commits:
        raw = client.get_object(f"c/{sha}")
        if raw is None:
            raise Abort(f"c/{sha} is missing")
        stack = [json.loads(raw)["tree"]]
        while stack:
            tid = stack.pop()
            if tid in seen_trees:
                continue
            seen_trees.add(tid)
            keep.add(f"t/{tid}")
            body = client.get_object(f"t/{tid}")
            if body is None:
                raise Abort(f"t/{tid} is missing (referenced by c/{sha})")
            for kind, oid in json.loads(body).values():
                if kind == "tree":
                    stack.append(oid)
                else:
                    keep.add(f"b/{oid}")
    return keep


def collect(client, keep_days: float, grace_hours: float, now: datetime | None = None, log=print) -> list[str]:
    now = now or datetime.now(timezone.utc)
    ref = client.get_object("refs/main")
    if ref is None:
        raise Abort("refs/main is missing: refusing to delete anything")
    head = json.loads(ref)["sha"]
    young = now - timedelta(days=keep_days)
    commits = {head}
    old_commits = []
    for key, modified, _ in client.list_objects("c/"):
        sha = key[2:]
        (commits.add(sha) if modified >= young else old_commits.append(key))
    keep = reachable(client, sorted(commits))
    grace = now - timedelta(hours=grace_hours)
    doomed = [key for key in old_commits if key != f"c/{head}"]
    for prefix in ("b/", "t/"):
        for key, modified, _ in client.list_objects(prefix):
            if key not in keep and modified < grace:
                doomed.append(key)
    log(f"keeping {len(commits)} commits and {len(keep)} objects; {len(doomed)} to delete")
    return doomed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--keep-days", type=float, default=3)
    ap.add_argument("--grace-hours", type=float, default=24)
    ap.add_argument("--env-file")
    args = ap.parse_args(argv)
    if args.env_file:
        load_env_file(args.env_file)
    client = R2Client.from_env()
    if client is None:
        print("R2_ACCOUNT_ID, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are required", file=sys.stderr)
        return 2
    try:
        doomed = collect(client, args.keep_days, args.grace_hours)
    except Abort as e:
        print(f"abort: {e}", file=sys.stderr)
        return 1
    if args.dry_run:
        return 0
    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(client.delete_object, doomed))
    print(f"deleted {len(doomed)} objects")
    return 0


if __name__ == "__main__":
    sys.exit(main())
