# Maintenance backlog

Known inconsistencies that were recorded, not fixed. Remove an item when it is resolved.

## Configuration

1. **`MATCHING_*` settings don't reach the API in Docker.** `.env.example` offers `MATCHING_CONCURRENCY`,
   `MATCHING_MAX_ATTEMPTS` and `MATCHING_MAX_ENQUEUE`, and `backend/app/config.py` reads them (and
   `MATCHING_RETRY_BASE_SECONDS`), but `compose.yaml` passes only `MATCHING_WORKER_ENABLED`. Changing the others in
   `.env` has no effect; the defaults apply. Fix: pass them through in `compose.yaml`, or remove them from
   `.env.example`.
2. **Frontend dev proxy default.** `frontend/vite.config.ts` proxies to port 8001 by default, but the API's default port is
   8000. The README sets `API_PROXY_TARGET` explicitly.

## Documentation

3. **Overtaken details in `CLAUDE.md`.** Sections kept as written still describe some behavior a later phase changed:
   "Frontend simplification" mentions the consultation and the earlier Dashboard; "Phase 5" describes the independent
   review, which is off. `CLAUDE.md` states which statement wins. Rewrite each when its area is next changed.
4. **`docs/PROJECT_SPEC.md` is the initial blueprint.** Its phases don't match the later stages, and it lists Excel import,
   incident-monitor integration and CI, which aren't built.
5. **`docs/design/2D7-resume-revisions.md`** still expects a confirmation before a cloud rewrite (since removed), and
   revisions were built differently (`document_drafts.revision_of`).
6. **`docs/development/api.md`** covers only the core endpoints. Decide whether to extend it or rely on the generated
   description (how to print it is described there).

## Public repository

7. **Built-in search geographies cover one region.** `discovery_filters.GEOGRAPHIES` offers New Jersey, the New York City
   area, US-eligible remote and US relocation, and the first three are the default. Making the region configurable
   would make the application more general.
8. **No license file.** Choosing one is a separate, pending decision.

## Security

9. **Reads weren't covered by the cross-site check: fixed (Phase 1A).** Every route now needs the check, reads included; the few
   exceptions are `PUBLIC_PATHS` in `app/main.py`. What it can't stop: `docs/design/application-automation.md`, "Security findings".
   A future extension still needs restricted routes of its own (Phase 2B).

## Planned features (decided, not started)

10. **Application automation**: notification rules, Application Preferences and compensation preferences (its own sprint) are
    recorded in `docs/design/application-automation.md`, "Requirements for production".
