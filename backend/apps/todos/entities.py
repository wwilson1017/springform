from functools import partial

from backend.apps.todos import service
from backend.core.entities import Entity, title_from


def _can_read(table: str):
    """A team row is every member's; a private one is its owner's alone (admins included). Whoever
    may read a row may write it. The registry adds the role check, which keeps out inactive users
    and keeps the system principal read-only, on team rows only."""

    def can_read(user, conn, row_id: int) -> bool:
        sql = f"SELECT 1 FROM {table} WHERE id = ? AND {service.visible(table)}"
        return conn.execute(sql, (row_id, user.id)).fetchone() is not None

    return can_read


# reset_app_in deletes in registration order. Items reference projects and areas, and projects reference areas.
ENTITIES = [
    Entity(
        type=service.ENTITY,
        table="todos_items",
        label="Todo",
        label_plural="Todos",
        url_fn=lambda item_id: f"/todos/items/{item_id}",
        title_fn=title_from("todos_items", "title"),
        can_read=_can_read("todos_items"),
        can_write=_can_read("todos_items"),
        searchable=("title", "notes"),
        revert_in=service.revert_in,
    ),
    Entity(
        type=service.ENTITY_OF["project"],
        table="todos_projects",
        label="Project",
        label_plural="Projects",
        url_fn=lambda project_id: f"/todos/projects/{project_id}",
        title_fn=title_from("todos_projects"),
        can_read=_can_read("todos_projects"),
        can_write=_can_read("todos_projects"),
        revert_in=partial(service.revert_container_in, kind="project"),
        record_services=False,
    ),
    Entity(
        type=service.ENTITY_OF["area"],
        table="todos_areas",
        label="Area of focus",
        label_plural="Areas of focus",
        url_fn=lambda area_id: "/todos/areas",
        title_fn=title_from("todos_areas"),
        can_read=_can_read("todos_areas"),
        can_write=_can_read("todos_areas"),
        revert_in=partial(service.revert_container_in, kind="area"),
        record_services=False,
    ),
]
