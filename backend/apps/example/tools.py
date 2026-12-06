from backend.apps.example import service
from backend.apps.example.models import WidgetIn
from backend.core.agent.spec import ToolSpec, records_in


def _create(conn, user, args: dict) -> dict:
    return service.create_widget_in(conn, user, WidgetIn(**args))


def _targets(args: dict) -> list[tuple[str, int]]:
    return [("core.person", int(args["person_id"]))] if args.get("person_id") else []


def _reads(args: dict, result) -> list[tuple[str, int]]:
    """The widgets a result carries, for the replay recheck."""
    return records_in(
        result, lambda d: [("example.widget", d["id"])] if {"id", "name", "is_private"} <= d.keys() else []
    )


def get_tools() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="example_list_widgets",
            description="List the widgets the user can see.",
            input_schema={"type": "object", "properties": {}},
            writes=False,
            handler=lambda user, args: service.list_widgets(user),
            reads=_reads,
        ),
        ToolSpec(
            name="example_count_widgets",
            description="Count the widgets you can see. Admins only: the fixture's role-limited tool.",
            input_schema={"type": "object", "properties": {}},
            writes=False,
            handler=lambda user, args: {"count": len(service.list_widgets(user))},
            enabled=lambda user: user.is_admin,
            reads=lambda args, result: [],  # a count names no widget
        ),
        ToolSpec(
            name="example_create_widget",
            description="Create a widget, optionally linked to a person.",
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "color": {"type": "string"},
                    "is_private": {"type": "boolean"},
                    "person_id": {"type": "integer"},
                },
                "required": ["name"],
                "x-records": {"person_id": "core.person"},
            },
            writes=True,
            handler_in=_create,
            targets=_targets,
            summary="Create this widget.",
            reads=_reads,
        ),
    ]
