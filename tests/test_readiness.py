from sqlalchemy import text

from neareast_api.api.health import requiredRevisions


def testReadinessFollowsPackagedMigrationHeads(client, app):
    with app.state.databaseEngine.begin() as connection:
        connection.execute(
            text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
        )
        for revision in requiredRevisions():
            connection.execute(
                text("INSERT INTO alembic_version VALUES (:revision)"), {"revision": revision}
            )
    assert client.get("/health/ready").status_code == 200
    with app.state.databaseEngine.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'older_schema'"))
    assert client.get("/health/ready").status_code == 503


def testEveryEndpointCommitsBeforeItsResponseIsSent(app):
    # A commit that runs after the response lets the client's next request read the old state:
    # sign up then log in, or like a photo then reload the list. The check is on the wiring
    # because the test client waits for the whole request and cannot show the race itself.
    from fastapi.routing import APIRoute

    from neareast_api.core.dependencies import getSession

    def sessionScopes(dependant):
        for child in dependant.dependencies:
            if child.call is getSession:
                yield child.scope
            yield from sessionScopes(child)

    def apiRoutes(routes):
        # Included routers are kept nested rather than flattened into the application's routes.
        for route in routes:
            if isinstance(route, APIRoute):
                yield route
            elif hasattr(route, "original_router"):
                yield from apiRoutes(route.original_router.routes)

    checked = 0
    for route in apiRoutes(app.routes):
        scopes = set(sessionScopes(route.dependant))
        assert scopes <= {"function"}, (route.path, scopes)
        checked += bool(scopes)
    assert checked > 40
