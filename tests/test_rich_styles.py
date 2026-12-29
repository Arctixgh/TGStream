import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from pyrogram import types
from pyrogram.errors import MessageIdInvalid

from tgstream.handlers import status as status_mod
from tgstream.utils.rich_styles import (
    CODE,
    CONCAT,
    FOOTER,
    H,
    KV_ROW,
    MESSAGE,
    P,
    TABLE,
    edit_rich,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestRichStyleResponses(unittest.TestCase):
    def test_edit_rich_ignores_deleted_or_invalid_message_edits(self):
        async def run():
            message = SimpleNamespace(
                edit_text=AsyncMock(side_effect=MessageIdInvalid("invalid"))
            )
            return await edit_rich(message, "updated")

        self.assertIsNone(asyncio.run(run()))

    def test_no_direct_plain_text_send_reply_edit_outside_rich_helpers(self):
        disallowed = {"reply_text", "edit_text", "send_message", "edit_message_text"}
        violations = []

        for folder in ("handlers", "helpers", "utils"):
            for path in (REPO_ROOT / "tgstream" / folder).glob("*.py"):
                if path.name == "rich_styles.py":
                    continue
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        if node.func.attr in disallowed:
                            violations.append(f"{path.name}:{node.lineno} calls .{node.func.attr}()")

        self.assertEqual(violations, [], f"Direct non-rich calls found: {violations}")

    def test_rich_message_builder_structure(self):
        msg = MESSAGE(
            H("📺 Test", size=2),
            P(CONCAT("Status: ", CODE("OK"))),
            TABLE("Info", [KV_ROW("Key", CODE("Val"))], bordered=True, compact=True),
            FOOTER("TG Stream"),
        )
        self.assertIsInstance(msg, types.InputRichMessage)
        self.assertEqual(len(msg.blocks), 4)

    def test_playback_commands_emit_rich_table_without_buttons(self):
        cid = -100444

        class _FakeCtrl:
            def __init__(self):
                self.playlist_managers = {cid: SimpleNamespace(channel_name="Demo Ch")}
                self.playlist_players = {cid: SimpleNamespace(get_current=lambda: 202)}
                self.last_client = {cid: 4}
                self.paused = False

            def pause(self, _cid):
                self.paused = True

            def resume(self, _cid):
                self.paused = False

            def next_video(self, _cid):
                pass

            def previous_video(self, _cid):
                pass

            def skip(self, _cid):
                pass

            def play_now(self, _cid, msg_id):
                return msg_id == 202

            def status(self, _cid):
                return {
                    "controller": {"running": True, "paused": self.paused},
                    "stream": {"running": True, "msg_id": 202, "duration": 100.0},
                    "playback": {"duration_sec": 100.0, "elapsed_sec": 20.0, "remaining_sec": 80.0, "ends_at_ts": None},
                    "playlist": {"channel_name": "Demo Ch"},
                    "player": {"current_index": 1, "playlist_size": 5, "current_id": 202, "next_id": 203},
                }

        fake_ctrl = _FakeCtrl()
        captured = []

        async def _capture_reply(_msg, content, reply_markup=None):
            captured.append(content)

        async def run():
            with (
                patch.object(status_mod, "controller", fake_ctrl),
                patch.object(status_mod, "reply_rich", AsyncMock(side_effect=_capture_reply)),
            ):
                await status_mod.pause_cmd.__wrapped__(None, SimpleNamespace(text=f"/pause {cid}"))
                await status_mod.resume_cmd.__wrapped__(None, SimpleNamespace(text=f"/resume {cid}"))
                await status_mod.next_cmd.__wrapped__(None, SimpleNamespace(text=f"/next {cid}"))
                await status_mod.prev_cmd.__wrapped__(None, SimpleNamespace(text=f"/prev {cid}"))
                await status_mod.skip_cmd.__wrapped__(None, SimpleNamespace(text=f"/skip {cid}"))
                await status_mod.jump_cmd.__wrapped__(None, SimpleNamespace(text=f"/jump {cid} 202"))

        asyncio.run(run())
        self.assertEqual(len(captured), 6)
        for rich_msg in captured:
            self.assertIsInstance(rich_msg, types.InputRichMessage)
            self.assertTrue(any(isinstance(b, types.InputRichBlockTable) for b in rich_msg.blocks))
            self.assertTrue(any(isinstance(b, types.InputRichBlockDetails) for b in rich_msg.blocks))
            self.assertFalse(any(isinstance(b, types.InputRichBlockButtons) for b in rich_msg.blocks))
            self.assertTrue(any(isinstance(b, types.InputRichBlockFooter) for b in rich_msg.blocks))
            # Verify raw TL serialization of DETAILS + TABLE blocks succeeds
            raw_blocks = rich_msg.write()
            self.assertTrue(raw_blocks)


if __name__ == "__main__":
    unittest.main()
