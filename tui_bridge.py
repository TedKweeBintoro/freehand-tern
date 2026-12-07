"""Run the installed Freehand TUI in the same pane, adding the wrapper's keys."""
import argparse
import os
import sys
import threading
from collections import deque
from time import time

from prompt_toolkit.filters import Condition
from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
from prompt_toolkit.keys import Keys

from freehand import cli, session, tui, ui, usercommands


class InputArea(tui.InputArea):
    def _bindings(self):
        keys = super()._bindings()
        typing = Condition(lambda: self.finding is None)

        @keys.add("escape", "left", filter=typing)
        def previous_word(event):
            self.buffer.cursor_position += self.buffer.document.find_previous_word_beginning() or 0

        @keys.add("escape", "right", filter=typing)
        def next_word(event):
            self.buffer.cursor_position += self.buffer.document.find_next_word_ending() or 0

        @keys.add("c-q", filter=typing)
        @keys.add("escape", "q", filter=typing)
        @keys.add("escape", "Q", filter=typing)
        def queue(event):
            if self.buffer.text.strip():
                if self.host.busy and self.host.defer(self.buffer.text):
                    saved = self.host.for_history(self.buffer.text)
                    if saved.strip() and self.buffer.history.get_strings()[-1:] != [saved]:
                        self.buffer.history.append_string(saved)
                    self.clear_input()
                    self.flash("Queued for a separate turn · Up takes it back", 2.0)
                elif not self.host.busy:
                    self._submit()

        @keys.add("up", filter=typing & Condition(lambda: not self.buffer.text and bool(self.host.deferred)))
        def take_back(event):
            if draft := self.host.take_back():
                self.buffer.insert_text(draft)
                self.host.refresh()

        @keys.add(Keys.BackTab, filter=typing)
        def thinking(event):
            if self.host.busy:
                self.flash("Change thinking effort between turns", 2.0)
                return
            cfg = self.host.agent.cfg
            levels = session.model_efforts(cfg)
            if len(levels) > 1:
                current = cfg.get("reasoning_effort")
                index = (levels.index(current) + 1) % len(levels) if current in levels else 0
                self.host.set_config("reasoning_effort", levels[index])
                self.flash("Thinking effort: " + ui.effort_label(levels[index], levels), 2.0)
        return keys


class Interactive(ui.Interactive):
    def __init__(self, *args, **kwargs):
        self.deferred = deque()
        self.back_to_tern = False
        super().__init__(*args, **kwargs)

    def menu_commands(self):
        return {**super().menu_commands(), "/switch": "switch the model", "/tern": "return to the native Tern chat"}

    def handle(self, message):
        parts = message.split(maxsplit=1)
        if not parts:
            return super().handle(message)
        head, *rest = parts
        if not message[:1].isspace():
            if head == "/tern":
                if self.busy:
                    self.prefill = message
                    self.say("Wait for the model to finish before returning to Tern.", "dim")
                    return None
                self.back_to_tern = True
                return "quit"
            if head == "/switch":
                message = "/model" + (" " + rest[0] if rest else "")
            elif head == "/skill":
                from freehand_options import expand_skill
                from freehand.acp import RpcError
                try:
                    message = expand_skill(self, [{"type": "text", "text": message}])[0]["text"]
                except RpcError as exc:
                    self.say(exc.message, "warn")
                    self.prefill = message
                    return None
                # A leading space tells the native handler to send this expanded skill literally.
                message = " " + message
        return super().handle(message)

    def defer(self, message):
        with self.queue_lock:
            if not self.busy:
                return False
            model_text = message
            if not message[:1].isspace() and message.startswith(("/", "!")):
                model_text = usercommands.expand(self.cwd, message, project=self.trusted(), taken=ui.COMMANDS)
                if not model_text:
                    self.prompt.flash("Use Enter to run a command that does not send a message", 2.0)
                    return False
            self.deferred.append((message, model_text))
        self.refresh()
        return True

    def take_back(self):
        with self.queue_lock:
            if self.deferred:
                return self.deferred.pop()[0]
        return super().take_back()

    def activity(self):
        result = super().activity()
        if self.deferred:
            result += [("class:dim", f" · {len(self.deferred)} queued for later")]
        return result

    def return_pending(self):
        with self.queue_lock:
            super().return_pending()
            if not self.deferred:
                return
            restored = "\n\n".join(message for message, _ in self.deferred)
            self.deferred.clear()
            if self.prompt is not None and self.prompt.app.is_running:
                self.prompt.give_back(restored)
            else:
                self.prefill = "\n\n".join(filter(None, (restored, self.prefill)))
            self.say("Unsent follow-ups are back in the input.", "dim")

    def start_turn(self, message, images=None):
        """Use the TUI's turn runner; drain steering at turn boundaries, then send deferred drafts separately."""
        self.agent.reset_cancel()
        self.busy, self.stopping, self.quit_requested = True, False, False
        self.turns_started += 1
        self.turn_t0 = time()
        self.renderer.stream_chars = 0

        def work():
            outgoing, attached = message, images or []
            try:
                while outgoing and self.send(outgoing, attached):
                    with self.queue_lock:
                        if self.stopping:
                            break
                        leftovers = self.agent.take_inbox()
                        if leftovers:
                            self.queued.clear()
                            outgoing, attached = "\n\n".join(leftovers), []
                            self.renderer.user(outgoing)
                        elif self.deferred:
                            original, expanded = self.deferred[0]
                            outgoing, attached, labels, problems = self.compose(expanded)
                            self.deferred.popleft()
                            self.renderer.user(original.strip(), labels)
                            for problem in problems:
                                self.say(problem, "warn")
                        else:
                            break
            finally:
                with self.queue_lock:
                    self.return_pending()
                    self.stopping = self.busy = False
                    self.renderer.close_line()
                self.refresh()

        self.worker = threading.Thread(target=work, name="freehand-turn", daemon=True)
        self.worker.start()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--wrapper", required=True)
    parser.add_argument("--wrapper-python", required=True)
    parser.add_argument("--freehand", required=True)
    parser.add_argument("--resume")
    parser.add_argument("--initial", default="")
    args = parser.parse_args()

    class App(Interactive):
        def __init__(self, *params, **kwargs):
            super().__init__(*params, **kwargs)
            if args.initial:
                self.setup_due = False  # Run the user's command, even if they haven't signed in yet.
                self.prefill = ""
                self.first = tui.REWIND if args.initial == "rewind" else args.initial

        def run(self):
            result = super().run()
            if self.back_to_tern:
                os.chdir(self.cwd)
                os.execv(args.wrapper_python, [args.wrapper_python, args.wrapper, "--freehand", args.freehand,
                                               "--resume", self.dir.name])
            return result

    tui.InputArea = InputArea
    ui.Interactive = App
    ANSI_SEQUENCES["\x1b[113;3u"] = (Keys.Escape, "q")
    ANSI_SEQUENCES["\x1b[27;3;113~"] = (Keys.Escape, "q")
    for arrow, code, key in (("D", 57350, Keys.Left), ("C", 57351, Keys.Right)):
        ANSI_SEQUENCES[f"\x1b[3{arrow}"] = ANSI_SEQUENCES[f"\x1b[{code};3u"] = (Keys.Escape, key)
    tui.SHORTCUTS += [("alt+q", "queue a separate turn"), ("shift+tab", "change thinking effort")]
    return cli.main(["--resume", args.resume] if args.resume else [])


if __name__ == "__main__":
    sys.exit(main())
