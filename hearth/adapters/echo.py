"""演示与测试用的成员。echo 会立刻回一句（明确标着是演示），silent 只签收不回话。"""

from . import Adapter, Result


class Echo(Adapter):
    kind = "echo"
    label = "演示成员"

    def deliver(self, message, context):
        # 演示成员本来就没有模型；回的话写明是演示，不冒充任何人
        return Result(True, "replied", "演示成员", reply=f"（演示回声）收到第 {message['id']} 条：{message['text'][:60]}")


class Silent(Adapter):
    kind = "silent"
    label = "只签收"

    def __init__(self, member, cfg, workdir):
        super().__init__(member, cfg, workdir)
        if self.external_poll():
            self.label = "外部轮询"

    def external_poll(self):
        return bool(self.opt.get("external_poll"))

    def deliver(self, message, context):
        if self.external_poll():
            return Result(True, "accepted-unverified",
                          "未送入原生会话；消息只在房间可见，等待她自己的外部轮询，尚未确认原生收到")
        return Result(True, "delivered", "已送到，等她自己回")

    def health(self):
        if self.external_poll():
            return "warn", "无原生实时通道；仅靠外部轮询，原生在线状态未知"
        return super().health()
