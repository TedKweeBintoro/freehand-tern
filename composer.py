from base64 import b64encode
from dataclasses import dataclass
from typing import Iterable

import tern_sdk as tern
from tern_sdk import ui


STYLE = '''
:is([data-role="freehand.queue"], [data-role="omp.composer.send"], [data-role="omp.composer.stop"]), [data-role="omp.composer.model"] { min-height: 40px; flex-shrink: 0; }
:is([data-role="freehand.queue"], [data-role="omp.composer.send"], [data-role="omp.composer.stop"]) { min-width: 40px; }
[data-role="omp.composer.model"] { flex-shrink: 1; min-width: 0; }
[data-role="omp.composer.model"] [data-role="freehand.model-name"] { min-width: 0; }
[data-role="omp.composer.model"] .sf-effort { flex-shrink: 0; }
[data-role="omp.composer.bar"], [data-role="omp.composer.bar"] [data-composer-part="extras"] { min-width: 0; }
/* The native Reader glyph assumes a 32px circle. Center it in our larger hit target. */
:is(.sf-chat-reader *)[data-role="omp.composer.bar"] > [data-role="omp.composer.stop"]::before {
    left: 50%;
    top: 50%;
    transform: translate(-50%, -50%);
}
/* Tern folds the native composer roles; hide Freehand-only controls too. */
.sf-folded [data-role="omp.composer.bar"] > [data-role="freehand.queue"],
.sf-folded [data-role="omp.editor"] > :is([data-role="freehand.commands"], [data-role="omp.composer.attachments"]) {
    display: none;
}
@media (max-width: 600px) {
    :is([data-role="freehand.queue"], [data-role="omp.composer.send"], [data-role="omp.composer.stop"]), [data-role="omp.composer.model"] { min-height: 44px; }
    :is([data-role="freehand.queue"], [data-role="omp.composer.send"], [data-role="omp.composer.stop"]) { min-width: 44px; }
    .sf-picker .pk-btn { min-height: 44px; }
}
@media (max-width: 420px) {
    [data-role="omp.composer.bar"] .sf-place { display: none; }
}
'''


@dataclass(frozen=True)
class Image:
    mime: str
    data: bytes
    blob: str

    def prompt(self) -> dict[str, str]:
        return {"type": "image", "mimeType": self.mime, "data": b64encode(self.data).decode("ascii")}

    def attachment(self, key: str) -> tern.Node:
        return ui.node("attachment", {"key": key, "name": f"Pasted image.{self.mime.split('/')[1]}", "mime": self.mime,
                                      "blob": self.blob, "removable": True})


def previews(blobs: Iterable[str]) -> tern.Node:
    return ui.row(*(ui.node("image", {"key": str(i), "blob": blob, "alt": f"Pasted image {i + 1}",
                                      "max": {"h": "8lines", "w": 1}}) for i, blob in enumerate(blobs)),
                  key="images", wrap=True, gap="sm")


def model_chip(model: str, effort: str, label: str, enabled: bool, *, can_cycle_effort: bool = False, fast: bool = False) -> tern.Node:
    name = model or "Model unavailable"
    title = f"{name}. Thinking effort: {label or 'not available'}. Change model: Option+P"
    if can_cycle_effort:
        title += ". Change thinking effort: Shift+Tab"
    if fast:
        title += ". Fast mode on (/fast to toggle)"
    glyph = ui.node("effort", {"level": "off" if effort == "none" else effort,
                              "aria": f"Thinking effort: {label}", "composerPart": "effort"})
    return ui.row(glyph if label else None,
                  ui.text(name, truncate="end", role="freehand.model-name", shrink=1),
                  ui.text(label, tone="muted", wrap="none") if label else None,
                  ui.text("Fast", tone="muted", wrap="none") if fast else None,
                  ui.node("icon", {"name": "chev", "size": 12}) if enabled else None,
                  align="center", gap="sm", key="model", role="omp.composer.model", title=title,
                  props={"composerPart": "model", "aria": title, "disabled": not enabled,
                         "actions": {"click": "models"} if enabled else None})


def compose(draft: str, cursor: int, *, model: tern.Node, images: dict[str, Image],
            sendable: bool, busy: bool, stopping: bool,
            queue: Iterable[tuple[str, str]] = (), queueable: bool = False,
            commands: tuple[str, ...] | list[str] = (), selected_command: int | None = None) -> tern.Node:
    if busy:
        action = ui.button("", icon="square", variant="quiet", tone="error", actions={"click": "stop"},
                           disabled=stopping, title="Stop (Esc)", role="omp.composer.stop", key="action",
                           props={"aria": "Stop"})
    else:
        action = ui.button("", icon="arrow-up", variant="primary", actions={"click": "send"},
                           disabled=not (sendable and (draft.strip() or images)), title="Send (Return)",
                           role="omp.composer.send", key="action", props={"aria": "Send"})
    tray = ui.row(*(img.attachment(key) for key, img in images.items()), role="omp.composer.attachments", key="images",
                  wrap=True, gap="sm", props={"composerPart": "attachments"}) if images else None
    editor = ui.editor(draft, cursor=cursor, placeholder="Ask Freehand", max_lines=6, sendable=sendable, grow=1,
                       key="draft", props={"aria": "Message to Freehand"})
    queue_button = ui.button("Queue", variant="quiet", title="Queue a separate turn (Option+Q or Ctrl+Q)",
                             actions={"click": "queue"}, role="freehand.queue", key="queue-action") if (
                                 busy and queueable and (draft.strip() or images)) else None
    waiting = list(queue)
    menu = None
    if commands:
        selected = selected_command % len(commands) if selected_command is not None else None
        page = ((selected or 0) // 6) * 6
        menu = ui.col(
            ui.text(f"Commands {page + 1}–{min(page + 6, len(commands))} of {len(commands)} · ↑/↓ to browse · Tab to fill",
                    tone="muted", key="hint"),
            *(ui.button(name, key=f"command-{i}", variant="primary" if i == selected else "quiet",
                        actions={"click": f"complete:{name}"})
              for i, name in enumerate(commands[page:page + 6], page)),
            key="commands", role="freehand.commands", gap="none",
        )
    return ui.col(
        ui.col(*(ui.text(f"{mode} · {label}", tone="muted", truncate="end", key=str(i))
                 for i, (mode, label) in enumerate(waiting[-5:])),
               ui.text("Up on an empty draft takes back the last follow-up", tone="muted", key="hint"),
               key="queue", gap="none") if waiting else None,
        ui.col(menu, tray, ui.row(editor, key="line", role="omp.composer.line", align="start", gap="sm"),
               ui.row(model, ui.row(grow=1, key="spacer", role="omp.composer.extras", props={"composerPart": "extras"}), queue_button, action,
                      key="bar", role="omp.composer.bar", align="center", gap="sm", props={"composerPart": "bar"}),
               key="composer", role="omp.editor", tone="pending" if busy else None,
               gap="none", props={"composerPart": "composer", "markdown": True}),
        gap="none",
    )
