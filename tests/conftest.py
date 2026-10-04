import pytest


@pytest.fixture(autouse=True)
def isolated_runs_db(tmp_path, monkeypatch):
    """Tests never write to the real run history."""
    import ui.runs

    monkeypatch.setattr(ui.runs, "RUNS_DB", tmp_path / "runs.sqlite3")
    return ui.runs.RUNS_DB
