"""
Control remoto de una instancia de SnapWay en ejecución (socket local, solo tu usuario).

Sirve para atajos *globales*: ni Wayland ni muchas sesiones X11 permiten que una
aplicación capture teclas por su cuenta, pero cualquier escritorio puede lanzar un
comando al pulsar una tecla. Asigna en la configuración de atajos de tu escritorio
(o en tu sway/hyprland/i3) comandos como:

    snapway --capture        snapway --record        snapway --pause

Si SnapWay no está abierto, el comando lo abre y lo ejecuta.
"""
import json
import os

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from . import envcfg, hotkeys

SOCKET_NAME = f"snapway-{os.getuid()}"

# Comandos aceptados por el socket (lista blanca): los de los atajos + "show"
COMMANDS = frozenset(hotkeys.CLI_COMMANDS) | {"show"}


def send_command(command, overrides=None, timeout_ms=400):
    """Envía `command` a la instancia activa. True si alguien lo recibió.

    `overrides`: ajustes de las variables SNAPWAY_* de quien lanza la orden
    ({clave de configuración: valor}); valen solo para esa orden. Línea enviada:
    `comando` o `comando<TAB>{json}`."""
    if command not in COMMANDS:
        return False
    sock = QLocalSocket()
    sock.connectToServer(SOCKET_NAME)
    if not sock.waitForConnected(timeout_ms):
        return False
    line = command
    if overrides:
        line += "\t" + json.dumps(overrides, ensure_ascii=False)
    sock.write(line.encode("utf-8") + b"\n")
    ok = sock.waitForBytesWritten(timeout_ms)
    sock.disconnectFromServer()
    return ok


class CommandServer(QObject):
    """Escucha comandos; emite `command(str, dict)` por cada uno válido (el dict son los
    ajustes de SNAPWAY_* ya validados, vacío si no hay)."""

    command = Signal(str, dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_connection)

    def start(self):
        """True si quedó escuchando. False si ya hay otra instancia dueña del socket."""
        # Ojo: en Unix listen() NO falla si el socket existe: se lo quitaría a la
        # instancia viva. Por eso se sondea primero.
        probe = QLocalSocket()
        probe.connectToServer(SOCKET_NAME)
        if probe.waitForConnected(200):
            probe.abort()
            return False
        QLocalServer.removeServer(SOCKET_NAME)   # socket huérfano de un cierre brusco
        return self._server.listen(SOCKET_NAME)

    def stop(self):
        self._server.close()

    def _on_connection(self):
        while self._server.hasPendingConnections():
            conn = self._server.nextPendingConnection()
            conn.readyRead.connect(lambda c=conn: self._read(c))
            conn.disconnected.connect(conn.deleteLater)
            if conn.bytesAvailable():
                self._read(conn)

    def _read(self, conn):
        while conn.canReadLine():
            line = bytes(conn.readLine()).decode("utf-8", "ignore").strip()
            cmd, _, extra = line.partition("\t")
            if cmd not in COMMANDS:
                continue
            overrides = {}
            if extra:
                try:
                    overrides = envcfg.coerce(json.loads(extra))
                except ValueError:
                    pass
            self.command.emit(cmd, overrides)
