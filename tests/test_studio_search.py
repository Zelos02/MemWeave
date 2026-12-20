"""Contracts for the aggregated search, read-only Git comparison and browser resources."""
import json
import re
from importlib.resources import files as resources

import pytest

from memweave.studio_readonly import _id
from memweave.sync_ledger import STATES, entry
from studio_cases import seed, submit
from sync_cases import add, files, linked, lock, project, store, sync  # noqa: F401
from test_studio_console import API, FIRST, NEXT, OTHER, T1, T2, T3, client, get, path, ui  # noqa: F401


def test_search_history_pagination_across_sessions(project):
    root,path,scope = project
    with store(path) as repo:
        _, first = add(repo,scope,"service","Kestrel Alpha")
        other = scope.model_copy(update={"session_id":"review"})
        _, second = add(repo,other,"service","Kestrel Bravo",version=1)
        add(repo,other,"facts","Kestrel Falcon",kind="fact")
        add(repo,other,"facts","Kestrel River",kind="fact",version=1)
        for k in ("tenant_id","user_id","project_id","task_id"):
            add(repo,scope.model_copy(update={k:"foreign"}),"service","Kestrel forbidden")
    before = files(path)
    with client(path,root=root) as app:
        data = get(app,"search",q=" KESTREL ")
        assert "forbidden" not in json.dumps(data) and not data["more"]
        results = data["results"]
        assert len(results) == 7
        assert {x["session_id"] for x in results} == {scope.session_id,"review"}
        assert all(x["source_type"] == "human_confirmed" for x in results)
        for kind, n in (("decisions",1),("memories",2),("turns",4)):
            subset = get(app,"search",q="kestrel",kind=kind)["results"]
            assert len(subset) == n and subset == [x for x in results if x["kind"] == kind]
        paged = [get(app,"search",q="kestrel",offset=i,limit=2) for i in range(0,7,2)]
        assert [p["more"] for p in paged] == [True,True,True,False]
        assert [x for p in paged for x in p["results"]] == results
        for expected in (first.memory,second.memory):
            data = get(app,"search",q="kestrel",as_of=expected.valid_from.isoformat(),kind="decisions")
            item, = data["results"]
            assert item["slot_key"] == "service" and item["version"] == expected.version
            assert item["snippet"] == expected.content and "valid_to" not in item
            history = get(app,"slots/selected/history",slot_id=item["slot_id"],as_of=data["as_of"])
            assert len(history["versions"]) == expected.version
            assert get(app,"turns/"+item["turn_id"],as_of=data["as_of"])["content"] == expected.content
    assert files(path) == before


def test_search_cutoffs_and_literal_query(ui):
    reply = get(ui,"search",q="builds",as_of=T1)
    hits = reply["results"]
    assert len(hits) == 2 and {h["turn_id"] for h in hits} == {FIRST}
    assert all(s not in json.dumps(reply) for s in (NEXT,OTHER,T2,T3,"green","orange","reviewer"))
    assert not get(ui,"search",q="green",as_of=T1)["results"]
    assert not get(ui,"search",q="blue",kind="decisions",as_of=T2)["results"]
    assert not get(ui,"search",q="other-task-text")["results"]
    assert not get(ui,"search",q="' OR 1=1 --")["results"]
    assert not get(ui,"search",q="%")["results"]
    assert get(ui,"search",q="<SCRIPT>",kind="turns")["results"][0]["turn_id"] == NEXT
    assert get(ui,"search",q="build_color",kind="decisions")["results"][0]["slot_id"] == _id("build_color")


@pytest.mark.parametrize("params", [
    {}, {"q":" "}, {"q":"1"*257}, {"q":"a","limit":0}, {"q":"a","offset":-1},
    {"q":"a","offset":"1000000000"}, {"q":"a","limit":101}, {"q":"a","kind":"all'"},
    {"q":"a","as_of":"yesterday"}, {"q":"a","session_id":"review"}, {"q":"a","scope":"??"},
])
def test_search_strict_query(ui,params):
    assert ui.get(API+"search",params=params).status_code == 400


def test_redact_whole_record_before_excerpt(project):
    root,path,scope = project
    private = "sk-"+"r"*32
    with store(path) as repo:
        foreign = scope.model_copy(update={"session_id":"hide."+"internal"})
        add(repo,foreign,"demo."+"internal",private+" "+"x"*600+" Raven visible-tail")
        add(repo,scope,"factmarker","Raven "+"/home/"+"sample-user/notes",kind="fact")
    with client(path,root=root) as app:
        reply = get(app,"search",q="Raven")
        assert len(reply["results"]) == 4 and {x["snippet"] for x in reply["results"]} == {"[redacted]"}
        assert all(x not in json.dumps(reply) for x in (private, "internal","sample-user","visible-tail"))
        assert any(x["slot_key"] == x["session_id"] == "[redacted]" for x in reply["results"])


def test_diff_all_states_are_identical_to_cli(project,capsys):
    root,path,scope = project
    target = seed(project)
    with store(path) as repo:
        for key in ("same","local","conflict","remote-delete"):
            add(repo,scope,key,"original")
        add(repo,scope,"ignored","unconfirmed",source="assistant_checkpoint")
    with client(path,root=root,allow_write=True) as app:
        submit(app,"retract",target)
        p = lock(root,entry("same","original"),entry("remote","new"),entry("conflict","alternate"),
                 entry("remote-delete",None),entry("build","Jade marker"))
        before = files(path),files(p)
        result = get(app,"sync-diff")
        expected = sync(capsys,"diff")
        assert result["present"] and result["available"] and not result["in_sync"] and result["excluded"] == 1
        assert result["slots"] == expected["slots"]
        assert result["counts"] == expected["counts"] == dict.fromkeys(STATES,1)
        assert "Jade marker" not in json.dumps(result)
        at = get(app,"scopes")["timestamps"][-1]
        past = get(app,"sync-diff",as_of=at)
        assert past == dict(present=True, available=False, error="live_project_only")
        assert (files(path),files(p)) == before


def test_absent_unsafe_and_damaged_git_file(project):
    root,path,_ = project
    seed(project)
    before = files(path)
    absent = dict(present=False,available=False)
    with client(path,root=root) as app:
        assert get(app,"sync-diff") == absent
        assert not (root/".memweave").exists()
        outside = root.parent/"external"
        outside.mkdir()
        with linked(outside,root/".memweave"):
            assert not get(app,"sync-diff")["available"]
        p = lock(root,entry("build","Jade marker"))
        with client(path) as direct:
            assert get(direct,"sync-diff") == absent
        assert get(app,"sync-diff")["in_sync"]
        for bad in (p.read_bytes().replace(b"Jade",b"Ruby"),b"{",b"\xff",b"x"*(1024*1024+1)):
            p.write_bytes(bad)
            old = files(p)
            state = get(app,"sync-diff")
            assert state["present"] and not state["available"] and "error" in state
            assert get(app,"decisions")["decisions"][0]["content"] == "Jade marker"
            assert files(p)==old and files(path)==before


def test_console_four_tabs_i18n_and_safe_dom():
    web = resources("memweave").joinpath("web")
    html,css,js = [web.joinpath("console."+ext).read_text("utf8") for ext in ("html","css","js")]
    assert not re.search(r"https?://|(?:src|href)=['\"]//|@import|url\s*\(",html+css+js,re.I)
    assert not re.search(r"innerHTML|outerHTML|document\.write|eval\s*\(|new\s+Function|insertAdjacentHTML|localStorage|sessionStorage|document\.cookie",js)
    assert not re.search(r"\son[a-z]+\s*=|style\s*=",html,re.I)
    assert re.findall(r"<script[^>]*>.*?</script>",html,re.S) == ['<script type="module" src="/assets/console.js"></script>']
    i18n = json.loads(js.split("const I18N = ",1)[1].split(";\n",1)[0])
    assert i18n["zh"].keys()==i18n["en"].keys() and all(all(x.values()) for x in i18n.values())
    assert '["decisions","timeline","doctor","search"]' in js and 'node("mark"' in js
    assert 'document.createTextNode' in js and "task.title" in js and 'id="drawer"' in html
    assert all(f"max-width:{w}px" in css for w in (1000,750,475))
    assert 'slot_id:item.slot_id,as_of:state.time' in js
    assert all("memweave sync "+cmd in js for cmd in ("diff","export --apply","import --apply"))
    assert js.count("access.csrf_token") == 1 and "csrf_token" not in html
