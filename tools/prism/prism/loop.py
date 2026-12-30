"""A bounded, replayable action loop. Only the coordinator commits observations."""
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable


@dataclass
class Action:
    agent: str
    name: str
    message: str
    execute: Callable
    observe: Callable


@dataclass
class Result:
    status: str
    state: dict
    events: list


class Loop:
    """Dispatch a small wave of read-only tools, then durably record its outputs."""

    def __init__(self, spec, state, checkpoint, sleep=time.sleep, clock=time.monotonic, automatic=False):
        self.state = state
        self.clock, self.sleep = clock, sleep
        self.started = clock()
        attempt = state.get("attempt", {})
        if not automatic or not attempt:
            attempt = dict(number=attempt.get("number", 0) + 1, start_steps=state["steps"],
                           max_steps=spec["max_steps"], timeout=spec["timeout"],
                           remaining_steps=spec["max_steps"], remaining_ms=spec["timeout"] * 1000,
                           retries={})
        state["attempt"] = attempt
        self.remaining = attempt["remaining_steps"]
        self.deadline = self.started + attempt["remaining_ms"] / 1000
        self.previous = state.get("duration_ms", 0)
        self.checkpoint = checkpoint
        self.events = []
        self.buffer = []
        self.attempts = attempt["retries"]

    def seconds_left(self):
        return max(0, self.deadline - self.clock())

    def _elapsed(self):
        return self.previous + round(1000 * (self.clock() - self.started))

    def log(self, agent, action, message, data=None):
        self.buffer.append(dict(agent=agent, action=action, message=message, data=data or {},
                                at=datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                                elapsed_ms=self._elapsed()))

    def _save(self, status):
        self.state["duration_ms"] = self._elapsed()
        self.state["attempt"].update(remaining_steps=self.remaining, remaining_ms=int(self.seconds_left() * 1000))
        if self.checkpoint:
            self.checkpoint(self.state, self.buffer, status)
        self.events.extend(self.buffer)
        self.buffer = []
        return Result(status, self.state, self.events)

    def _pause(self, reason, outstanding=()):
        self.state.update(error=reason, verdict="pending")
        self.log("runtime", "pause", reason, {"unfinished": list(outstanding)})
        return self._save("paused")

    def _failed(self, action, exc):
        key = action.agent + "." + action.name
        tries = self.attempts.get(key, 0) + 1
        self.attempts[key] = tries
        info = dict(agent=action.agent, tool=action.name, attempt=tries,
                    phase=self.state["phase"], exception=type(exc).__name__)
        if isinstance(exc, OSError) and tries <= 2:
            delay = 0.05 * 2 ** (tries - 1)
            self.log(action.agent, "retry", "工具暂时不可用，等待重试。", dict(info, delay_ms=round(delay * 1000)))
            return delay
        # Never put exception messages, process environment or stack locals in a user trace.
        reason = "{} 的 {} 执行失败（{}），已移入死信队列。".format(action.agent, action.name, type(exc).__name__)
        self.state.update(error=reason, failure=info, verdict="pending")
        self.log("runtime", "dead", reason, info)
        return 0

    def drive(self, decide):
        pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="prism-tool")
        try:
            while self.state["phase"] != "done":
                if self.remaining <= 0:
                    return self._pause("本次步数预算已耗尽，可从检查点继续。")
                if not self.seconds_left():
                    return self._pause("本次时间预算已耗尽，可从检查点继续。")
                actions = decide()[:min(self.remaining, 2)]
                if not actions:
                    raise RuntimeError("运行时未产生可执行动作。")
                self.remaining -= len(actions)
                self.state["steps"] += len(actions)
                # Reserve steps before dispatch. A worker crash cannot replenish the allowance.
                if self.checkpoint:
                    self._save("running")
                if not self.seconds_left():
                    return self._pause("本次时间预算已耗尽，可从检查点继续。")
                futures = [pool.submit(action.execute) for action in actions]
                complete, pending = wait(futures, timeout=self.seconds_left())
                if pending or self.clock() > self.deadline:
                    for future in pending:
                        future.cancel()
                    # Drop the whole late wave, including a verifier's uncommitted result.
                    return self._pause("本次时间预算已耗尽，可从检查点继续。",
                                       [a.agent + "." + a.name for a in actions])
                delay = 0
                # Stable ordering makes concurrent results reproducible across runs.
                for action, future in zip(actions, futures):
                    try:
                        observation = action.observe(future.result())
                    except Exception as exc:
                        delay = max(delay, self._failed(action, exc))
                    else:
                        self.attempts.pop(action.agent + "." + action.name, None)
                        self.log(action.agent, action.name, action.message, observation)
                if self.state.get("failure"):
                    return self._save("dead")
                if self.state["phase"] == "done":
                    return self._save("completed")
                self._save("running")
                if delay:
                    self.sleep(min(delay, self.seconds_left()))
            return self._save("completed")
        finally:
            # Tools are side-effect free. No timed-out future can write a checkpoint.
            pool.shutdown(wait=False)
