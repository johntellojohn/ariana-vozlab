"""Atomic conversation history manager preventing orphan tool_calls across truncations and interruptions."""

from __future__ import annotations

import json
from typing import Any


class ConversationHistory:
    """Maintains OpenAI-compatible chat turns without splitting tool_call blocks."""

    def __init__(self, *, max_messages: int = 40, compact_tool_chars: int = 1200) -> None:
        self._messages: list[dict[str, Any]] = []
        self._max_messages = max(12, int(max_messages))
        self._compact_tool_chars = max(300, int(compact_tool_chars))
        self._pending_tool_ids: set[str] = set()

    def clear(self) -> None:
        self._messages.clear()
        self._pending_tool_ids.clear()

    def append_user(self, content: str) -> None:
        clean = (content or "").strip()
        if not clean:
            return
        self.reconcile_incomplete_tools("interrupted_by_user_speech")
        self._messages.append({"role": "user", "content": clean})

    def append_assistant_text(self, content: str) -> None:
        clean = (content or "").strip()
        if not clean:
            return
        self._messages.append({"role": "assistant", "content": clean})

    def append_assistant_tool_calls(
        self,
        *,
        content: str | None,
        tool_calls: list[dict[str, Any]],
    ) -> None:
        if not tool_calls:
            if content:
                self.append_assistant_text(content)
            return

        self.reconcile_incomplete_tools("superseded_by_new_tool_batch")
        msg: dict[str, Any] = {
            "role": "assistant",
            "content": content or None,
            "tool_calls": list(tool_calls),
        }
        self._messages.append(msg)
        for tc in tool_calls:
            tc_id = str(tc.get("id") or "").strip()
            if tc_id:
                self._pending_tool_ids.add(tc_id)

    def append_tool_output(self, *, call_id: str, output: str, tool_name: str = "") -> bool:
        cid = (call_id or "").strip()
        if not cid:
            return False

        if cid not in self._pending_tool_ids and not self._has_tool_call_in_tail_block(cid):
            return False

        tool_msg: dict[str, Any] = {
            "role": "tool",
            "tool_call_id": cid,
            "content": str(output or ""),
        }
        if tool_name.strip():
            tool_msg["name"] = tool_name.strip()

        self._messages.append(tool_msg)
        self._pending_tool_ids.discard(cid)
        return True

    def has_pending_tools(self) -> bool:
        return len(self._pending_tool_ids) > 0

    def pending_tool_ids(self) -> set[str]:
        return set(self._pending_tool_ids)

    def reconcile_incomplete_tools(self, reason: str = "cancelled_or_interrupted") -> None:
        """Ensure no assistant(tool_calls) message lacks matching role='tool' responses."""
        if not self._pending_tool_ids:
            return

        # Find the last assistant message that initiated tool_calls.
        last_tc_idx: int | None = None
        for idx in range(len(self._messages) - 1, -1, -1):
            msg = self._messages[idx]
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                last_tc_idx = idx
                break

        if last_tc_idx is None:
            self._pending_tool_ids.clear()
            return

        answered_after = any(
            m.get("role") == "tool" for m in self._messages[last_tc_idx + 1 :]
        )
        if not answered_after:
            # No outputs arrived at all -> drop the incomplete assistant tool_calls turn cleanly.
            del self._messages[last_tc_idx]
            self._pending_tool_ids.clear()
            return

        # Some outputs arrived -> fill missing ones synthetically so the batch stays valid.
        for tc in self._messages[last_tc_idx].get("tool_calls") or []:
            tc_id = str(tc.get("id") or "").strip()
            if tc_id and tc_id in self._pending_tool_ids:
                fn_name = str(((tc.get("function") or {}).get("name")) or "").strip()
                tool_msg: dict[str, Any] = {
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "content": json.dumps({"ok": False, "cancelled": True, "reason": reason}),
                }
                if fn_name:
                    tool_msg["name"] = fn_name
                self._messages.append(tool_msg)
        self._pending_tool_ids.clear()

    def build_window(self, max_messages: int | None = None) -> list[dict[str, Any]]:
        """Return a valid message slice that never splits an assistant(tool_calls)+tool block."""
        self.reconcile_incomplete_tools("reconciled_before_llm")
        limit = max(6, int(max_messages or self._max_messages))
        blocks = self._group_atomic_blocks()
        if not blocks:
            return []

        selected: list[list[dict[str, Any]]] = []
        msg_count = 0
        for block in reversed(blocks):
            if selected and msg_count + len(block) > limit:
                break
            selected.append(block)
            msg_count += len(block)

        selected.reverse()

        # Compact oversized old tool JSON payloads (keep last 2 blocks full fidelity).
        compact_cutoff = max(0, len(selected) - 2)
        window: list[dict[str, Any]] = []
        for b_idx, block in enumerate(selected):
            for msg in block:
                if (
                    b_idx < compact_cutoff
                    and msg.get("role") == "tool"
                    and isinstance(msg.get("content"), str)
                    and len(msg["content"]) > self._compact_tool_chars
                ):
                    compacted = dict(msg)
                    compacted["content"] = msg["content"][: self._compact_tool_chars] + "...[truncated]"
                    window.append(compacted)
                else:
                    window.append(dict(msg))
        return window

    def _has_tool_call_in_tail_block(self, call_id: str) -> bool:
        for msg in reversed(self._messages):
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                return any(str(tc.get("id") or "") == call_id for tc in msg["tool_calls"])
            if msg.get("role") == "user":
                break
        return False

    def _group_atomic_blocks(self) -> list[list[dict[str, Any]]]:
        blocks: list[list[dict[str, Any]]] = []
        idx = 0
        total = len(self._messages)
        while idx < total:
            msg = self._messages[idx]
            role = msg.get("role")
            if role == "assistant" and msg.get("tool_calls"):
                expected_ids = {
                    str(tc.get("id") or "").strip()
                    for tc in (msg.get("tool_calls") or [])
                    if str(tc.get("id") or "").strip()
                }
                block = [msg]
                idx += 1
                while idx < total and self._messages[idx].get("role") == "tool":
                    block.append(self._messages[idx])
                    idx += 1
                found_ids = {
                    str(m.get("tool_call_id") or "").strip()
                    for m in block[1:]
                }
                # Only keep valid complete tool blocks.
                if expected_ids and expected_ids.issubset(found_ids):
                    blocks.append(block)
                continue

            if role == "tool":
                # Defensive guard: skip stray orphan tool messages if any ever existed.
                idx += 1
                continue

            blocks.append([msg])
            idx += 1
        return blocks
