"""Standalone Redis background worker for Docker Compose / production deployment.

Run with:
    python -m app.worker
"""

from __future__ import annotations

import json
import logging
import time

import redis

from app.config import get_settings
from app.database import init_db
from app.logging_config import configure_logging
from app.services.jobs import execute_report_job

logger = logging.getLogger("analyst.worker")


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    init_db()

    logger.info("Starting worker listening on Redis queue '%s'", settings.job_queue_name)
    client = redis.Redis.from_url(settings.redis_url, decode_responses=True)

    while True:
        try:
            item = client.blpop(settings.job_queue_name, timeout=5)
            if not item:
                continue
            _, raw_payload = item
            payload = json.loads(raw_payload)
            job_type = payload.get("job_type")
            job_id = payload.get("job_id")
            logger.info("Processing job %s (%s)", job_id, job_type)
            if job_type == "generate_report":
                execute_report_job(payload["report_id"], job_id)
            else:
                logger.warning("Unknown job_type: %s", job_type)
        except redis.exceptions.ConnectionError as exc:
            logger.warning("Redis connection lost (%s); retrying in 3s...", exc)
            time.sleep(3)
        except Exception:
            logger.exception("Unhandled worker error")
            time.sleep(1)


if __name__ == "__main__":
    main()
