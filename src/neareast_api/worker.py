import argparse
import time
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from neareast_api.core.config import Settings
from neareast_api.core.database import createDatabaseEngine
from neareast_api.core.llm import AiFailure, OpenAiClient
from neareast_api.core.storage import MediaStorage
from neareast_api.db.ai_entities import AiJob
from neareast_api.db.base import utcNow


def claimJob(session):
    now = utcNow()
    # A lease lets another worker recover a job after a process crash without holding a DB lock during API calls.
    job = session.scalar(
        select(AiJob)
        .where(
            # Chat turns run inside the API process; an interrupted one is retried by the user.
            AiJob.kind != "agent_turn",
            or_(
                AiJob.status == "queued",
                (AiJob.status == "running") & (AiJob.leaseUntil < now),
            ),
        )
        .order_by(AiJob.createdAt)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    if job is None:
        return None
    if job.attempts >= 2:
        job.status, job.errorCode, job.completedAt = "failed", "worker_retry_limit", now
        session.commit()
        return None
    job.status = "running"
    job.attempts += 1
    job.leaseUntil = now + timedelta(minutes=15)
    session.commit()
    return job.id


def processJob(session, job, settings, client=None, storage=None, routes=None):
    from neareast_api.modules.enrichment.service import analyzePhoto
    from neareast_api.modules.planning.service import generateProposal

    client = client or OpenAiClient(settings)
    storage = storage or MediaStorage(settings)
    if job.kind == "photo_metadata":
        return analyzePhoto(session, job, client, storage, settings)
    if job.kind == "travel_plan":
        return generateProposal(session, job, client, settings, routes)
    raise AiFailure("unsupported_job_kind")


def runOnce(engine, settings):
    with Session(engine, expire_on_commit=False) as session:
        jobId = claimJob(session)
    if not jobId:
        return False
    with Session(engine, expire_on_commit=False) as session:
        job = session.get(AiJob, jobId)
        try:
            result = processJob(session, job, settings)
            job.result, job.status, job.errorCode = result, "completed", None
            job.completedAt, job.leaseUntil = utcNow(), None
            session.commit()
        except Exception as exception:
            session.rollback()
            job = session.get(AiJob, jobId)
            if job is not None:
                job.errorCode = (
                    exception.code
                    if isinstance(exception, AiFailure)
                    else "internal_processing_error"
                )
                transient = job.errorCode in {
                    "openai_timeout",
                    "openai_response_or_connection_error",
                    "openai_incomplete_response",
                }
                job.status = "queued" if transient and job.attempts < 2 else "failed"
                job.completedAt, job.leaseUntil = utcNow(), None
                session.commit()
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = Settings.fromEnv()
    engine = createDatabaseEngine(settings)
    try:
        if args.once:
            runOnce(engine, settings)
            return
        while True:
            if not runOnce(engine, settings):
                time.sleep(2)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
