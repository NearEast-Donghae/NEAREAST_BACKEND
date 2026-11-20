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
