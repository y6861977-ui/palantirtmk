"""Peewee migrations -- 042_add_revoked_tokens.py.

Creates the table of signed-out JWT sessions so that sign-out survives a
restart. Each row is a revoked session id and the epoch after which no token of
that session can be valid; rows are pruned then, so the table stays small.
"""

import peewee as pw

SQL = pw.SQL


def migrate(migrator, database, fake=False, **kwargs):
    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "revokedtoken" ('
        '"sid" VARCHAR(64) NOT NULL PRIMARY KEY, '
        '"expires_at" INTEGER NOT NULL)'
    )


def rollback(migrator, database, fake=False, **kwargs):
    migrator.sql('DROP TABLE IF EXISTS "revokedtoken"')
