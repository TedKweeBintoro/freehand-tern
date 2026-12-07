from dataclasses import dataclass, field

import tern_sdk as tern
from tern_sdk import ui

from draft import word_edge


@dataclass
class ModelPicker:
    models: list[str] = field(default_factory=list)
    query: str = ""
    selected: str = ""
    loading: bool = True

    @property
    def shown(self) -> list[str]:
        query = self.query.casefold().strip()
        return [model for model in self.models if query in model.casefold()]

    def load(self, models: object, current: str) -> None:
        offered = models if isinstance(models, list) else []
        self.models = list(dict.fromkeys([current, *(item for item in offered if isinstance(item, str))]))
        self.selected = current
        self.loading = False

    def key(self, key: tern.Key) -> None:
        if key.name in ("up", "down"):
            self.move(-1 if key.name == "up" else 1)
            return
        if key.name == "backspace":
            if key.meta:
                self.query = ""
            elif key.alt or key.ctrl:
                self.query = self.query[:word_edge(self.query, len(self.query), -1)]
            else:
                self.query = self.query[:-1]
        elif key.ctrl and key.name == "u":
            self.query = ""
        elif key.text and not (key.alt or key.ctrl or key.meta):
            self.query += key.text.replace("\n", " ")[:256 - len(self.query)]
        else:
            return
        self.selected = next(iter(self.shown), "")

    def move(self, direction: int) -> None:
        shown = self.shown
        if shown:
            start = shown.index(self.selected) if self.selected in shown else -1 if direction > 0 else len(shown)
            self.selected = shown[max(0, min(len(shown) - 1, start + direction))]

    def view(self, current: str, effort: str) -> tern.Node:
        subtitle = f"Thinking effort: {effort}" if effort else "Thinking effort not available for this model"
        return ui.node("picker", {"key": "models", "size": "md", "anchor": "composer", "title": "Models",
                                  "noun": "models", "query": self.query, "placeholder": "Find or enter a model ID",
                                  "subtitle": subtitle, "state": "loading" if self.loading else "ready",
                                  "empty": "No matching models. Use the exact model ID to continue.",
                                  "items": [{"id": model, "label": model} for model in self.models],
                                  "order": self.shown, "selected": self.selected, "current": [current],
                                  "actions": [{"id": "close", "label": "Cancel", "keys": ["esc"]},
                                              {"id": "choose", "label": "Select" if self.shown else "Use model ID",
                                               "keys": ["enter"], "primary": True,
                                               "disabled": self.loading or not bool(self.selected or self.query.strip())}]})


@dataclass
class SessionPicker(ModelPicker):
    sessions: dict[str, tuple[str, str]] = field(default_factory=dict)

    @property
    def shown(self) -> list[str]:
        query = self.query.casefold().strip()
        return [sid for sid, (title, cwd) in self.sessions.items()
                if query in f"{sid} {title} {cwd}".casefold()]

    def load_sessions(self, rows: object) -> None:
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and all(isinstance(row.get(k), str) and row[k]
                                                for k in ("id", "title", "cwd")):
                    self.sessions[row["id"]] = (row["title"], row["cwd"])
        self.selected = next(iter(self.shown), "")
        self.loading = False

    def view(self, current: str, effort: str) -> tern.Node:
        return ui.node("picker", {"key": "sessions", "size": "md", "anchor": "composer", "title": "Resume a session",
                                  "noun": "sessions", "query": self.query, "placeholder": "Find a session",
                                  "state": "loading" if self.loading else "ready", "empty": "No matching sessions.",
                                  "items": [{"id": sid, "label": title, "detail": cwd}
                                            for sid, (title, cwd) in self.sessions.items()],
                                  "order": self.shown, "selected": self.selected,
                                  "actions": [{"id": "close", "label": "Cancel", "keys": ["esc"]},
                                              {"id": "choose", "label": "Resume", "keys": ["enter"],
                                               "primary": True, "disabled": self.selected not in self.shown}]})
