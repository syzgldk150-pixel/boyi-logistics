"""CLI must fail closed, avoid files and release the maintenance lock."""
import fcntl
import os

import pytest

from scripts import history_retention as app


def test_plan_is_default_and_job_excludes_competing_writers(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(app, "HOME", tmp_path)
    job = tmp_path / ".boyi-maintenance/retention"
    job.mkdir(parents=True)
    release = tmp_path / ".boyi-deploy/release.lock"
    release.parent.mkdir()
    release.touch()
    sleeps, modes = [], []
    monkeypatch.setattr(app.time, "sleep", sleeps.append)

    class Connection:
        def close(self):
            pass

    def observe(db, *, apply, guard, **kwargs):
        modes.append(apply)
        with guard(), release.open("rb") as contender:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return {"sample": 1}

    monkeypatch.setattr(app, "_connect", Connection)
    monkeypatch.setattr(app, "run_retention", observe)
    assert app.main([]) == app.main(["--apply"]) == 0
    with release.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert app.main(["--apply"]) == 75 and sleeps == [300, 300]
    handle = os.open(job, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert app.main(["--apply"]) == 75
    finally:
        os.close(handle)
    assert modes == [False, True] and sleeps == [300, 300, 300, 300]
    assert not list(job.iterdir())
    assert capsys.readouterr().out.count('"finished": true') == 2


def test_unexpected_error_is_private_and_not_retried(monkeypatch, capsys):
    calls = []

    def fail(args):
        calls.append(True)
        raise RuntimeError("synthetic private diagnostic")

    monkeypatch.setattr(app, "_execute", fail)
    assert app.main(["--apply"]) == 1 and calls == [True]
    report = capsys.readouterr()
    assert "private" not in report.out + report.err and "failed" in report.out
    for args in (["--max-batches", "0"], ["--restore", "invalid"]):
        with pytest.raises(SystemExit):
            app.main(args)
