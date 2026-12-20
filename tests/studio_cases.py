"""Project-local synthetic fixtures for the Studio contracts."""
from memweave.studio_write import project as studio_scope, scope_id
from sync_cases import add, store
from test_studio_console import API, BASE, secure

SITE = {"Sec-Fetch-Site": "same-origin"}
TOKEN = "X-MemWeave-Studio-Token"


def seed(project, **kw):
    root, path, scope = project
    with store(path) as repo:
        _, saved = add(repo, scope, "build", "Jade marker", **kw)
    return {"slot_key": "build", "memory_id": saved.memory.memory_id, "expected_version": 1,
            "scope": scope_id(studio_scope(root))}


def headers(ui):
    response = ui.get(API + "session", headers=SITE)
    secure(response)
    assert response.status_code == 200 and not response.cookies
    return {**SITE, "Origin": BASE, TOKEN: response.json()["csrf_token"]}


def submit(ui, action, body, status=200):
    response = ui.post(API + "decisions/" + action, headers=headers(ui), json=body)
    secure(response)
    assert response.status_code == status, (response.status_code, response.text)
    return response.json()


def advance(target, reply):
    return dict(target, expected_version=reply["version"], memory_id=reply["memory_id"])
