"""Native account UI. Signing in never changes access to existing local rooms."""

import re
from datetime import datetime

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QInputDialog, QLineEdit, QVBoxLayout

from account_client import AccountApi, AccountVault, TOKEN, account_origin
from theme import label
from timeline import button
from transfers import confirmation

ERRORS = {
    "invalid_username": "账号名须为 3–32 位字母、数字、下划线或短横线，首位须为字母或数字。",
    "invalid_password": "密码须为 12–128 个字符，不能全是空白。",
    "invalid_credentials": "账号名或密码不正确。",
    "username_unavailable": "这个账号名不可用，请换一个。",
    "registration_closed": "当前服务未开放注册。",
    "rate_limited": "尝试次数过多，请稍后再试。",
    "server_busy": "账号服务繁忙，请稍后再试。",
    "session_invalid": "登录已失效，请重新登录。",
    "network": "连接不到账号服务。请检查网络后再试。",
    "invalid_response": "账号服务响应无效。",
}
USER_ID = re.compile(r"[0-9a-f]{32}")
USERNAME = re.compile(r"[a-z0-9][a-z0-9_-]{2,31}")


class AccountDialog(QDialog):
    account_changed = Signal(str)

    def __init__(self, parent, origin, root, settings, dev_http=False):
        super().__init__(parent)
        self.setWindowTitle("Hearth 账号")
        self.resize(465, 330)
        self.origin, self.api, self.vault = "", None, None
        self.root, self.settings, self.dev_http = root, settings, dev_http
        self.token = None
        self.user = None
        self.pending = False
        self.creating = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(25, 21, 25, 21)
        layout.setSpacing(10)
        title = label("Hearth 账号")
        title.setObjectName("title")
        layout.addWidget(title)
        layout.addWidget(label("Windows 与手机使用同一个账号。登录不会授权访问任何房间。", muted=True, wrap=True))
        self.status = label(wrap=True)
        self.status.setObjectName("notice")
        layout.addWidget(self.status)
        self.username = QLineEdit()
        self.username.setMaxLength(32)
        self.username.setPlaceholderText("账号名")
        self.username.setAccessibleName("账号名")
        layout.addWidget(self.username)
        self.password = QLineEdit()
        self.password.setMaxLength(256)
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setPlaceholderText("密码")
        self.password.setAccessibleName("密码")
        self.password.returnPressed.connect(self.submit)
        layout.addWidget(self.password)
        self.remember = QCheckBox("在此电脑保留登录")
        self.remember.setChecked(True)
        layout.addWidget(self.remember)
        actions = QHBoxLayout()
        self.toggle = button("创建账号", self.switch_mode)
        self.submit_button = button("登录", self.submit, "send")
        self.retry = button("重新核验", self.refresh)
        self.signout = button("退出本机", lambda: self.logout(False))
        self.signout_all = button("退出所有设备", self.confirm_logout_all)
        self.cancel = button("关闭", self.reject)
        for widget in (self.toggle, self.submit_button, self.retry, self.signout, self.signout_all):
            actions.addWidget(widget)
        actions.addStretch()
        actions.addWidget(self.cancel)
        layout.addLayout(actions)
        self.server = button("设置账号服务地址", self.edit_server)
        layout.addWidget(self.server)
        self.endpoint = label(muted=True, wrap=True)
        layout.addWidget(self.endpoint)
        layout.addStretch()
        if not origin:
            try:
                origin = account_origin(self.settings.value("account/origin", "", type=str), dev_http=self.dev_http)
            except ValueError:
                origin = ""
        self.set_origin(origin)
        if not self.api:
            self.status.setText("尚未配置 Hearth 账号服务。本机聊天室照常使用。")
        self.paint_state()

    def paint_state(self):
        login = bool(self.api and not self.user and not self.token)
        for widget in (self.username, self.password, self.remember, self.toggle, self.submit_button):
            widget.setVisible(login)
            widget.setEnabled(not self.pending)
        self.retry.setVisible(bool(self.token and not self.user))
        self.signout.setVisible(bool(self.token))
        self.signout_all.setVisible(bool(self.user))
        for widget in (self.retry, self.signout, self.signout_all):
            widget.setEnabled(not self.pending)
        self.server.setVisible(not self.token)
        self.server.setEnabled(not self.pending)
        self.account_changed.emit(self.user["username"] if self.user else "")

    def set_origin(self, origin):
        if self.api:
            self.api.deleteLater()
        self.origin = origin
        self.api = AccountApi(origin, self) if origin else None
        self.vault = AccountVault(self.root, origin) if origin else None
        self.endpoint.setText(f"账号服务 · {origin}" if origin else "")

    def edit_server(self):
        if self.pending or self.token:
            return
        value, accepted = QInputDialog.getText(self, "Hearth 账号服务", "填写 HTTPS 来源地址：",
                                               text=self.origin)
        if not accepted:
            return
        try:
            origin = account_origin(value.strip(), dev_http=self.dev_http)
            if not origin:
                raise ValueError("empty account origin")
        except ValueError:
            self.status.setText("地址无效。请填写 HTTPS 来源地址，不含路径、参数或凭据。")
            return
        self.settings.setValue("account/origin", origin)
        self.settings.sync()
        self.set_origin(origin)
        self.status.clear()
        self.restore()
        self.paint_state()

    def reject(self):
        self.password.clear()
        super().reject()

    def switch_mode(self):
        if self.pending:
            return
        self.creating = not self.creating
        self.status.setText("注册密码至少 12 个字符。" if self.creating else "")
        self.submit_button.setText("注册并登录" if self.creating else "登录")
        self.toggle.setText("返回登录" if self.creating else "创建账号")
        self.password.clear()

    def restore(self):
        if self.vault:
            self.token = self.vault.load()
            if self.token:
                self.refresh()

    def refresh(self):
        if not self.api or not self.token or self.pending:
            return
        self.pending = True
        self.status.setText("正在核验登录…")
        self.paint_state()
        self.api.call("me", self._refresh_done, token=self.token)

    def _refresh_done(self, status, data, error):
        self.pending = False
        if status == 401:
            self.forget()
            self.status.setText(ERRORS["session_invalid"])
        elif error or not self.accept_user(data):
            self.user = None
            self.status.setText(ERRORS.get(error, "账号服务响应无效。"))
        self.paint_state()

    def accept_user(self, data):
        user, expires = data.get("user"), data.get("expires_at")
        if (not isinstance(user, dict) or not isinstance(user.get("id"), str) or not USER_ID.fullmatch(user["id"])
                or not isinstance(user.get("username"), str) or not USERNAME.fullmatch(user["username"])
                or type(expires) is not int or not 0 < expires < 4102444800):
            return False
        self.user = user
        self.status.setText(f"已登录  @{user['username']} · 登录有效至 {datetime.fromtimestamp(expires):%Y-%m-%d}\n"
                            "账户与本机房间权限分离。")
        return True

    def submit(self):
        if not self.api or self.user or self.token or self.pending:
            return
        username, password = self.username.text().strip(), self.password.text()
        if not username or not password:
            self.status.setText("请填写账号名和密码。")
            return
        remember = self.remember.isChecked()
        self.password.clear()
        self.pending = True
        self.status.setText("正在注册…" if self.creating else "正在登录…")
        self.paint_state()
        self.api.call("register" if self.creating else "login",
                      lambda status, data, error: self._signed_in(status, data, error, remember),
                      body={"username": username, "password": password})

    def _signed_in(self, _status, data, error, remember):
        self.pending = False
        token = data.get("token")
        if error or not isinstance(token, str) or not TOKEN.fullmatch(token) or not self.accept_user(data):
            self.status.setText(ERRORS.get(error, "账号服务响应无效。"))
        else:
            self.token = token
            try:
                if remember:
                    self.vault.save(token)
                else:
                    self.vault.clear()
            except OSError:
                self.status.setText(self.status.text() + "\n系统未能保存登录，重新打开后可能需要登录。")
        self.paint_state()

    def confirm_logout_all(self):
        if confirmation(self, "退出所有设备", "结束该 Hearth 账号在所有设备上的登录？不影响本机房间。"):
            self.logout(True)

    def logout(self, all_devices):
        if self.pending or not self.token:
            return
        self.pending = True
        self.status.setText("正在退出…")
        self.paint_state()
        self.api.call("logout-all" if all_devices else "logout",
                      lambda status, _data, error: self._signed_out(status, error, all_devices), token=self.token)

    def _signed_out(self, status, error, all_devices):
        self.pending = False
        if not error or status == 401:
            self.status.setText("本机登录已失效，未能确认其他设备退出。" if status == 401 and all_devices
                                else "已退出所有设备。" if all_devices else "已退出登录。")
            self.forget()
        else:
            self.status.setText(ERRORS.get(error, "未能确认退出，请重试。"))
        self.paint_state()

    def forget(self):
        self.token = self.user = None
        if self.creating:
            self.creating = False
            self.submit_button.setText("登录")
            self.toggle.setText("创建账号")
        try:
            self.vault.clear()
        except OSError:
            self.status.setText("服务端登录已失效，但未能清除本机已失效的凭据。")
