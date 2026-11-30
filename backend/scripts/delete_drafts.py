"""Delete specific Preparing application drafts (development data). Dry run by default. Refuses, deleting nothing, if
any id is missing or not a draft; jobs, saved jobs and submitted applications are never touched. Back up first
(./scripts/backup.sh).

    docker compose exec api python -m scripts.delete_drafts --id <uuid> --id <uuid>
    docker compose exec api python -m scripts.delete_drafts --id <uuid> --id <uuid> --apply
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
    args = parser.parse_args()
    with SessionLocal() as session:
        print(json.dumps(delete_drafts(session, args.ids, args.apply), indent=2))
    print("Deleted." if args.apply else "Dry run: nothing changed. Re-run with --apply.")


if __name__ == "__main__":
    main()
