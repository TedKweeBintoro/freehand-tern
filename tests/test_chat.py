import runpy
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import tern_sdk as tern
from tern_sdk.wire import decode_event

from clipboard import ClipboardKeys
from draft import Draft

wrapper = runpy.run_path(str(Path(__file__).resolve().parents[1] / "freehand-tern"))
Chat, EDITOR = wrapper["Chat"], wrapper["EDITOR"]


class ChatTest(unittest.TestCase):
    def setUp(self):
        self.agent = Mock()
        self.agent.request.side_effect = iter(range(1, 20))
        self.chat = Chat(self.agent, Path.cwd(), None, SimpleNamespace())
        self.chat.receive({"id": 1, "result": {"protocolVersion": 1}})
        self.chat.receive({"id": 2, "result": {"sessionId": "test", "_freehandTern": {
            "model": "model-a", "effort": "low", "effortLabel": "low", "efforts": ["low", "high"],
            "commands": ["/status", "/resume", "/new"], "aliases": {"/clear": "/new"}, "followUps": True,
        }}})
        self.agent.reset_mock()

    def test_tab_progress_changes_only_for_active_turns(self):
        terminal = Mock()
        surface = Mock()
        def run_surface(terminal, surface):
            self.chat.sync_tab_activity(terminal)
            self.chat.pending = (3, "session/prompt")
            self.chat.sync_tab_activity(terminal)
            self.chat.sync_tab_activity(terminal)
            self.chat.pending = None
            self.chat.sync_tab_activity(terminal)
        self.chat.run_surface = run_surface
        self.chat.run(terminal, surface)
        self.assertEqual([call.args[0] for call in terminal.write.call_args_list],
                         [wrapper["TAB_IDLE"], wrapper["TAB_WORKING"], wrapper["TAB_IDLE"]])

    def test_fast_command_toggles_and_reports_server_state(self):
        self.chat.fast_supported = True
        self.chat.draft = Draft("/fast", 5)
        self.chat.keyboard(tern.Key("enter"))
        self.agent.request.assert_called_once_with("_freehand_tern/set_fast", sessionId="test", enabled=True)
        self.chat.receive({"id": 3, "result": {"_freehandTern": {
            "model": "gpt-5", "fastSupported": True, "fastEnabled": True,
        }}})
        self.assertIn("Fast", repr(self.chat.view()["dock"]))
        self.chat.submit("/fast off")
        self.assertFalse(self.agent.request.call_args.kwargs["enabled"])

    def test_slash_menu_lists_filters_and_completes_commands(self):
        self.chat.prompt_commands = {"/manual"}
        self.chat.keyboard(tern.Key("/", "/"))
        self.assertTrue({"/manual", "/status", "/clear", "/help"} <= set(self.chat.command_menu()))
        self.assertIn("Commands", repr(self.chat.view()["dock"]))
        self.chat.keyboard(tern.Key("s", "s"))
        options = self.chat.command_menu()
        self.assertEqual(options, ["/skill", "/skills", "/status", "/switch"])
        self.chat.keyboard(tern.Key("up"))
        self.assertEqual(self.chat.menu_index, len(options) - 1)
        self.chat.keyboard(tern.Key("down"))
        self.assertEqual(self.chat.menu_index, 0)
        self.chat.keyboard(tern.Key("tab"))
        self.assertEqual(self.chat.draft.text, "/skill ")
        self.assertEqual(self.chat.command_menu(), [])
        self.agent.request.assert_not_called()

    def test_slash_menu_dismisses_and_respects_a_leading_space(self):
        self.chat.draft = Draft("/", 1)
        self.chat.keyboard(tern.Key("escape"))
        self.assertEqual(self.chat.command_menu(), [])
        self.assertEqual(self.chat.draft.text, "/")
        self.chat.keyboard(tern.Key("h", "h"))
        self.assertEqual(self.chat.command_menu(), ["/help"])
        self.chat.draft = Draft(" /", 2)
        self.assertEqual(self.chat.command_menu(), [])

    def test_question_mark_opens_help_without_changing_nonempty_draft(self):
        self.chat.keyboard(tern.Key("?", "?"))
        self.agent.request.assert_called_once_with("_freehand_tern/help", sessionId="test")
        self.chat.show_help_result({"groups": [], "keys": []})
        self.assertIn("Option+Up / Option+Down", self.chat.entries[-1].body)
        self.chat.draft = Draft("why", 3)
        self.chat.keyboard(tern.Key("?", "?"))
        self.assertEqual(self.chat.draft.text, "why?")

    def test_thought_blocks_break_lines_but_deltas_join(self):
        def thought(chunk):
            self.chat.update({"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": chunk}})

        thought("**Using ")
        thought("split preview**")
        boundary = {"sessionUpdate": "_freehand_tern/block_end"}
        self.assertTrue(self.chat.update(boundary))
        self.assertFalse(self.chat.update(boundary))
        thought("**Preparing diff preview**")
        self.assertEqual(self.chat.entries[-1].body, "**Using split preview**\n\n**Preparing diff preview**")
        self.assertEqual(len(self.chat.entries), 1)

    def test_git_opens_for_session_root_and_refreshes_after_turn(self):
        self.chat.root = Path("/session/worktree")
        self.chat.pending = (3, "session/prompt")
        self.chat.draft = Draft("/git", 4)
        self.assertIn("/git", self.chat.command_menu())
        with patch("git_panel.WORKER") as worker:
            self.assertFalse(self.chat.keyboard(tern.Key("enter")))
            worker.submit.assert_called_once()
            self.assertEqual(worker.submit.call_args.args[1], self.chat.root)
            self.assertEqual(self.chat.draft.text, "")
            self.assertEqual(self.chat.picker_id, "layer.git")
            self.assertIn("Git review", repr(self.chat.view()["layer"]))
            self.chat.receive({"id": 3, "result": {}})
            self.assertEqual(worker.submit.call_count, 2)
            self.chat.keyboard(tern.Key("escape"))
            self.assertNotIn("layer", self.chat.view())
        self.agent.request.assert_not_called()

    def test_switch_opens_existing_picker_without_sending_prompt(self):
        self.chat.draft = Draft("/switch", 7)
        self.assertFalse(self.chat.keyboard(tern.Key("enter")))
        self.agent.request.assert_called_once_with("_freehand_tern/models", sessionId="test")
        self.assertIsNotNone(self.chat.picker)
        self.assertEqual(self.chat.draft.text, "")
        self.assertEqual(self.chat.entries, [])

    def open_resume_from_click(self):
        self.chat.draft = Draft("/res", 4)
        event = decode_event({"ev": "action", "sf": "s1", "id": "dock.composer.commands.command-0",
                              "act": "complete:/resume"})
        self.assertFalse(self.chat.input(event, Mock()))
        self.agent.request.assert_called_once_with("_freehand_tern/sessions", sessionId="test")
        self.chat.receive({"id": 3, "result": {"sessions": [
            {"id": "saved", "title": "Saved chat", "cwd": "/tmp"}]}})
        self.assertIn("Saved chat", repr(self.chat.view()["layer"]))
        self.assertIsNone(self.chat.tui_command)

    def test_resume_click_loads_and_replays_in_native_chat(self):
        self.chat.add("reply", "Old chat")
        self.open_resume_from_click()
        event = decode_event({"ev": "action", "sf": "s1", "id": "layer.sessions", "act": "choose"})
        self.assertFalse(self.chat.input(event, Mock()))
        self.agent.request.assert_called_with("session/load", sessionId="saved", cwd="/tmp", mcpServers=[])
        self.chat.receive({"method": "session/update", "params": {"sessionId": "saved", "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Saved reply"}}}})
        self.assertEqual([entry.body for entry in self.chat.entries], ["Old chat"])
        self.chat.receive({"id": 4, "result": {}})
        self.assertEqual(self.chat.id, "saved")
        self.assertEqual([entry.body for entry in self.chat.entries], ["Saved reply"])
        self.assertIsNone(self.chat.tui_command)

    def test_resume_failure_preserves_current_chat(self):
        self.chat.add("reply", "Keep me")
        self.open_resume_from_click()
        self.chat.keyboard(tern.Key("enter"))
        self.chat.receive({"id": 4, "error": {"message": "Session is running elsewhere."}})
        self.assertEqual(self.chat.id, "test")
        self.assertEqual([entry.body for entry in self.chat.entries], ["Keep me"])
        self.assertTrue(self.chat.can_send)
        self.assertIn("elsewhere", self.chat.error)

    def test_explicit_switch_from_send_event_leaves_composer_draft(self):
        self.chat.draft = Draft("my draft", 8)
        ev = decode_event({"ev": "send", "sf": "s1", "id": EDITOR, "text": "/switch model-b"})
        self.assertFalse(self.chat.input(ev, Mock()))
        self.agent.request.assert_called_once_with("_freehand_tern/set_model", sessionId="test", modelId="model-b")
        self.assertEqual(self.chat.draft.text, "my draft")

    def test_exit_works_from_send_button_even_offline(self):
        self.chat.draft = Draft(" /exit ", 7)
        self.chat.ready = False
        ev = decode_event({"ev": "action", "sf": "s1", "id": "dock.composer.bar.action", "act": "send"})
        self.assertTrue(self.chat.input(ev, Mock()))
        self.agent.request.assert_not_called()

    def test_shift_tab_updates_effort_without_touching_draft(self):
        self.chat.draft = Draft("my draft", 8)
        key, = ClipboardKeys().feed(b"\x1b[Z")
        self.assertFalse(self.chat.keyboard(key))
        self.agent.request.assert_called_once_with("_freehand_tern/cycle_effort", sessionId="test")
        self.chat.receive({"id": 3, "result": {"_freehandTern": {
            "model": "model-a", "effort": "high", "effortLabel": "high", "efforts": ["low", "high"],
        }}})
        self.assertEqual(self.chat.effort_label, "high")
        self.assertEqual(self.chat.draft.text, "my draft")

    def test_option_backspace_at_caret_and_undo(self):
        self.chat.draft = Draft("go cafe\u0301! 🚀", 8)
        key, = ClipboardKeys().feed(b"\x1b[127;3u")
        self.assertFalse(self.chat.keyboard(key))
        self.assertEqual((self.chat.draft.text, self.chat.draft.cursor), ("go ! 🚀", 3))
        self.chat.keyboard(tern.Key("z", meta=True))
        self.assertEqual((self.chat.draft.text, self.chat.draft.cursor), ("go cafe\u0301! 🚀", 8))

    def test_option_arrows_move_the_caret_even_with_the_menu_open(self):
        self.chat.draft = Draft("/st", 3)
        self.assertEqual(self.chat.command_menu(), ["/status"])
        self.send_key(b"\x1b[1;3A")
        self.assertEqual(self.chat.draft.caret, 0)
        self.send_key(b"\x1b[1;3B")
        self.assertEqual(self.chat.draft.caret, 3)
        self.assertIsNone(self.chat.menu_index)

        message = "one\ntwo\nthree"
        self.chat.draft = Draft(message, 5)
        for key, caret in [(b"A", 4), (b"A", 0), (b"A", 0), (b"B", 3),
                           (b"B", 7), (b"B", 13), (b"B", 13)]:
            self.send_key(b"\x1b[1;3" + key)
            self.assertEqual((self.chat.draft.text, self.chat.draft.caret), (message, caret))

    def test_option_word_movement_accepts_arrow_and_legacy_terminal_keys(self):
        for left, right in [(b"\x1b[1;3D", b"\x1b[1;3C"), (b"\x1bb", b"\x1bf")]:
            with self.subTest(left=left):
                self.chat.draft = Draft("one two", 7)
                self.send_key(left)
                self.assertEqual(self.chat.draft.caret, 4)
                self.send_key(left)
                self.assertEqual(self.chat.draft.caret, 0)
                self.send_key(right)
                self.assertEqual((self.chat.draft.text, self.chat.draft.caret), ("one two", 3))
                self.assertFalse(self.chat.undo)

    def test_word_navigation_and_line_delete(self):
        draft = Draft("first\nαβ emoji 🚀", 13)
        draft.key(tern.Key("left", alt=True))
        self.assertEqual(draft.caret, 9)
        draft.key(tern.Key("backspace", meta=True))
        self.assertEqual((draft.text, draft.caret), ("first\nemoji 🚀", 6))
        draft.key(tern.Key("delete", alt=True))
        self.assertEqual((draft.text, draft.caret), ("first\n 🚀", 6))

    def send_key(self, data):
        key, = ClipboardKeys().feed(data)
        return self.chat.keyboard(key)

    def update(self, update):
        return self.chat.receive({"method": "session/update", "params": {"sessionId": "test", "update": update}})

    def start_turn(self):
        self.chat.draft = Draft("first", 5)
        self.chat.keyboard(tern.Key("enter"))
        self.agent.reset_mock()

    def test_option_q_defers_not_steers_and_return_does_steer(self):
        self.start_turn()
        self.chat.draft = Draft("another turn", 12)
        self.assertFalse(self.send_key(b"\x1b[113;3u"))
        self.agent.request.assert_called_once_with("_freehand_tern/follow_up", sessionId="test", mode="queue",
                                                   prompt=[{"type": "text", "text": "another turn"}])
        self.assertFalse(self.chat.draft.text)
        self.assertEqual([entry.body for entry in self.chat.entries], ["first"])
        self.update({"sessionUpdate": "_freehand_tern/queued", "requestId": 4, "queueId": "deferred"})
        self.update({"sessionUpdate": "_freehand_tern/delivered", "queueId": "deferred"})
        self.assertEqual([entry.body for entry in self.chat.entries], ["first", "another turn"])
        self.chat.draft = Draft("one more detail", 15)
        self.chat.keyboard(tern.Key("enter"))
        self.agent.request.assert_called_with("_freehand_tern/follow_up", sessionId="test", mode="steer",
                                              prompt=[{"type": "text", "text": "one more detail"}])

    def test_up_takes_back_and_cancel_restores_undelivered_drafts(self):
        self.start_turn()
        for request, queue_id in ((4, "a"), (5, "b")):
            self.chat.draft = Draft(queue_id, 1)
            self.send_key(b"\x1bq")
            self.update({"sessionUpdate": "_freehand_tern/queued", "requestId": request, "queueId": queue_id})
        self.chat.keyboard(tern.Key("up"))
        self.agent.request.assert_called_with("_freehand_tern/unqueue", sessionId="test", queueId="b")
        self.update({"sessionUpdate": "_freehand_tern/unqueued", "queueId": "b"})
        self.assertEqual(self.chat.draft.text, "b")
        self.chat.receive({"id": 3, "result": {"stopReason": "cancelled"}})
        self.assertEqual(self.chat.draft.text, "a\n\nb")
        self.assertFalse(self.chat.queued)

    def test_built_in_and_alias_handoff_instead_of_becoming_model_prompt(self):
        for command, normalized in (("/status", "/status"), ("/clear", "/new")):
            with self.subTest(command=command):
                self.chat.draft = Draft(command, len(command))
                self.assertTrue(self.chat.keyboard(tern.Key("enter")))
                self.assertEqual(self.chat.tui_command, normalized)
                self.agent.request.assert_not_called()
