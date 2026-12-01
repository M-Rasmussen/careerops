"""Delete specific Preparing application drafts (development data). Dry run by default. Refuses, deleting nothing, if
any id is missing or not a draft; jobs, saved jobs and submitted applications are never touched. Back up first
(./scripts/backup.sh).

    docker compose exec api python -m scripts.delete_drafts --id <uuid> --id <uuid>
    docker compose exec api python -m scripts.delete_drafts --id <uuid> --id <uuid> --apply

A draft that owns documents needs --documents delete (delete them with it) or --documents keep (keep them in the
document library); without it nothing is deleted.
"""

import argparse
import json
import uuid

from app.db import SessionLocal
from app.services.applications import delete_drafts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--id", dest="ids", type=uuid.UUID, action="append", required=True, help="Draft to delete")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--documents", choices=["delete", "keep"], help="What to do with documents a draft owns")
    args = parser.parse_args()
    with SessionLocal() as session:
        print(json.dumps(delete_drafts(session, args.ids, args.apply, args.documents), indent=2))
    print("Deleted." if args.apply else "Dry run: nothing changed. Re-run with --apply.")


if __name__ == "__main__":
    main()
