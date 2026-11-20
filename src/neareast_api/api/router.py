from fastapi import APIRouter

from neareast_api.modules.agent.controller import router as agentRouter
from neareast_api.modules.auth.controller import router as authRouter
from neareast_api.modules.catalog.controller import router as catalogRouter
from neareast_api.modules.conversations.controller import router as conversationsRouter
from neareast_api.modules.enrichment.controller import router as enrichmentRouter
from neareast_api.modules.library.controller import router as libraryRouter
from neareast_api.modules.planning.controller import router as planningRouter
from neareast_api.modules.plans.controller import router as plansRouter
from neareast_api.modules.preferences.controller import router as preferencesRouter


def buildApiRouter():
    router = APIRouter(prefix="/api/v1")
    for moduleRouter in (
        authRouter,
        catalogRouter,
        preferencesRouter,
        libraryRouter,
        conversationsRouter,
        agentRouter,
        plansRouter,
        enrichmentRouter,
        planningRouter,
    ):
        router.include_router(moduleRouter)
    return router
