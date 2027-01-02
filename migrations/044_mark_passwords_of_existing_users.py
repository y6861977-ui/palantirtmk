"""Peewee migrations -- 044_mark_passwords_of_existing_users.py.

An administrator without a password change time has to change the password
before anything else works. Only a password that Frigate generated from now on
may look like that. Everybody who was there before the rule has no time either
when the password is older than migration 032, so without this an update would
lock people and programs out of a system that works.

The time is in the past: a session from before it would be refused.
"""

import peewee as pw

SQL = pw.SQL


def migrate(migrator, database, fake=False, **kwargs):
    # without a password hash the next start with auth on generates a password
    migrator.sql(
        """
        UPDATE user SET password_changed_at = '2000-01-01 00:00:00'
        WHERE password_changed_at IS NULL AND password_hash != ''
        """
    )


def rollback(migrator, database, fake=False, **kwargs):
    pass
