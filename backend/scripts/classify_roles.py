"""Classify stored discovered postings by career-role eligibility (eligible / excluded / unclear) with the current role
preferences. Offline: contacts nothing. Dry run by default; --apply stores the result. Only the role columns change:
postings, preference fit, review state, saved jobs and applications are untouched, and nothing is deleted.
Re-running after --apply changes nothing (idempotent).

    docker compose exec api python -m scripts.classify_roles           # show what would change
    docker compose exec api python -m scripts.classify_roles --apply
"""

import argparse
from collections import Counter

from app.db import SessionLocal
from app.services.discovery import active_generation, reclassify_roles


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--show", type=int, default=0, help="Print up to N changed postings (title and decision)")
    args = parser.parse_args()
    with SessionLocal() as session:
        active = active_generation(session)
        changes = reclassify_roles(session, args.apply)
        for job, _, role in changes[: args.show]:
            print(f"{role.eligibility.upper():8} {role.family or '-':9} | {job.title} | {role.reasons[0]}")
        print("Changes by result:", dict(Counter((r.eligibility, "active" if j.generation == active else "archived")
                                                 for j, _, r in changes)))
        print("Applied." if args.apply else "Dry run: nothing changed. Re-run with --apply.")


if __name__ == "__main__":
    main()
