"""Real CLI and Studio must agree on the current decision and its withdrawal."""
import json

from memweave.sync_files import LOCK
from memweave.sync_ledger import entry
from studio_cases import advance, seed, submit
from sync_cases import files, project, run  # noqa: F401
from test_studio_console import client, get


def test_studio_roundtrip_to_git_cli(project):
    root,path,_ = project
    target = seed(project)
    with client(path,root=root,allow_write=True) as app:
        result = submit(app,"update",dict(target,content="Ruby marker"))
        for n in range(2):
            record = json.loads(run("sync","export","--apply","--json"))
            assert record["status"] == "exported"
            p = root / LOCK
            assert json.loads(p.read_bytes())["decisions"] == [entry("build",None if n else "Ruby marker")]
            before = files(path),files(p)
            assert get(app,"sync-diff")["in_sync"]
            assert json.loads(run("sync","diff","--json"))["counts"]["in_sync"] == 1
            assert json.loads(run("sync","import","--apply","--json"))["written"] == 0
            assert before == (files(path),files(p))
            if not n:
                assert submit(app,"retract",advance(target,result))["version"] == 3
                assert get(app,"sync-diff")["slots"]["retracted_in_local"] == ["build"]
        assert b"marker" not in p.read_bytes()
