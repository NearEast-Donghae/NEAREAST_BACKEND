from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresInsert
from sqlalchemy.dialects.sqlite import insert as sqliteInsert


def requireEntity(session, entityClass, entityId):
    entity = session.get(entityClass, entityId)
    if entity is None:
        raise HTTPException(404, "Resource not found")
    return entity


def requireOwner(session, entityClass, entityId, userId):
    entity = session.scalar(
        select(entityClass).where(
            entityClass.id == entityId,
            entityClass.userId == userId,
        )
    )
    if entity is None:
        raise HTTPException(404, "Resource not found")
    return entity


def insertOnce(session, entityClass, values):
    insert = postgresInsert if session.bind.dialect.name == "postgresql" else sqliteInsert
    session.execute(insert(entityClass).values(**values).on_conflict_do_nothing())


def record(entity, excluded=()):
    return {
        column.name: getattr(entity, column.name)
        for column in entity.__table__.columns
        if column.name not in excluded
    }
