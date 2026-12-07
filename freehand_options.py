import json
import re

from freehand import acp, control, session, tui, ui, usercommands
from freehand.connections import DiscoveryGuidance


def supports_fast(cfg: dict) -> bool:
    model = str(cfg.get("model") or "").rsplit("/", 1)[-1].lower()
    return cfg.get("provider", "openai-responses") == "openai-responses" and model.startswith("gpt-")


def set_fast(ctl: control.Controller, enabled: bool) -> None:
    # Controller.configure only accepts a fixed set of keys. Persist this in
    # the session config, without changing the defaults for other sessions.
    with ctl.lock:
        if ctl.busy or ctl.locked_elsewhere():
            raise acp.RpcError(-32000, "Wait for the current Freehand turn to finish.")
        if not supports_fast(ctl.agent.cfg):
            raise acp.RpcError(-32602, "Fast mode requires a GPT model using OpenAI Responses.")
        path = ctl.dir / "config.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg["service_tier"] = "priority" if enabled else None
        session._atomic_write_json(path, cfg)
        ctl.agent.cfg["service_tier"] = cfg["service_tier"]


def settings(ctl: control.Controller) -> dict[str, object]:
    cfg = ctl.agent.cfg
    levels = session.model_efforts(cfg)
    effort = cfg.get("reasoning_effort")
    return {"model": cfg.get("model"), "effort": effort, "efforts": levels,
            "effortLabel": ui.effort_label(effort, levels) if levels and effort else None,
            "fastSupported": supports_fast(cfg), "fastEnabled": cfg.get("service_tier") == "priority",
            "followUps": True, "commands": list(ui.COMMANDS), "aliases": ui.ALIASES,
            "promptCommands": ["/" + command["name"] for command in usercommands.available(
                ctl.cwd, project=cfg.get("project_instructions", True) is not False,
                taken=(*ui.COMMANDS, *ui.ALIASES, "/switch", "/tui"))]}


OPTIONS = "_freehand_tern/"


def skills(ctl: control.Controller) -> list[dict[str, str]]:
    return session.skills(ctl.cwd, project=ctl.agent.cfg.get("project_instructions", True) is not False)


def expand_skill(ctl: control.Controller, prompt: object) -> object:
    """Resolve a user-invoked skill without treating arbitrary slash text as a file path."""
    if not isinstance(prompt, list) or not prompt or not isinstance(prompt[0], dict):
        return prompt
    block = prompt[0]
    original = block.get("text") if block.get("type") == "text" else None
    if not isinstance(original, str) or not original.startswith("/"):
        return prompt
    command, *args = original.split(maxsplit=1)
    explicit = command == "/skill"
    if explicit and not args:
        raise acp.RpcError(-32602, "Use /skill <name> [instructions], or /skills to list available skills.")
    name = args[0].split(maxsplit=1)[0] if explicit else command[1:]
    if not explicit and (not name or "/" in name):
        return prompt
    if not explicit:
        normalized = command + (f" {args[0]}" if args else "")
        expanded = usercommands.expand(ctl.cwd, normalized,
                                       project=ctl.agent.cfg.get("project_instructions", True) is not False,
                                       taken=(*ui.COMMANDS, *ui.ALIASES, "/switch", "/tui"))
        if expanded:
            return [{**block, "text": expanded}, *prompt[1:]]
        if re.fullmatch(r"/[a-z0-9_-]+", command):
            raise acp.RpcError(-32602, f"No command {command}. /help lists commands; a space first sends it as text.")
        return prompt
    skill = next((item for item in skills(ctl) if item["name"] == name), None)
    if skill is None:
        raise acp.RpcError(-32602, "Skill not found. Use /skills to list available skills.")
    expanded = (f"{original}\n\nI explicitly invoked the {name} skill. Read its SKILL.md at "
                f"{json.dumps(skill['path'], ensure_ascii=False)} and follow it, using any text after "
                "the skill name as my instructions.")
    return [{**block, "text": expanded}, *prompt[1:]]


class Conversation(acp.Conversation):
    def event(self, event: dict[str, object]) -> None:
        if event.get("type") != "block_end":
            super().event(event)
        else:
            with self.lock:
                if self.active:
                    self.update(sessionUpdate=OPTIONS + "block_end")

    def text(self, kind: str, text: str) -> None:
        super().text(kind, text)
        if not self.active and kind == "agent_thought_chunk" and text:
            # Replay delivers a complete saved thought, not a live delta.
            self.update(sessionUpdate=OPTIONS + "block_end")


class Server(acp.Server):
    def dispatch(self, method: str, params: dict[str, object], rid: object) -> dict[str, object]:
        if method in ("session/new", "session/load"):
            result = super().dispatch(method, params, rid)
            sid = result.get("sessionId") or acp.string(params, "sessionId")
            conv = self.sessions[sid]

            def deliver(event: dict[str, object]) -> None:
                if event.get("type") == "user" and event.get("queue_id"):
                    conv.update(sessionUpdate="_freehand_tern/delivered", queueId=event["queue_id"])

            conv.ctl.listeners.append(deliver)
            return {**result, "_freehandTern": settings(conv.ctl)}
        if method == "session/prompt" and self.initialized:
            conv = self.sessions.get(acp.string(params, "sessionId"))
            if conv is not None and not conv.active:
                params = {**params, "prompt": expand_skill(conv.ctl, params.get("prompt"))}
        if method == OPTIONS + "sessions" and self.initialized:
            current = acp.string(params, "sessionId")
            return {"sessions": [
                {"id": row["path"].name, "title": row.get("title") or row["path"].name, "cwd": row["cwd"]}
                for row in session.all_sessions()
                if row["path"].name != current and not row["path"].is_symlink() and row.get("cwd")
            ]}
        options = ("models", "set_model", "cycle_effort", "set_fast", "skills", "help", "follow_up", "unqueue")
        if method not in {OPTIONS + name for name in options} or not self.initialized:
            return super().dispatch(method, params, rid)
        conv = self.sessions.get(acp.string(params, "sessionId"))
        if conv is None:
            raise acp.RpcError(-32602, "Unknown sessionId.")
        if method == OPTIONS + "help":
            return {"groups": ui.COMMAND_GROUPS, "keys": tui.SHORTCUTS}
        if method in (OPTIONS + "follow_up", OPTIONS + "unqueue"):
            return self.follow_up(conv, method, params, rid)
        if conv.active or conv.ctl.locked_elsewhere():
            raise acp.RpcError(-32000, "Wait for the current Freehand turn to finish.")
        if method == OPTIONS + "skills":
            return {"skills": [{"name": item["name"], "description": item["description"]}
                               for item in sorted(skills(conv.ctl), key=lambda item: item["name"].casefold())]}
        if method == OPTIONS + "set_fast":
            enabled = params.get("enabled")
            if type(enabled) is not bool:
                raise acp.RpcError(-32602, "Fast mode must be on or off.")
            set_fast(conv.ctl, enabled)
            return {"_freehandTern": settings(conv.ctl)}
        if method == OPTIONS + "cycle_effort":
            cfg = conv.ctl.agent.cfg
            levels = session.model_efforts(cfg)
            if len(levels) > 1:
                current = cfg.get("reasoning_effort")
                next_level = (levels.index(current) + 1) % len(levels) if current in levels else 0
                conv.ctl.configure("reasoning_effort", levels[next_level])
            return {"_freehandTern": settings(conv.ctl)}
        if method == OPTIONS + "models":
            try:
                return {"models": ui.offered_models(conv.ctl.agent.cfg)}
            except (DiscoveryGuidance, LookupError):
                return {"models": []}
        model = acp.string(params, "modelId").strip()
        if not model or len(model) > 256 or not model.isprintable() or any(c.isspace() for c in model):
            raise acp.RpcError(-32602, "Enter a valid model ID.")
        conv.ctl.configure("model", model)
        return {"_freehandTern": settings(conv.ctl)}


    def follow_up(self, conv: acp.Conversation, method: str, params: dict[str, object], rid: object) -> dict:
        ctl = conv.ctl
        if method == OPTIONS + "follow_up":
            mode = params.get("mode")
            if mode not in ("steer", "queue"):
                raise acp.RpcError(-32602, "Unsupported follow-up mode.")
            draft, images = acp.content(expand_skill(ctl, params.get("prompt")))
            if mode == "steer" and images:
                raise acp.RpcError(-32602, "Images go with a separate turn. Use Option+Q to queue this message.")
            with ctl.lock:
                if not (conv.active and ctl.busy) or ctl.stopping:
                    raise acp.RpcError(-32000, "The turn finished or is stopping. Your message was not sent.")
                ctl.send(draft, images, mode=mode)
                # Announce the ID before releasing the lock, so a fast delivery cannot beat the acknowledgement.
                conv.update(sessionUpdate=OPTIONS + "queued", requestId=rid, queueId=ctl.waiting[-1]["id"])
        else:
            queue_id = acp.string(params, "queueId")
            with ctl.lock:
                try:
                    ctl.unqueue("", queue_id)
                except control.ControlError as exc:
                    raise acp.RpcError(-32000, str(exc)) from exc
                conv.update(sessionUpdate=OPTIONS + "unqueued", queueId=queue_id)
        return {}


if __name__ == "__main__":
    acp.Conversation = Conversation
    acp.Server = Server
    raise SystemExit(acp.run())
