"""Sprint goals, and when each ticket source's sprints were last synced"""

from alembic import op

revision = '0005'
down_revision = '0004'


def upgrade() -> None:
    op.execute('ALTER TABLE sprints ADD COLUMN goal VARCHAR')
    op.execute("""
        CREATE TABLE sprint_syncs (
            source VARCHAR NOT NULL PRIMARY KEY,
            synced_at DATETIME NOT NULL
        )
    """)


def downgrade() -> None:
    op.execute('DROP TABLE sprint_syncs')
    op.execute('ALTER TABLE sprints DROP COLUMN goal')
