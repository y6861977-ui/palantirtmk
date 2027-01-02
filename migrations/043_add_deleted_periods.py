"""Peewee migrations -- 043_add_deleted_periods.py.

Creates the table that remembers which periods of video were deleted before
their retention ended, and why. Neighboring segments share one row and old rows
are removed, so the table stays small.
"""

import peewee as pw

SQL = pw.SQL


def migrate(migrator, database, fake=False, **kwargs):
    migrator.sql(
        'CREATE TABLE IF NOT EXISTS "deletedperiod" ('
        '"id" INTEGER NOT NULL PRIMARY KEY, '
        '"camera" VARCHAR(20) NOT NULL, '
        '"stream_type" VARCHAR(8) NOT NULL, '
        '"reason" VARCHAR(30) NOT NULL, '
        '"start_time" REAL NOT NULL, '
        '"end_time" REAL NOT NULL, '
        '"deleted_at" REAL NOT NULL)'
    )


def rollback(migrator, database, fake=False, **kwargs):
    migrator.sql('DROP TABLE IF EXISTS "deletedperiod"')
