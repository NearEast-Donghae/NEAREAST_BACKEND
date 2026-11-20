from sqlalchemy import create_engine

from neareast_api.db.url import buildDatabaseUrl


def createDatabaseEngine(settings):
    if not settings.dbPassword.get_secret_value():
        raise ValueError("NEAREAST_DB_PASSWORD is required")
    connectArgs = {
        "connect_timeout": 5,
        "sslmode": settings.dbSslMode,
        "options": "-c statement_timeout=15000",
    }
    if settings.dbSslRootCert:
        connectArgs["sslrootcert"] = settings.dbSslRootCert
    return create_engine(
        buildDatabaseUrl(settings),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_timeout=10,
        pool_recycle=900,
        connect_args=connectArgs,
    )
