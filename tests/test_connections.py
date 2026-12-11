"""G-11: the tests close what they open. `conftest.close_every_pool` closes every pool after each test and fails a
database test that still holds a connection; these tests check that the count it relies on sees a connection."""
import sqlalchemy
from conftest import open_connections


def test_a_connection_left_open_is_seen_and_a_closed_one_is_not(database_url):
    leaky = sqlalchemy.create_engine(database_url, poolclass=sqlalchemy.pool.NullPool)
    held = leaky.connect()
    try:
        assert len(open_connections(database_url)) == 1
    finally:
        held.close()
        leaky.dispose()
    assert open_connections(database_url) == []


def test_a_pool_made_in_a_test_is_closed_after_it(database_url):
    """The pool keeps its connection after `with … connect()`: only the fixture's `dispose` closes it."""
    pool = sqlalchemy.create_engine(database_url)
    with pool.connect() as connection:
        connection.execute(sqlalchemy.text("SELECT 1"))
    assert len(open_connections(database_url)) == 1
