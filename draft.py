from dataclasses import dataclass
from unicodedata import category

import tern_sdk as tern


def word_edge(text: str, at: int, direction: int) -> int:
    """Skip separators, then a word, in the given direction."""
    def is_word(char: str) -> bool:
        return char.isalnum() or char == "_" or category(char).startswith("M")

    start = at - 1 if direction < 0 else at
    while 0 <= start < len(text) and not is_word(text[start]):
        start += direction
    while 0 <= start < len(text) and is_word(text[start]):
        start += direction
    return start + (direction < 0)


@dataclass
class Draft:
    text: str = ""
    caret: int = 0

    @property
    def cursor(self) -> int:
        return len(self.text[:self.caret].encode("utf-16-le")) // 2

    def replace(self, start: int, end: int, inserted: str) -> None:
        self.text = self.text[:start] + inserted + self.text[end:]
        self.caret = start + len(inserted)

    def native_edit(self, event: tern.EditEvent) -> None:
        start, end, cursor, inserted = event.from_, event.to, event.cursor, event.text
        if start is None or end is None or cursor is None or inserted is None:
            return
        before = self.text.encode("utf-16-le")
        if event.len != len(before) // 2 or not 0 <= start <= end <= event.len:
            return
        edited = before[:start * 2] + inserted.encode("utf-16-le") + before[end * 2:]
        if not 0 <= cursor <= len(edited) // 2:
            return
        try:
            new_text = edited.decode("utf-16-le")
            caret = len(edited[:cursor * 2].decode("utf-16-le"))
        except UnicodeDecodeError:
            return
        self.text, self.caret = new_text, caret

    def line_edge(self, backward: bool) -> int:
        if backward:
            return self.text.rfind("\n", 0, self.caret) + 1
        end = self.text.find("\n", self.caret)
        return len(self.text) if end < 0 else end

    def key(self, key: tern.Key) -> None:
        at = self.caret
        name = key.name
        # Some terminal keymaps send Meta-B/F for Option-Left/Right.
        if key.alt and not (key.ctrl or key.meta or key.shift):
            name = {"b": "left", "f": "right"}.get(name, name)
        if key.meta and name in ("up", "down"):
            self.caret = 0 if name == "up" else len(self.text)
        elif key.alt and not key.ctrl and name in ("up", "down"):
            backward = name == "up"
            edge = self.line_edge(backward)
            if edge == at:
                if backward and at > 0:
                    edge = self.text.rfind("\n", 0, at - 1) + 1
                elif not backward and at < len(self.text):
                    end = self.text.find("\n", at + 1)
                    edge = len(self.text) if end < 0 else end
            self.caret = edge
        elif name in ("backspace", "delete", "left", "right", "home", "end"):
            backward = name in ("backspace", "left", "home")
            direction = -1 if backward else 1
            if name in ("home", "end") and key.ctrl:
                edge = 0 if backward else len(self.text)
            elif key.meta or name in ("home", "end"):
                edge = self.line_edge(backward)
            elif key.alt or key.ctrl:
                edge = word_edge(self.text, at, direction)
            else:
                edge = max(0, min(len(self.text), at + direction))
            if name in ("backspace", "delete"):
                self.replace(min(at, edge), max(at, edge), "")
            else:
                self.caret = edge
        elif name == "enter":
            self.replace(at, at, "\n")
        elif key.ctrl and not (key.alt or key.meta):
            if name in ("a", "e"):
                self.caret = self.line_edge(name == "a")
            elif name == "w":
                self.replace(word_edge(self.text, at, -1), at, "")
            elif name == "u":
                self.replace(self.line_edge(True), at, "")
            elif name == "k":
                self.replace(at, self.line_edge(False), "")
        elif key.text and not (key.alt or key.meta):
            self.replace(at, at, key.text)
