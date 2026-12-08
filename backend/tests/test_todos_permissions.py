"""Todos with more than one person: who sees and changes what, the hierarchy rule, transfer and
deactivation, record links, reset, the published API, the Whisk tools and the HTTP surface."""

import re

import pytest

from backend.apps.todos import api as todos_api, service
from backend.apps.todos.models import Area, Item, Project
from backend.core import clock, db as core_db, entities, registry
from backend.core.agent import execute, registry as tools
from backend.core.agent.spec import calling_client
from backend.core.errors import Forbidden, Invalid, NotFound
from backend.core.reports import registry as reports

API = "/api/todos"


def titles(rows):
    return [r["title"] for r in rows]


def _person() -> int:
    now = clock.now_iso()
    with core_db.transaction() as conn:
        return core_db.insert_in(
            conn, "INSERT INTO core_people (name, created_at, updated_at) VALUES ('Ada', ?, ?)", (now, now)
        )


@pytest.fixture
def two(app, make_user):
    return make_user(), make_user()


# ── Private, team, admin ──────────────────────────────────────────────────────


def test_a_private_todo_is_invisible_to_another_member_on_every_surface(login_as):
    owner, other = login_as("member"), login_as("member")
    person = _person()
    link = {"entity_type": "core.person", "entity_id": person}
    secret = owner.post(
        f"{API}/items", json={"title": "Secret plan", "context": "@hush", "tags": ["hidden"], **link}
    ).json()
    shared = owner.post(f"{API}/items", json={"title": "Shared", "visibility": "team", **link}).json()
    owner.post("/api/core/timeline", json={"entity_type": "todos.item", "entity_id": secret["id"], "body": "hush"})
    url, note = f"{API}/items/{secret['id']}", {"entity_type": "todos.item", "entity_id": secret["id"]}

    assert titles(owner.get(f"{API}/items").json()) == ["Secret plan", "Shared"]
    assert titles(other.get(f"{API}/items").json()) == ["Shared"]
    assert other.get(f"{API}/items", params={"search": "secret"}).json() == []
    assert other.get(url).status_code == 404
    assert other.patch(url, json={"title": "Mine"}).status_code == 404
    assert other.post(f"{url}/complete").status_code == 404
    assert other.delete(url).status_code == 404
    bulk = other.post(f"{API}/items/bulk", json={"ids": [secret["id"]], "fields": {"star": True}}).json()
    assert bulk == {"updated": [], "not_found": [secret["id"]]}
    assert titles(other.get(f"{API}/for/core.person/{person}").json()) == ["Shared"]
    assert titles(owner.get(f"{API}/for/core.person/{person}").json()) == ["Secret plan", "Shared"]
    assert other.get("/api/core/timeline", params=note).status_code == 404
    assert other.post("/api/core/timeline", json={**note, "body": "hi"}).status_code == 404
    feed = other.get(f"{API}/changes").json()
    assert [t["id"] for t in feed["items"]] == [shared["id"]] and feed["removed"]["items"] == []
    f = other.get(f"{API}/filters").json()
    assert (f["contexts"], f["tags"], f["status_counts"]["inbox"]) == ([], [], 1)
    assert other.get(f"{API}/badge").json() == {"count": 1, "label": "Inbox"}
    assert owner.get(f"{API}/badge").json() == {"count": 2, "label": "Inbox"}
    assert other.get(f"{API}/review").json()["inbox"]["count"] == 1
    conn = core_db.get_conn()
    assert entities.titles_for(other.principal, conn, "todos.item", [secret["id"], shared["id"]]) == {
        shared["id"]: "Shared"
    }
    report = reports.get("todos.open_team_by_assignee")
    assert report.run({}, other.principal) == (["assignee", "open"], [["Unassigned", 1]])
    assert titles(tools.get("todos_list").handler(other.principal, {})["todos"]) == ["Shared"]
    with pytest.raises(NotFound):
        todos_api.complete(other.principal.id, secret["id"])
    # Nor can it be used as a link target by someone who cannot read it.
    assert (
        other.post(
            f"{API}/items", json={"title": "x", "entity_type": "todos.item", "entity_id": secret["id"]}
        ).status_code
        == 422
    )
    assert owner.get(url).json()["title"] == "Secret plan"


@pytest.mark.parametrize("kind,create", [("project", service.create_project), ("area", service.create_area)])
def test_container_authorization_follows_visibility(two, kind, create):
    owner, other = two
    private = create(owner, "My work", visibility="private")["id"]
    team = create(owner, "Shared work", visibility="team")["id"]
    conn = core_db.get_conn()
    for action in ("read", "write"):
        with pytest.raises(NotFound):
            entities.authorize(other, conn, f"todos.{kind}", private, action)
        entities.authorize(owner, conn, f"todos.{kind}", private, action)
        for member in (owner, other):
            entities.authorize(member, conn, f"todos.{kind}", team, action)


@pytest.mark.parametrize("kind", ["project", "area"])
def test_container_edits_write_change_history_without_record_services(login_as, kind):
    member = login_as("member")
    path = f"{API}/{kind}s"
    row_id = member.post(path, json={"name": "Spring menu"}).json()["id"]
    assert member.patch(f"{path}/{row_id}", json={"name": "Summer menu"}).status_code == 200
    target = (f"todos.{kind}", row_id)
    assert core_db.rows("SELECT field FROM core_change_log WHERE entity = ? AND entity_id = ?", target) == [
        {"field": "name"}
    ]
    assert core_db.rows("SELECT id FROM core_timeline WHERE entity_type = ? AND entity_id = ?", target) == []
    note = {"entity_type": target[0], "entity_id": row_id, "body": "Shopping list"}
    assert member.post("/api/core/timeline", json=note).status_code == 404
    assert entities.get(target[0]).record_services is False


def test_a_team_todo_is_every_members_to_edit_complete_and_reassign(login_as):
    a, b = login_as("member"), login_as("member")
    url = f"{API}/items/{a.post(f'{API}/items', json={'title': 'Restock', 'visibility': 'team'}).json()['id']}"
    edited = b.patch(url, json={"title": "Restock cups", "assignee_user_id": b.user["id"]}).json()
    assert (edited["title"], edited["assignee_name"]) == ("Restock cups", b.user["name"])
    assert b.patch(url, json={"assignee_user_id": a.user["id"]}).json()["assignee_user_id"] == a.user["id"]
    assert b.patch(url, json={"assignee_user_id": 999}).status_code == 422
    assert b.patch(url, json={"visibility": "private"}).status_code == 403  # the owner's call
    assert b.patch(url, json={"owner_user_id": b.user["id"]}).status_code == 403  # the owner's or an admin's
    assert b.delete(url).status_code == 403
    assert b.post(f"{url}/complete").json()["status"] == "done"
    assert a.get(url).json()["title"] == "Restock cups"
    timeline = a.get(
        "/api/core/timeline", params={"entity_type": "todos.item", "entity_id": int(url.rsplit("/", 1)[1])}
    ).json()
    assert {e["author"]["id"] for e in timeline} == {b.user["id"]}
    # The owner may take it private once it is assigned to nobody else.
    b.patch(url, json={"assignee_user_id": b.user["id"]})
    assert a.patch(url, json={"visibility": "private"}).status_code == 422
    assert a.patch(url, json={"visibility": "private", "assignee_user_id": None}).json()["visibility"] == "private"
    assert b.get(url).status_code == 404


def test_admins_see_team_todos_and_their_own_never_anothers_private(login_as):
    admin, member = login_as("admin"), login_as("member")
    mine = member.post(f"{API}/items", json={"title": "Member's secret"}).json()
    team = member.post(f"{API}/items", json={"title": "Team", "visibility": "team"}).json()
    admin.post(f"{API}/items", json={"title": "Admin's own"})
    assert titles(admin.get(f"{API}/items").json()) == ["Team", "Admin's own"]
    assert admin.get(f"{API}/items/{mine['id']}").status_code == 404
    assert admin.get(f"{API}/changes").json()["items"][0]["id"] == team["id"]
    # An admin may make a private todo for someone else, and cannot read it afterwards.
    made = admin.post(f"{API}/items", json={"title": "For you", "owner_user_id": member.user["id"]}).json()
    assert (made["owner_user_id"], made["visibility"]) == (member.user["id"], "private")
    assert admin.get(f"{API}/items/{made['id']}").status_code == 404
    assert member.get(f"{API}/items/{made['id']}").status_code == 200
    # A member may not; a team todo owned by someone else is fine.
    assert member.post(f"{API}/items", json={"title": "x", "owner_user_id": admin.user["id"]}).status_code == 403
    assert (
        member.post(
            f"{API}/items", json={"title": "x", "owner_user_id": admin.user["id"], "visibility": "team"}
        ).status_code
        == 200
    )
    # An admin may give a team todo away, and delete one.
    assert (
        admin.patch(f"{API}/items/{team['id']}", json={"owner_user_id": admin.user["id"]}).json()["owner_user_id"]
        == admin.user["id"]
    )
    assert admin.delete(f"{API}/items/{team['id']}").json() == {"deleted": team["id"]}


def test_private_assignees_and_owners_are_people(two):
    a, b = two
    with pytest.raises(Invalid, match="private todo can only be assigned to its owner"):
        service.create_item(a, "x", assignee_user_id=b.id)
    assert service.create_item(a, "x", assignee_user_id=a.id)["assignee_user_id"] == a.id
    with pytest.raises(Invalid, match="owner_user_id: no such active user"):
        service.create_item(a, "x", visibility="team", owner_user_id=999)
    with pytest.raises(Invalid, match="assignee_user_id: no such active user"):
        service.create_item(a, "x", visibility="team", assignee_user_id=999)
    assert service.create_item(a, "x", visibility="team", assignee_user_id=0)["assignee_user_id"] is None  # 0 clears


# ── The hierarchy rule ────────────────────────────────────────────────────────


def test_the_hierarchy_rule_on_create(two):
    a, b = two
    team_area, a_area = service.create_area(a, "Ops", visibility="team"), service.create_area(a, "Mine")
    team_project, a_project = service.create_project(a, "Shop", visibility="team"), service.create_project(a, "Quiet")
    with pytest.raises(Invalid, match="A team todo can only sit in a team project"):
        service.create_item(a, "x", visibility="team", project_id=a_project["id"])
    with pytest.raises(Invalid, match="A team todo can only sit in a team area"):
        service.create_item(a, "x", visibility="team", area_id=a_area["id"])
    with pytest.raises(Invalid, match="project_id: no such project"):  # b cannot see it at all
        service.create_item(b, "x", project_id=a_project["id"])
    with pytest.raises(Invalid, match="A team project can only sit in a team area"):
        service.create_project(a, "x", visibility="team", area_id=a_area["id"])
    with pytest.raises(Invalid, match="area_id: no such area"):
        service.create_project(b, "x", area_id=a_area["id"])
    assert service.create_item(a, "own private project", project_id=a_project["id"])["project_name"] == "Quiet"
    assert service.create_item(b, "private in a team project", project_id=team_project["id"])["project_name"] == "Shop"
    assert service.create_project(b, "private in a team area", area_id=team_area["id"])["area_name"] == "Ops"
    assert service.create_project(a, "private in own area", area_id=a_area["id"])["area_name"] == "Mine"


def test_the_hierarchy_rule_on_move_reassign_and_visibility_change(two):
    a, b = two
    a_area = service.create_area(a, "Mine")
    team_project, a_project = service.create_project(a, "Shop", visibility="team"), service.create_project(a, "Quiet")
    shared = service.create_item(b, "shared", visibility="team")
    # Move: a team todo into a private project.
    with pytest.raises(Invalid, match="A team todo can only sit in a team project"):
        service.update_item(a, shared["id"], {"project_id": a_project["id"]})
    assert service.update_item(a, shared["id"], {"project_id": team_project["id"]})["project_id"] == team_project["id"]
    # Visibility change of the child: a private todo in a private project cannot go team.
    quiet = service.create_item(a, "quiet", project_id=a_project["id"])
    with pytest.raises(Invalid, match="A team todo can only sit in a team project"):
        service.update_item(a, quiet["id"], {"visibility": "team"})
    # Reassign (a new owner): it would sit in someone else's private project.
    with pytest.raises(
        Invalid, match="private todo can only sit in a team project or one of its owner's private projects"
    ):
        service.update_item(a, quiet["id"], {"owner_user_id": b.id})
    moved = service.update_item(a, quiet["id"], {"owner_user_id": b.id, "project_id": None})
    assert moved["owner_user_id"] == b.id
    with pytest.raises(NotFound):
        service.get_item(a, quiet["id"])
    # Visibility change of the parent: a project cannot go private holding team or someone else's todos.
    with pytest.raises(Invalid, match="holds team or someone else's todos"):
        service.update_container(a, "project", team_project["id"], {"visibility": "private"})
    service.update_item(a, shared["id"], {"project_id": None})
    service.create_item(b, "b's own, in the team project", project_id=team_project["id"])
    with pytest.raises(Invalid, match="holds team or someone else's todos"):
        service.update_container(a, "project", team_project["id"], {"visibility": "private"})
    lone = service.create_project(a, "Lone", visibility="team")
    service.create_item(a, "a's own", project_id=lone["id"])
    assert service.update_container(a, "project", lone["id"], {"visibility": "private"})["visibility"] == "private"
    # …nor change hands holding the old owner's todos, nor sit in the old owner's area afterwards.
    with pytest.raises(Invalid, match="holds team or someone else's todos"):
        service.update_container(a, "project", lone["id"], {"owner_user_id": b.id})
    # An area likewise, and a team project cannot move into a private area.
    team_area = service.create_area(a, "Ops", visibility="team")
    service.update_container(a, "project", team_project["id"], {"area_id": team_area["id"]})
    with pytest.raises(Invalid, match="holds team or someone else's projects or todos"):
        service.update_container(a, "area", team_area["id"], {"visibility": "private"})
    with pytest.raises(Invalid, match="A team project can only sit in a team area"):
        service.update_container(a, "project", team_project["id"], {"area_id": a_area["id"]})
    # Only the owner takes a team row private.
    with pytest.raises(Forbidden):
        service.update_container(b, "area", team_area["id"], {"visibility": "private"})


def test_a_repeating_team_todo_comes_back_with_its_visibility_and_assignee(two):
    a, b = two
    t = service.create_item(
        a, "Count the till", visibility="team", assignee_user_id=b.id, repeat="daily", status="next_action"
    )
    service.complete(b, t["id"])
    [nxt] = service.list_items(a, status="next_action")
    assert (nxt["visibility"], nxt["assignee_user_id"], nxt["owner_user_id"]) == ("team", b.id, a.id)
    service.complete(a, service.create_item(a, "Stretch", repeat="daily", status="next_action")["id"])
    assert titles(service.list_items(a, status="next_action", visibility="private")) == ["Stretch"]
    assert service.list_items(b, search="Stretch") == []


# ── Work, Today and the badge ─────────────────────────────────────────────────


def test_badge_and_today_count_the_users_work(two, freeze):
    freeze("2026-08-08T12:00:00Z")
    a, b = two
    for user, title, fields in [
        (a, "my private inbox", {}),
        (a, "my private next", {"status": "next_action", "star": True}),
        (b, "team, unassigned", {"visibility": "team", "star": True}),
        (b, "team, mine", {"visibility": "team", "assignee_user_id": a.id, "due_date": "2026-08-08"}),
        (a, "team, theirs", {"visibility": "team", "assignee_user_id": b.id, "star": True}),
        (a, "deferred", {"revisit_on": "2026-08-09"}),
        (b, "b's private inbox", {"star": True}),
    ]:  # fmt: skip
        service.create_item(user, title, **fields)
    assert service.badge(a) == {"count": 3, "label": "Inbox"}  # private inbox, team unassigned, team mine
    assert service.badge(b) == {"count": 3, "label": "Inbox"}  # team unassigned, team theirs, b's private
    assert titles(service.today_view(a)) == ["team, mine", "my private next", "team, unassigned"]
    assert titles(service.list_items(a, mine=True)) == [
        "my private inbox",
        "my private next",
        "team, unassigned",
        "team, mine",
    ]
    assert titles(service.list_items(a, assignee_user_id=b.id)) == ["team, theirs"]


# ── Deactivation and transfer ─────────────────────────────────────────────────


def test_deactivation_hides_private_todos_until_an_admin_transfers_them(login_as):
    admin, leaver, heir = login_as("admin"), login_as("member"), login_as("member")
    lid, hid = leaver.user["id"], heir.user["id"]
    area = leaver.post(f"{API}/areas", json={"name": "Clients"}).json()
    project = leaver.post(f"{API}/projects", json={"name": "Follow-ups", "area_id": area["id"]}).json()
    secret = leaver.post(
        f"{API}/items", json={"title": "Call the supplier", "project_id": project["id"], "assignee_user_id": lid}
    ).json()
    shared = leaver.post(f"{API}/items", json={"title": "Team thing", "visibility": "team"}).json()
    with core_db.transaction() as conn:
        conn.execute("UPDATE core_users SET is_active = 0 WHERE id = ?", (lid,))
        assert service.hide_private_for_in(conn, lid) == {"items": 1, "projects": 1, "areas": 1}
    assert leaver.get(f"{API}/items").status_code == 401
    for viewer in (admin, heir):
        assert titles(viewer.get(f"{API}/items").json()) == ["Team thing"]
        assert viewer.get(f"{API}/items/{secret['id']}").status_code == 404
        assert viewer.get(f"{API}/projects").json() == []
    assert heir.post(f"{API}/transfer", json={"from_user_id": lid, "to_user_id": hid}).status_code == 403
    since = heir.get(f"{API}/changes").json()["next_since_rev"]
    assert admin.post(f"{API}/transfer", json={"from_user_id": lid, "to_user_id": hid}).json() == {
        "items": 1,
        "projects": 1,
        "areas": 1,
    }
    for kind, row_id in (("project", project["id"]), ("area", area["id"])):
        [owner_change] = core_db.rows(
            "SELECT old, new, user_id FROM core_change_log WHERE entity = ? AND entity_id = ? AND field = 'owner_user_id'",
            (f"todos.{kind}", row_id),
        )
        assert owner_change == {"old": str(lid), "new": str(hid), "user_id": admin.user["id"]}
    got = heir.get(f"{API}/items/{secret['id']}").json()
    assert (got["owner_user_id"], got["assignee_user_id"], got["project_name"], got["area_name"]) == (
        hid,
        hid,
        "Follow-ups",
        "Clients",
    )
    assert heir.get(f"{API}/projects/{project['id']}").json()["open_count"] == 1
    feed = heir.get(f"{API}/changes", params={"since_rev": since}).json()
    assert (
        [t["id"] for t in feed["items"]],
        [p["id"] for p in feed["projects"]],
        [a["id"] for a in feed["areas"]],
    ) == ([secret["id"]], [project["id"]], [area["id"]])
    assert admin.get(f"{API}/items/{secret['id']}").status_code == 404  # still private, now the heir's
    assert heir.get(f"{API}/items/{shared['id']}").json()["owner_user_id"] == lid  # team rows stay put
    assert admin.post(f"{API}/transfer", json={"from_user_id": hid, "to_user_id": lid}).status_code == 422  # inactive
    assert admin.post(f"{API}/transfer", json={"from_user_id": hid, "to_user_id": hid}).status_code == 422


# ── Record links, reset ───────────────────────────────────────────────────────


def test_a_merged_record_repoints_its_todos_and_a_deleted_one_unlinks_them(two):
    me = two[0]
    p1, p2 = _person(), _person()
    t = service.create_item(me, "Call Ada", entity_type="core.person", entity_id=p1)
    with core_db.transaction() as conn:
        entities.on_entity_merged_in(conn, "core.person", p2, p1)
    assert service.get_item(me, t["id"])["entity_id"] == p2
    with core_db.transaction() as conn:
        entities.delete_record_in(conn, "core.person", p2)
    after = service.get_item(me, t["id"])
    assert (after["entity_type"], after["entity_id"], after["title"]) == (None, None, "Call Ada")
    assert after["rev"] > t["rev"]
    with pytest.raises(Invalid, match="entity_type and entity_id are set together"):
        service.update_item(me, t["id"], {"entity_type": "core.person"})
    with pytest.raises(Invalid, match="entity: no such record"):
        service.update_item(me, t["id"], {"entity_type": "core.person", "entity_id": 999})
    with pytest.raises(NotFound):
        service.list_for_record(me, "core.person", 999)


def test_generic_todo_links_accept_todos_and_refuse_containers(login_as):
    member = login_as("member")
    path = f"{API}/items"
    for kind in ("project", "area"):
        row_id = member.post(f"{API}/{kind}s", json={"name": "Kitchen"}).json()["id"]
        refused = member.post(path, json={"title": "Order flour", "entity_type": f"todos.{kind}", "entity_id": row_id})
        assert refused.status_code == 422
        assert refused.json()["detail"] == "entity: put a todo in a project or area with project_id or area_id"
    item = member.post(path, json={"title": "Order flour"}).json()["id"]
    linked = member.post(path, json={"title": "Check delivery", "entity_type": "todos.item", "entity_id": item}).json()
    assert (linked["entity_type"], linked["entity_id"]) == ("todos.item", item)


def test_deleting_a_project_marks_its_history_deleted_and_leaves_its_todos_loose(two):
    owner, _ = two
    project = service.create_project(owner, "Spring menu")["id"]
    item = service.create_item(owner, "Order flour", project_id=project)["id"]
    service.update_container(owner, "project", project, {"name": "Summer menu"})
    service.delete_container(owner, "project", project)
    [change] = core_db.rows(
        "SELECT deleted_at FROM core_change_log WHERE entity = 'todos.project' AND entity_id = ?", (project,)
    )
    assert change["deleted_at"] is not None
    assert service.get_item(owner, item)["project_id"] is None


def test_an_app_reset_leaves_sqlite_sequence_alone(login_as):
    member = login_as("member")
    area = member.post(f"{API}/areas", json={"name": "Kitchen"}).json()
    project = member.post(f"{API}/projects", json={"name": "Spring menu", "area_id": area["id"]}).json()
    old = member.post(f"{API}/items", json={"title": "old", "project_id": project["id"]}).json()
    member.post("/api/core/timeline", json={"entity_type": "todos.item", "entity_id": old["id"], "body": "a note"})
    since = member.get(f"{API}/changes").json()["next_since_rev"]

    def sequences():
        return {
            r["name"]: r["seq"] for r in core_db.rows("SELECT name, seq FROM sqlite_sequence WHERE name LIKE 'todos_%'")
        }

    before = sequences()
    with core_db.transaction() as conn:
        registry.reset_app_in(conn, "todos")
    after = sequences()  # untouched: ids keep climbing (the journal's climbs with the tombstones)
    assert after["todos_items"] == before["todos_items"] and after["todos_journal"] >= before["todos_journal"]
    assert core_db.one("SELECT count(*) AS n FROM core_timeline WHERE entity_type = 'todos.item'")["n"] == 0
    assert member.get(f"{API}/changes", params={"since_rev": since}).json()["reset"] is True  # nothing since
    new = member.post(f"{API}/items", json={"title": "new"}).json()
    assert new["id"] > old["id"] and new["rev"] > since
    assert member.get(f"{API}/items/{old['id']}").status_code == 404
    assert member.get("/api/core/timeline", params={"entity_type": "todos.item", "entity_id": new["id"]}).json() == []
    feed = member.get(f"{API}/changes", params={"since_rev": since}).json()
    assert feed["reset"] is True and [t["id"] for t in feed["items"]] == [new["id"]]
    assert member.get(f"{API}/changes", params={"since_rev": feed["next_since_rev"]}).json()["reset"] is False


# ── The published API and the tools ──────────────────────────────────────────


def test_the_published_api(app, make_user):
    admin, a, b = make_user("admin"), make_user(), make_user()
    person = _person()
    made = todos_api.create(
        a.id, "Send the quote", entity_type="core.person", entity_id=person, due_date="2026-09-01", notes="n"
    )
    assert (made["owner_user_id"], made["visibility"], made["source"], made["status"]) == (
        a.id,
        "private",
        "app",
        "inbox",
    )
    with pytest.raises(Forbidden):
        todos_api.create(a.id, "for b", owner_user_id=b.id)
    assert todos_api.create(a.id, "for b", owner_user_id=b.id, visibility="team")["owner_user_id"] == b.id
    assert todos_api.create(admin.id, "private for b", owner_user_id=b.id)["visibility"] == "private"
    assert todos_api.create(0, "From a job", visibility="team")["owner_user_id"] == 0  # the system principal
    with pytest.raises(Invalid, match="owner_user_id: no such active user"):
        todos_api.create(0, "private for nobody")
    assert titles(todos_api.list_for_record(a, "core.person", person)) == ["Send the quote"]
    assert todos_api.list_for_record(b, "core.person", person) == []
    with pytest.raises(NotFound):
        todos_api.complete(b.id, made["id"])
    assert todos_api.complete(a.id, made["id"])["status"] == "done"
    assert todos_api.list_for_record(a, "core.person", person) == []
    assert [t["status"] for t in todos_api.list_for_record(a, "core.person", person, include_done=True)] == ["done"]
    with core_db.transaction() as conn:
        assert todos_api.create_in(conn, a.id, "inside a transaction")["title"] == "inside a transaction"
        assert todos_api.list_for_record_in(conn, a, "core.person", person) == []


def test_tools_are_registered_scoped_and_act_as_the_user(two):
    a, b = two

    def ours(specs):
        return [t.name for t in specs if t.app == "todos"]

    reads = ["todos_list", "todos_get", "todos_today", "todos_review"]
    writes = ["todos_create", "todos_update", "todos_complete", "todos_bulk_create", "todos_bulk_update"]
    containers = [f"todos_{verb}_{noun}" for noun in ("project", "area") for verb in ("list", "create", "update")]
    containers = [n.replace("list_project", "list_projects").replace("list_area", "list_areas") for n in containers]
    assert ours(tools.for_user(a)) == [*reads, *writes, *containers, "todos_changes"]
    assert ours(tools.for_source("job")) == [*reads, "todos_list_projects", "todos_list_areas", "todos_changes"]
    create, update, complete = (tools.get(f"todos_{n}") for n in ("create", "update", "complete"))
    assert (create.revision, create.confirm_tier, create.targets({"title": "x"})) == ("0.1.0", "routine", [])
    with core_db.transaction() as conn:
        made = create.handler_in(conn, a, {"title": "From Whisk", "visibility": "team", "status": "next_action"})
    assert (made["source"], made["visibility"]) == ("agent", "team")
    assert (
        update.targets({"id": made["id"], "title": "x"})
        == complete.targets({"id": made["id"]})
        == [("todos.item", made["id"])]
    )
    assert update.hides_when({"id": 1, "visibility": "private"}) and update.hides_when({"id": 1, "owner_user_id": 2})
    assert not update.hides_when({"id": 1, "title": "x"})
    with core_db.transaction() as conn:
        assert update.handler_in(conn, b, {"id": made["id"], "star": True, "due_date": None})["star"] is True
        assert complete.handler_in(conn, b, {"id": made["id"]})["status"] == "done"
    assert titles(tools.get("todos_list").handler(b, {"status": "done", "unknown": 1})["todos"]) == ["From Whisk"]
    assert tools.get("todos_today").handler(a, {}) == []
    assert tools.get("todos_review").handler(a, {})["completed_last_week"]["count"] == 1
    secret = service.create_item(a, "secret")
    with pytest.raises(NotFound):  # what the engine runs on every target before handler_in
        entities.authorize(b, core_db.get_conn(), *update.targets({"id": secret["id"]})[0], "write")


def test_the_guidance_names_only_real_tools():
    named = set(re.findall(r"\btodos_[a-z_]+", registry.get_app("todos").manifest.agent_guidance))
    assert named and named <= {t.name for t in tools.current().all()}


def test_an_mcp_made_todo_names_its_client_and_keeps_it(two):
    a, b = two
    create, update, complete = (tools.get(f"todos_{n}") for n in ("create", "update", "complete"))
    reset = calling_client.set("ChatGPT")
    try:
        with core_db.transaction() as conn:
            made = create.handler_in(conn, a, {"title": "Water plants", "visibility": "team", "repeat": "daily"})
    finally:
        calling_client.reset(reset)
    assert (made["source"], made["source_client"]) == ("agent", "ChatGPT")
    with core_db.transaction() as conn:
        assert update.handler_in(conn, b, {"id": made["id"], "title": "Water the plants"})["source_client"] == "ChatGPT"
        complete.handler_in(conn, b, {"id": made["id"]})
    clients = core_db.rows("SELECT source_client FROM todos_items ORDER BY id")
    assert [r["source_client"] for r in clients] == ["ChatGPT", "ChatGPT"]  # the next occurrence keeps it
    with core_db.transaction() as conn:  # Whisk (no MCP client) and the app leave it empty
        assert create.handler_in(conn, a, {"title": "From Whisk"})["source_client"] is None
    assert service.create_item(a, "By hand")["source_client"] is None


def run(user, name: str, args: dict) -> dict:
    """A tool call the way an MCP link makes it: authorized targets, one transaction for a write."""
    return execute.run_tool(user, core_db.must(tools.get(name)), args, source="mcp")


def test_the_new_tools_keep_private_rows_private(two):
    a, b = two
    area = service.create_area(a, "Health")
    project = service.create_project(a, "Run a 10k", area_id=area["id"])
    secret = service.create_item(a, "Book the physio", project_id=project["id"], notes="left knee")
    shared = service.create_item(b, "Team lunch", visibility="team")

    listed = run(b, "todos_list", {})["result"]
    assert (titles(listed["todos"]), listed["total"]) == (["Team lunch"], 1)
    assert run(b, "todos_list", {"search": "physio"})["result"]["total"] == 0
    assert run(b, "todos_get", {"id": secret["id"]})["status"] == "error"
    assert run(b, "todos_list_projects", {})["result"] == [] and run(b, "todos_list_areas", {})["result"] == []
    changes = run(b, "todos_changes", {})["result"]
    assert [t["id"] for t in changes["items"]] == [shared["id"]] and changes["projects"] == changes["areas"] == []
    assert run(a, "todos_get", {"id": secret["id"]})["result"]["notes"] == "left knee"
    head = run(b, "todos_changes", {"head_only": True})["result"]
    assert head["items"] == [] and head["next_since_rev"] == changes["next_since_rev"]

    for name, args in [
        ("todos_update", {"id": secret["id"], "title": "x"}),
        ("todos_bulk_update", {"ids": [shared["id"], secret["id"]], "fields": {"star": True}}),
        ("todos_update_project", {"id": project["id"], "name": "x"}),
        ("todos_update_area", {"id": area["id"], "name": "x"}),
    ]:
        assert run(b, name, args)["status"] == "error", name
    # The whole bulk call is refused, B's own team todo included.
    assert service.get_item(b, shared["id"])["star"] is False
    assert service.get_item(a, secret["id"])["title"] == "Book the physio"
    assert service.get_container(a, "project", project["id"])["name"] == "Run a 10k"
    assert service.get_container(a, "area", area["id"])["name"] == "Health"


def test_projects_areas_and_bulk_writes_act_as_the_user(two):
    a, b = two
    area = run(a, "todos_create_area", {"name": "Home"})["result"]
    project = run(
        a, "todos_create_project", {"name": "Paint the shed", "area_id": area["id"], "outcome": "Shed painted"}
    )
    assert project["status"] == "done" and project["result"]["owner_user_id"] == a.id
    project = project["result"]
    assert [p["name"] for p in run(a, "todos_list_projects", {"area_id": area["id"]})["result"]] == ["Paint the shed"]
    assert run(a, "todos_update_project", {"id": project["id"], "status": "someday"})["result"]["status"] == "someday"
    assert run(a, "todos_update_area", {"id": area["id"], "status": "dropped"})["result"]["status"] == "dropped"
    assert run(a, "todos_list_areas", {"status": "active"})["result"] == []
    update = tools.get("todos_update_project")
    assert update.hides_when({"id": 1, "visibility": "private"}) and not update.hides_when({"id": 1, "name": "x"})

    made = run(
        a,
        "todos_bulk_create",
        {"todos": [{"title": "Buy paint", "project_id": project["id"]}, {"title": "Buy brushes"}]},
    )
    assert made["result"]["created"] == 2
    ids = made["result"]["ids"]
    assert run(a, "todos_bulk_update", {"ids": ids, "fields": {"status": "next_action"}})["result"][
        "updated"
    ] == sorted(ids)
    assert {service.get_item(a, i)["status"] for i in ids} == {"next_action"}
    bulk = tools.get("todos_bulk_update")
    assert bulk.targets({"ids": ids, "fields": {}}) == [("todos.item", i) for i in ids]
    assert bulk.hides_when({"ids": ids, "fields": {"owner_user_id": b.id}})


def test_bulk_create_is_all_or_nothing(two):
    a, _ = two
    out = run(a, "todos_bulk_create", {"todos": [{"title": "Fine"}, {"title": "Bad", "status": "someday"}]})
    assert out["status"] == "error" and out["error"].startswith("todos[1]: status")
    out = run(a, "todos_bulk_create", {"todos": [{"title": "Fine"}, {"title": "Bad", "project_id": 999}]})
    assert out["status"] == "error" and out["error"].startswith("todos[1]:")
    assert run(a, "todos_bulk_create", {"todos": [{"title": "Fine"}, "not a todo"]})["error"].startswith("todos[1]:")
    for todos in ([], [{"title": "x"}] * 101, None):
        assert run(a, "todos_bulk_create", {"todos": todos})["status"] == "error"
    assert core_db.rows("SELECT id FROM todos_items") == []


def test_todos_list_pages_compact_rows(two, freeze):
    a, b = two
    freeze("2026-11-02T09:00:00Z")
    for i in range(5):
        service.create_item(a, f"todo {i}", notes="n" if i == 0 else "", context="@calls" if i == 1 else "")
    service.create_item(a, "later", revisit_on="2026-12-01")
    service.create_item(b, "b's private")

    first = run(a, "todos_list", {"limit": 2})["result"]
    assert (first["count"], first["total"], first["next_offset"]) == (2, 5, 2)
    assert first["todos"][0] == {
        "id": first["todos"][0]["id"],
        "title": "todo 0",
        "status": "inbox",
        "visibility": "private",
        "has_notes": True,
    }
    assert first["todos"][1]["context"] == "@calls"
    seen, offset = [], 0
    while offset is not None:
        page = run(a, "todos_list", {"limit": 2, "offset": offset})["result"]
        seen += titles(page["todos"])
        offset = page["next_offset"]
    assert seen == [f"todo {i}" for i in range(5)]
    past = run(a, "todos_list", {"offset": 50})["result"]
    assert (past["todos"], past["total"], past["next_offset"]) == ([], 5, None)
    assert run(a, "todos_list", {"include_deferred": True})["result"]["total"] == 6
    assert run(a, "todos_list", {"search": "later"})["result"]["total"] == 1
    whole = run(a, "todos_list", {"full": True, "limit": 1})["result"]["todos"][0]
    assert whole["notes"] == "n" and "created_at" in whole


# ── The HTTP surface ──────────────────────────────────────────────────────────


def test_routes_shapes_and_status_codes(login_as):
    m = login_as("member")
    area = m.post(f"{API}/areas", json={"name": "Home", "visibility": "team"}).json()
    project = m.post(f"{API}/projects", json={"name": "Garden", "area_id": area["id"], "visibility": "team"}).json()
    item = m.post(
        f"{API}/items", json={"title": "Dig", "project_id": project["id"], "visibility": "team", "context": "@yard"}
    ).json()
    assert (
        set(area) == set(Area.model_fields)
        and set(project) == set(Project.model_fields)
        and set(item) == set(Item.model_fields)
    )
    assert (item["project_name"], item["area_name"], item["effective_area_id"], item["source"]) == (
        "Garden",
        "Home",
        area["id"],
        "ui",
    )
    assert m.get(f"{API}/items/{item['id']}").json() == item
    assert m.patch(f"{API}/items/{item['id']}", json={"status": "next_action", "star": True}).json()["star"] is True
    assert [t["id"] for t in m.get(f"{API}/today").json()] == [item["id"]]
    for body in (
        {"title": ""},
        {"title": "x", "bogus": 1},
        {"title": "x", "status": "soon"},
        {"title": "x", "due_date": "soon"},
    ):
        assert m.post(f"{API}/items", json=body).status_code == 422, body
    assert m.patch(f"{API}/items/999", json={"title": "x"}).status_code == 404
    assert m.get(f"{API}/items", params={"status": "soon"}).status_code == 422

    other = m.post(f"{API}/items", json={"title": "Weed", "context": "yard"}).json()
    assert m.post(f"{API}/contexts/rename", json={"old": "@yard", "new": "yard"}).status_code == 409
    assert m.post(f"{API}/contexts/rename", json={"old": "@yard", "new": "yard", "merge": True}).json() == {
        "old": "@yard",
        "new": "yard",
        "updated": 1,
        "merged": True,
    }
    assert m.post(f"{API}/contexts/rename", json={"old": "@nope", "new": "x"}).status_code == 404
    assert m.post(
        f"{API}/items/bulk", json={"ids": [item["id"], other["id"]], "fields": {"status": "done"}}
    ).json() == {"updated": sorted([item["id"], other["id"]]), "not_found": []}
    assert m.post(f"{API}/items/bulk", json={"ids": [item["id"]], "fields": {"colour": "red"}}).status_code == 422
    assert m.post(f"{API}/items/{other['id']}/complete").json()["status"] == "done"

    review = m.get(f"{API}/review").json()
    assert review["completed_last_week"]["count"] == 2 and review["areas"][0]["id"] == area["id"]
    assert m.post(f"{API}/review/done").json()["days_since_review"] == 0
    f = m.get(f"{API}/filters").json()
    assert (f["contexts"], f["status_counts"]["done"], f["tz"]) == (["yard"], 2, "UTC")
    assert m.get(f"{API}/badge").json() == {"count": 0, "label": "Inbox"}
    assert m.get(f"{API}/changes", params={"since_rev": -1}).status_code == 422

    assert m.get(f"{API}/projects", params={"area_id": area["id"]}).json()[0]["open_count"] == 0
    assert m.patch(f"{API}/projects/{project['id']}", json={"status": "completed"}).json()["status"] == "completed"
    assert m.patch(f"{API}/projects/{project['id']}", json={"status": "paused"}).status_code == 422
    assert m.get(f"{API}/areas", params={"status": "active"}).json()[0]["name"] == "Home"
    assert m.patch(f"{API}/areas/{area['id']}", json={"name": "House"}).json()["name"] == "House"
    assert m.patch(f"{API}/areas/{area['id']}", json={}).status_code == 422
    assert m.delete(f"{API}/projects/{project['id']}").json() == {"deleted": project["id"]}
    assert m.get(f"{API}/items/{item['id']}").json()["project_id"] is None
    assert m.delete(f"{API}/areas/{area['id']}").json() == {"deleted": area["id"]}
    assert m.get(f"{API}/areas/{area['id']}").status_code == 404
    assert m.delete(f"{API}/items/{item['id']}").json() == {"deleted": item["id"]}
    assert m.get(f"{API}/items/{item['id']}").status_code == 404
