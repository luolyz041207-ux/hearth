import unittest

from hearth.adapters import response_mode


class ResponseModeTest(unittest.TestCase):
    def test_smalltalk_is_fast(self):
        for text in ["早上好", "谢谢你们", "讲个笑话", "hello", "今天开心吗"]:
            self.assertEqual(response_mode({"text": text}), "chat", text)

    def test_engineering_and_sensitive_actions_keep_task_capabilities(self):
        for text in ["修复网关", "检查 http://127.0.0.1:7800/", "部署代码", "删除旧数据库", "分析报错",
                     "给所有人放权，放到和她们自己客户端一样的权限", "把所有的授权开齐了给她"]:
            self.assertEqual(response_mode({"text": text}), "task", text)

    def test_discussing_permissions_does_not_grant_task_tools(self):
        for text in ["你们的权限和客户端一样吗", "你们在群里的权限比较低吗"]:
            self.assertEqual(response_mode({"text": text}), "chat", text)

    def test_manual_selection_overrides_heuristic(self):
        self.assertEqual(response_mode({"text": "聊聊网络", "mode": "chat"}), "chat")
        self.assertEqual(response_mode({"text": "你好", "mode": "task"}), "task")
