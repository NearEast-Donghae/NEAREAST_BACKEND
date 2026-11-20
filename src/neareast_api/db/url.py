from sqlalchemy import URL


def buildDatabaseUrl(settings):
    return URL.create(
        "postgresql+psycopg2",
        username=settings.dbUser,
        password=settings.dbPassword.get_secret_value(),
        host=settings.dbHost,
        port=settings.dbPort,
        database=settings.dbName,
    )
