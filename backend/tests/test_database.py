from sqlalchemy import create_engine, inspect, text

from app.models.database import add_missing_columns
from app.models.models import Base


def test_an_older_table_gets_its_missing_column_and_keeps_its_rows():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE sessions (id VARCHAR PRIMARY KEY, status VARCHAR)"))
        conn.execute(text("INSERT INTO sessions VALUES ('old', 'completed')"))
        Base.metadata.create_all(conn)
        add_missing_columns(conn, Base.metadata)
        add_missing_columns(conn, Base.metadata)
        assert "config" in {c["name"] for c in inspect(conn).get_columns("sessions")}
        assert conn.execute(text("SELECT id, status, config FROM sessions")).all() == [("old", "completed", None)]
