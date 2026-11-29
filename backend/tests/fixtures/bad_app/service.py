"""Test fixture: imports internals from another app and from core."""

from backend.apps.example.service import list_widgets as list_widgets
from backend.core.agent import history

READERS = history.READERS
