"""The daily live-resources report: `python -m app.live_report`.

Run by an EventBridge scheduled task. For each partner with a verified sandbox it lists the
versions whose newest successful deployment is an apply (a later successful destroy ends it),
with the resource counts of the last apply, and stores one report row.

It reads only the deployment history in our own database. It makes no AWS call and changes
nothing in any sandbox. It never schedules, proposes or performs a teardown.
"""

import sys
from datetime import UTC, datetime

from lusiform_common import configure_logging, get_logger

from app.config import ApiSettings
from app.data.database import Database
from app.data.sandbox import live_deployments

log = get_logger("live_report")


def run(db: Database) -> int:
    """Write one report per partner. Returns how many were written."""
    with db.system() as system:
        partners = system.jobs.partners_with_verified_sandbox()
    written = 0
    for partner_id in partners:
        with db.system_tenant(partner_id) as repos:
            live = live_deployments(repos.deployments)
            repos.live_reports.add_report(
                {"generated_at": datetime.now(UTC).isoformat(), "live": live, "count": len(live)}
            )
        written += 1
    return written


def main() -> int:
    settings = ApiSettings()
    configure_logging("lusiform-live-report", settings.log_level)
    db = Database.from_settings(settings)
    try:
        log.info("live report written", partners=run(db))
    finally:
        db.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
