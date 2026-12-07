import json
import tempfile
from threading import RLock
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from freehand import acp

from freehand_options import OPTIONS, Conversation, Server, settings


class ConversationTest(unittest.TestCase):
    def test_live_and_replayed_thought_boundaries(self):
        ctl = SimpleNamespace(dir=Path("session"), listeners=[])
        packets = []
        conv = Conversation(ctl, Mock(), packets.append)
        conv.active = True
        ctl.listeners[0]({"type": "reasoning", "delta": "one"})
        ctl.listeners[0]({"type": "reasoning", "delta": " two"})
        ctl.listeners[0]({"type": "block_end"})
        conv.active = False
        with patch("freehand_options.control.history", return_value=[{"type": "thought", "text": "saved"}]):
            conv.replay()
        updates = [packet["params"]["update"] for packet in packets]
        thought = "agent_thought_chunk"
        boundary = OPTIONS + "block_end"
        self.assertEqual([u["sessionUpdate"] for u in updates], [thought, thought, boundary, thought, boundary])
        self.assertEqual([u["content"]["text"] for u in updates if "content" in u], ["one", " two", "saved"])


class OptionsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.home = root / "home"
        self.cwd = root / "project"
        env = patch.dict("os.environ", {"FREEHAND_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.skill = self.write_skill(self.home / "skills", "manual")
        self.project_skill = self.write_skill(self.cwd / ".agents" / "skills", "project")
        self.cfg = {"model": "test-model", "reasoning_effort": "high", "project_instructions": False}
        self.ctl = SimpleNamespace(cwd=self.cwd, agent=SimpleNamespace(cfg=self.cfg),
                                   configure=Mock(side_effect=lambda key, value: self.cfg.update({key: value})),
                                   locked_elsewhere=lambda: False)
        self.conv = SimpleNamespace(ctl=self.ctl, active=False, prompt=Mock())
        self.server = Server(Mock())
        self.server.initialized = True
        self.server.sessions["test"] = self.conv

    @staticmethod
    def write_skill(directory, name):
        skill = directory / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: {name}\ndescription: A test skill\ndisable-model-invocation: true\n---\n")
        return skill

    def dispatch(self, method, **params):
        return self.server.dispatch(method, {"sessionId": "test", **params}, 1)

    def test_cycle_wraps_in_supported_order(self):
        with patch("freehand_options.session.model_efforts", return_value=["none", "high"]):
            off = self.dispatch(OPTIONS + "cycle_effort")["_freehandTern"]
            on = self.dispatch(OPTIONS + "cycle_effort")["_freehandTern"]
        self.assertEqual((off["effort"], off["effortLabel"]), ("none", "off"))
        self.assertEqual((on["effort"], on["effortLabel"]), ("high", "on"))

    def test_fast_sets_priority_only_for_this_gpt_session(self):
        self.cfg["model"] = "gpt-5"
        self.ctl.dir = self.cwd
        self.ctl.lock = RLock()
        self.ctl.busy = False
        path = self.cwd / "config.json"
        path.write_text(json.dumps(self.cfg))
        self.assertTrue(self.dispatch(OPTIONS + "set_fast", enabled=True)["_freehandTern"]["fastEnabled"])
        self.assertEqual(self.cfg["service_tier"], "priority")
        self.assertEqual(json.loads(path.read_text())["service_tier"], "priority")
        self.assertFalse(self.dispatch(OPTIONS + "set_fast", enabled=False)["_freehandTern"]["fastEnabled"])
        self.assertIsNone(json.loads(path.read_text())["service_tier"])
        self.cfg["provider"] = "anthropic"
        with self.assertRaises(acp.RpcError):
            self.dispatch(OPTIONS + "set_fast", enabled=True)

    def test_prompt_command_catalog_respects_project_trust(self):
        names = settings(self.ctl)["promptCommands"]
        self.assertTrue({"/init", "/review", "/manual"} <= set(names))
        self.assertNotIn("/project", names)
        self.cfg["project_instructions"] = True
        self.assertIn("/project", settings(self.ctl)["promptCommands"])

    def test_skills_respect_project_trust(self):
        self.assertEqual(self.dispatch(OPTIONS + "skills"), {"skills": [{"name": "manual", "description": "A test skill"}]})
        self.cfg["project_instructions"] = True
        listed = self.dispatch(OPTIONS + "skills")["skills"]
        self.assertEqual([item["name"] for item in listed], ["manual", "project"])

    def test_skill_prompt_is_expanded_and_keeps_arguments_and_attachments(self):
        image = {"type": "image", "data": "test"}
        for text in ("/manual task", "/skill manual task"):
            with self.subTest(text=text):
                self.dispatch("session/prompt", prompt=[{"type": "text", "text": text}, image])
                blocks = self.conv.prompt.call_args.args[1]
                self.assertIn("task", blocks[0]["text"])
                self.assertIn(str(self.skill), blocks[0]["text"])
                self.assertIs(blocks[1], image)

    def test_untrusted_skill_is_not_resolved_and_absolute_paths_pass_through(self):
        with self.assertRaises(acp.RpcError):
            self.dispatch("session/prompt", prompt=[{"type": "text", "text": "/skill project task"}])
        prompt = [{"type": "text", "text": "/tmp/file is the input"}]
        self.dispatch("session/prompt", prompt=prompt)
        self.assertIs(self.conv.prompt.call_args.args[1], prompt)

    def test_user_command_and_literal_escape(self):
        personal = self.home / "commands" / "sample.md"
        personal.parent.mkdir()
        personal.write_text("---\ndescription: Example\n---\nRun the sample on $ARGUMENTS.")
        self.dispatch("session/prompt", prompt=[{"type": "text", "text": "/sample input"}])
        blocks = self.conv.prompt.call_args.args[1]
        self.assertEqual(blocks[0]["text"], "Run the sample on input.")
        prompt = [{"type": "text", "text": " /sample input"}]
        self.dispatch("session/prompt", prompt=prompt)
        self.assertIs(self.conv.prompt.call_args.args[1], prompt)

    def test_follow_up_uses_controller_mode_and_acknowledges_queue_id(self):
        self.ctl.lock = RLock()
        self.ctl.busy, self.ctl.stopping, self.conv.active = True, False, True
        self.ctl.waiting = [{"id": "queue-1"}]
        self.ctl.send = Mock()
        self.ctl.unqueue = Mock()
        self.conv.update = Mock()
        for mode in ("queue", "steer"):
            self.dispatch(OPTIONS + "follow_up", mode=mode, prompt=[{"type": "text", "text": "follow up"}])
            self.ctl.send.assert_called_with("follow up", [], mode=mode)
            self.conv.update.assert_called_with(sessionUpdate=OPTIONS + "queued", requestId=1, queueId="queue-1")
        self.dispatch(OPTIONS + "unqueue", queueId="queue-1")
        self.ctl.unqueue.assert_called_once_with("", "queue-1")
        self.conv.update.assert_called_with(sessionUpdate=OPTIONS + "unqueued", queueId="queue-1")

    def test_follow_up_does_not_start_a_turn_after_the_active_turn_ends(self):
        self.ctl.lock = RLock()
        self.ctl.busy, self.ctl.stopping = False, False
        self.ctl.send = Mock()
        with self.assertRaises(acp.RpcError):
            self.dispatch(OPTIONS + "follow_up", mode="queue", prompt=[{"type": "text", "text": "follow up"}])
        self.ctl.send.assert_not_called()
