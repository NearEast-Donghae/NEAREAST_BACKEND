from sqlalchemy import select

from neareast_api.core.llm import AiFailure
from neareast_api.db.ai_entities import AiJob
from neareast_api.worker import runOnce


def testTransientAnalysisFailureRetriesOnlyOnce(app, monkeypatch):
    with app.state.sessionFactory() as session:
        session.add(AiJob(kind="photo_metadata", requestKey="retry-test", input={}))
        session.commit()

    def fail(*args, **kwargs):
        raise AiFailure("openai_timeout")

    monkeypatch.setattr("neareast_api.worker.processJob", fail)
    assert runOnce(app.state.databaseEngine, app.state.settings)
    with app.state.sessionFactory() as session:
        job = session.scalar(select(AiJob).where(AiJob.requestKey == "retry-test"))
        assert job.status == "queued" and job.attempts == 1
    assert runOnce(app.state.databaseEngine, app.state.settings)
    with app.state.sessionFactory() as session:
        job = session.scalar(select(AiJob).where(AiJob.requestKey == "retry-test"))
        assert job.status == "failed" and job.attempts == 2
    assert not runOnce(app.state.databaseEngine, app.state.settings)
