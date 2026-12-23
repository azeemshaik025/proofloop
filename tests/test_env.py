from types import SimpleNamespace

from teruji.kit import Kit


def env(**settings):
    kit = SimpleNamespace(app={"env": settings}, name="teruji-r1", password="secret")
    return dict(x.split("=", 1) for x in Kit._env(kit, "run_1") if x != "-e")


def test_an_app_gets_its_database_as_one_address_or_in_parts():
    address = "://{db_user}:{db_password}@{db_host}:{db_port}/{db_name}"
    found = env(URL="{db_url}", PARTS=f"postgresql{address}", OTHER=f"postgresql+asyncpg{address}", PORT="{db_port}")
    assert found == {
        "URL": "postgresql://app:secret@teruji-r1-db:5432/run_1",
        "PARTS": found["URL"],
        "OTHER": "postgresql+asyncpg://app:secret@teruji-r1-db:5432/run_1",
        "PORT": "5432",
    }


def test_other_settings_stay_as_they_are():
    assert env(DEBUG=False, WORKERS=2, JSON='{"db": "{db}"}') == {
        "DEBUG": "False", "WORKERS": "2", "JSON": '{"db": "{db}"}',
    }  # fmt: skip
