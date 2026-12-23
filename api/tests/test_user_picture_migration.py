from sqlalchemy import create_engine, inspect, text


def test_user_picture_url_migration_is_additive_and_idempotent(tmp_path):
    import brain.migrate as migrate_module

    engine = create_engine(f"sqlite:///{tmp_path / 'legacy-users.db'}")
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE users (id VARCHAR(32) PRIMARY KEY, email VARCHAR(240))")
        )
        connection.execute(
            text("INSERT INTO users (id, email) VALUES ('usr_legacy', 'legacy@example.com')")
        )

    original = migrate_module.engine
    migrate_module.engine = engine
    try:
        assert migrate_module.add_user_picture_url_column() == ["users.picture_url"]
        assert migrate_module.add_user_picture_url_column() == []
    finally:
        migrate_module.engine = original

    columns = {column["name"]: column for column in inspect(engine).get_columns("users")}
    assert columns["picture_url"]["type"].length == 512
    assert columns["picture_url"]["nullable"] is False
    assert columns["picture_url"]["default"] == "''"
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT email, picture_url FROM users WHERE id = 'usr_legacy'")
        ).one()
    assert row == ("legacy@example.com", "")
    engine.dispose()
