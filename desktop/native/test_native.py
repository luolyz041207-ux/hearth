"""Qt integration tests using two temporary rooms and the actual Hearth HTTP API."""

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog

from hearth_native import app_icon
from room_api import Endpoint, RoomClient, SseDecoder
from transfers import FilePreview
from window import MainWindow

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from hearth.config import Config, Member
from hearth.guard import CodeGuard
from hearth.server import Room, make_handler


class SseTests(unittest.TestCase):
    def test_heartbeat_and_split_unicode_frames(self):
        decoder = SseDecoder()
        row = {"id": 4, "text": "接到啦"}
        frame = b"retry: 2000\r\n\r\n: ping\r\n\r\ndata: " + json.dumps(
            row, ensure_ascii=False).encode() + b"\r\n\r\n"
        messages = []
        for byte in frame:
            messages += decoder.feed(bytes([byte]))
        self.assertEqual(messages, [row])


class NativeRoomTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.rooms = {}
        endpoints = []
        for room_id, name in (("family", "小满"), ("company", "Claude")):
            base = self.tmp / room_id
            root = base / "code"
            root.mkdir(parents=True)
            owner = "主人"
            cfg = Config(host="127.0.0.1", port=0, room_id=room_id, room_title=room_id,
                         room_subtitle="Isolated native test", owner=owner, reply_timeout=4,
                         context_messages=5, post_token="test-" + room_id, data_dir=base / "data",
                         members=[Member(name, name[0], "#d98b4a", "echo")])
            room = Room(cfg)
            room.guard = CodeGuard(root, cfg.data_dir)
            (cfg.data_dir / "code-approval").mkdir(parents=True, exist_ok=True)
            room.start(background=False)
            room.emit({"from": name, "kind": "say", "text": "Existing " + room_id})
            http = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(room))
            thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
            thread.start()
            self.rooms[room_id] = room
            self.addCleanup(http.server_close)
            self.addCleanup(http.shutdown)
            endpoints.append(Endpoint(room_id, http.server_port, cfg.post_token))
        self.endpoints = endpoints
        settings = QSettings(str(self.tmp / "test.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(endpoints, settings, app_icon(), use_tray=False)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.addCleanup(self.window.close)
        self.window.show()
        self.window.start()
        self.await_(lambda: all(p.connected for p in self.window.pages.values()))

    def await_(self, predicate, timeout=7000):
        for _ in range(timeout // 20):
            if predicate():
                return
            QTest.qWait(20)
        self.assertTrue(predicate(), "Native client did not reach the expected state")

    def test_switch_drafts_deliver_with_attachment_download_and_separate_room(self):
        family = self.window.pages["family"]
        company = self.window.pages["company"]
        rect = self.window.geometry()
        self.assertEqual(list(self.window.cards), ["family", "company"])
        family.input.setPlainText("@小满 hello from native")
        doc = self.tmp / "read-me.txt"
        doc.write_bytes(b"native test document")
        family.stage_files([str(doc)])
        self.assertFalse(family.send_btn.isEnabled())
        QTest.mouseClick(self.window.cards["company"], Qt.MouseButton.LeftButton)
        self.assertIs(self.window.stack.currentWidget(), company)
        self.assertEqual(company.input.toPlainText(), "")
        self.assertEqual(company.attachments, [])
        company.input.setPlainText("@Claude company-only draft")
        QTest.mouseClick(self.window.cards["family"], Qt.MouseButton.LeftButton)
        self.assertEqual(family.input.toPlainText(), "@小满 hello from native")
        self.assertEqual(self.window.geometry(), rect)
        family.scope_check.setChecked(True)
        family.secret_check.setChecked(True)
        self.assertTrue(family.send_btn.isEnabled())
        family.mode.setCurrentIndex(family.mode.findData("chat"))
        QTest.mouseClick(family.send_btn, Qt.MouseButton.LeftButton)
        self.await_(lambda: any(m.get("reply_to") and m.get("from") == "小满" and m.get("kind") == "say"
                                for m in family.timeline.records.values()))
        owner = next(m for m in family.timeline.records.values() if m.get("from") == "主人"
                     and m.get("kind") == "say")
        self.assertEqual(owner["mode"], "chat")
        self.assertEqual(len(owner["file_ids"]), 1)
        self.assertEqual(len(self.rooms["company"].store.after(0)), 1)
        self.assertEqual(company.input.toPlainText(), "@Claude company-only draft")
        self.assertEqual(family.input.toPlainText(), "")
        file_id = owner["file_ids"][0]
        preview = FilePreview(family, family.client, {"id": file_id})
        self.await_(lambda: preview.text.toPlainText() == "native test document")
        target = self.tmp / "downloaded.txt"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            preview._download()
        self.await_(target.exists)
        self.assertEqual(target.read_bytes(), doc.read_bytes())
        preview.reject()
        if output := os.environ.get("HEARTH_NATIVE_TEST_SNAPSHOT"):
            self.window.grab().save(output)

    def test_reconnect_recovers_gap_once_and_rejects_wrong_room(self):
        company = self.window.pages["company"]
        company.client._stream.abort()
        self.await_(lambda: not company.connected)
        event = self.rooms["company"].emit({"from": "Claude", "kind": "say", "text": "Offline interval"})
        self.await_(lambda: company.connected and event["id"] in company.timeline.records)
        self.assertEqual(len(company.timeline.records), 2)
        wrong = RoomClient(Endpoint("company", self.endpoints[0].port), self.window)
        self.addCleanup(wrong.stop)
        seen = []
        wrong.connection.connect(lambda ready, message: seen.append((ready, message)))
        wrong.start()
        self.await_(lambda: any("另一个房间" in msg for _, msg in seen))
        self.assertFalse(wrong.online)
        self.assertEqual(wrong.info, {})

    def test_one_shot_approval_uses_room_owner_and_does_not_open_auto_window(self):
        family = self.window.pages["family"]
        room = self.rooms["family"]
        (self.tmp / "family" / "code" / "README.md").write_text("Pending native test", encoding="utf-8")
        family.refresh_status()
        self.await_(lambda: bool(family.code_diff.get("added")))
        self.assertFalse(family.approval.isHidden())
        with patch("window.confirmation", return_value=True), patch.object(room, "_spawn_restart"):
            family.code_action("approve")
            self.await_(lambda: room.guard.manifest().get("approved_by") == "主人")
        self.assertFalse(room.guard.auto_window().get("active"))
        self.assertNotEqual(self.rooms["company"].guard.manifest().get("approved_by"), "主人")


    def test_l2d_panel_opens_only_for_mapped_members(self):
        family = self.window.pages["family"]
        family.open_l2d("小满")  # 无皮成员：不开 dock
        QTest.qWait(120)
        self.assertIsNone(self.window.l2d_dock)
        family.open_l2d("青柠")  # 有皮成员：dock 出现且 URL 指向她的模型
        self.await_(lambda: self.window.l2d_dock is not None and not self.window.l2d_dock.isHidden())
        self.assertIn("char=青柠", self.window.l2d_view.url().toString())
        self.assertEqual(self.window.l2d_title.text(), "青柠")

if __name__ == "__main__":
    unittest.main()
