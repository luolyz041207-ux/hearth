"""Hearth Native entry point. Connects to the configured loopback rooms only."""

import argparse
import hashlib
import json
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QLockFile, QSettings, QStandardPaths, QTimer
from PySide6.QtGui import QFont, QIcon, QImageReader
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from account_client import account_origin
from room_api import Endpoint
from window import MainWindow

VERSION = "0.5.0"


def app_icon():
    root = Path(__file__).resolve().parent
    icon_path = (root / "hearth.ico" if getattr(sys, "frozen", False)
                 else root.parents[1] / "hearth" / "web" / "hearth.ico")
    return QIcon(str(icon_path))


def port_number(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("端口必须在 1–65535 范围内")
    return port


def check(app, window, output):
    """Read-only, including when run from the packaged executable."""
    def complete(force=False):
        if not force and not all(page.connected for page in window.pages.values()):
            return
        result = {room: {"connected": page.connected, "port": page.client.endpoint.port,
                         "members": page.roster.count(), "history_records": len(page.timeline.records)}
                  for room, page in window.pages.items()}
        for room in window.pages:
            window.switch(room)
            result[room]["switched_in_place"] = window.stack.currentWidget() is window.pages[room]
        ok = all(row["connected"] and row["switched_in_place"] for row in result.values())
        output.write_text(json.dumps({"ok": ok, "version": VERSION, "rooms": result}, indent=2), encoding="utf-8")
        for page in window.pages.values():
            page.client.stop()
        app.exit(0 if ok else 1)

    timer = QTimer(window)
    timer.timeout.connect(complete)
    timer.start(100)
    QTimer.singleShot(20000, lambda: complete(force=True))


def configure_logging(root):
    handler = RotatingFileHandler(root / "native.log", maxBytes=512 * 1024, backupCount=2, encoding="utf-8")
    logging.basicConfig(handlers=[handler], level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    sys.excepthook = lambda cls, value, tb: logging.error("Unhandled exception", exc_info=(cls, value, tb))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="HearthNative")
    parser.add_argument("--family-port", type=port_number, default=7931)
    parser.add_argument("--company-port", type=port_number, default=7932)
    parser.add_argument("--family-host", default=os.environ.get("HEARTH_FAMILY_HOST", "127.0.0.1"))
    parser.add_argument("--company-host", default=os.environ.get("HEARTH_COMPANY_HOST", "127.0.0.1"))
    parser.add_argument("--tray", action="store_true", help="start minimized to the Windows notification area")
    parser.add_argument("--check-output", type=Path, help="write a read-only connection check to a JSON file and exit")
    parser.add_argument("--account-server", default=os.environ.get("HEARTH_ACCOUNT_URL", ""),
                        help="Hearth account service HTTPS origin (optional)")
    parser.add_argument("--account-dev-http", action="store_true", help="allow a loopback HTTP account service")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    if args.family_port == args.company_port:
        parser.error("家庭房与公司房必须使用不同端口")
    try:
        account_url = account_origin(args.account_server, dev_http=args.account_dev_http)
    except ValueError:
        parser.error("账号服务地址无效：请使用 HTTPS 来源地址。")
    app = QApplication([sys.argv[0]])
    app.setOrganizationName("Hearth")
    app.setApplicationName("Hearth Native")
    app.setApplicationVersion(VERSION)
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI"])
    font.setPixelSize(14)
    app.setFont(font)
    icon = app_icon()
    app.setWindowIcon(icon)
    QImageReader.setAllocationLimit(64)
    endpoints = [Endpoint("family", args.family_port, os.environ.get("HEARTH_NATIVE_FAMILY_TOKEN", ""), args.family_host),
                 Endpoint("company", args.company_port, os.environ.get("HEARTH_NATIVE_COMPANY_TOKEN", ""), args.company_host)]
    if args.check_output:
        settings = QSettings(str(args.check_output.with_suffix(".ini")), QSettings.Format.IniFormat)
        window = MainWindow(endpoints, settings, icon, use_tray=False)
        check(app, window, args.check_output)
        window.start()
        return app.exec()

    root = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
    root.mkdir(parents=True, exist_ok=True)
    configure_logging(root)
    name = "Hearth.Native." + hashlib.sha256(str(root).casefold().encode()).hexdigest()[:16]
    lock = QLockFile(str(root / "client.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        socket = QLocalSocket()
        socket.connectToServer(name)
        socket.waitForConnected(1500)
        return 0
    try:
        settings = QSettings(str(root / "client.ini"), QSettings.Format.IniFormat)
        window = MainWindow(endpoints, settings, icon, account=(account_url, root, args.account_dev_http))
        listener = QLocalServer(window)
        listener.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

        def awaken():
            while listener.hasPendingConnections():
                socket = listener.nextPendingConnection()
                socket.disconnectFromServer()
                socket.deleteLater()
            window.show_window()

        listener.newConnection.connect(awaken)
        if not listener.listen(name):
            logging.warning("Existing-instance notification unavailable: %s", listener.errorString())
        if not (args.tray and window.tray):
            window.show()
        window.start()
        return app.exec()
    finally:
        lock.unlock()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        logging.exception("Client startup failed")
        app = QApplication.instance() or QApplication([])
        QMessageBox.critical(None, "Hearth 无法启动", "原生客户端未能启动。现有房间服务和网页不受影响。")
        sys.exit(1)
