"""单实例互斥自检：同一进程内两次 CreateMutexW 也会拿到 ALREADY_EXISTS，
所以可以直接验内核对象语义，不需要起两个进程。"""
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import single_instance as S


@unittest.skipIf(sys.platform != "win32", "仅 Windows")
class SingleInstanceTest(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex
        self.mutex = patch.object(S, "MUTEX_NAME", "Local\\Hearth.Test." + suffix)
        self.event = patch.object(S, "EVENT_NAME", "Local\\Hearth.Test.Show." + suffix)
        self.mutex.start()
        self.event.start()
        self.addCleanup(self.event.stop)
        self.addCleanup(self.mutex.stop)

    def test_second_acquire_detects_first(self):
        first, h = S.try_acquire()
        self.addCleanup(S._win.k32.CloseHandle, h)
        self.assertTrue(first, "第一个实例应拿到锁")
        again, h2 = S.try_acquire()
        self.addCleanup(S._win.k32.CloseHandle, h2)
        self.assertFalse(again, "同名互斥体已存在，第二个应判为已有实例")

    def test_signal_wakes_listener(self):
        _, handle = S.try_acquire()
        self.addCleanup(S._win.k32.CloseHandle, handle)
        hit = []
        S.listen_show_event(lambda: hit.append(1))
        time.sleep(0.2)
        self.assertTrue(S.signal_existing())
        for _ in range(30):
            if hit:
                break
            time.sleep(0.1)
        self.assertEqual(hit, [1], "第二实例 SetEvent 后，第一实例的回调应被触发一次")


if __name__ == "__main__":
    unittest.main(verbosity=2)
