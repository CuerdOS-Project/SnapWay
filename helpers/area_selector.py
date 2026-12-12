#!/usr/bin/env python3
"""
SnapWay — selector de área integrado (X11).

Herramienta base para cuando no hay slop/maim/etc. Se ejecuta como proceso
aparte (así funciona desde cualquier hilo) e imprime "X,Y WxH" en píxeles
físicos. Códigos de salida: 0 = área elegida, 1 = cancelado, 2 = error.

Modo imagen (--image FOTO [--crop "X,Y WxH"] [--screen NOMBRE]): sirve en Wayland/portal.
Muestra la captura (o el recorte de un monitor) a pantalla completa en la pantalla
indicada y devuelve el área en píxeles de la imagen original.

Congela el escritorio (una captura de cada pantalla), lo oscurece y deja arrastrar
un rectángulo mostrando su resolución en vivo. Enter/soltar = aceptar, Esc o
clic derecho = cancelar. Mientras se arrastra: Espacio mueve el rectángulo.
"""
import os
import sys

IMAGE_MODE = "--image" in sys.argv
if not IMAGE_MODE:
    # Modo X11: coordenadas lógicas == píxeles físicos (lo que espera x11grab).
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
    os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "0"
    os.environ["QT_SCALE_FACTOR"] = "1"
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

try:
    from PySide6.QtCore import Qt, QRect, QPoint
    from PySide6.QtGui import (QGuiApplication, QPainter, QColor, QPen, QPixmap,
                               QCursor, QFont)
    from PySide6.QtWidgets import QApplication, QWidget
except ImportError as e:  # pragma: no cover
    print(f"PySide6 no disponible: {e}", file=sys.stderr)
    sys.exit(2)


class Selector(QWidget):
    def __init__(self, desktop_rect, shot, origin=None, k=1.0, offset=None):
        flags = (Qt.FramelessWindowHint if IMAGE_MODE
                 else Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        super().__init__(None, flags)
        self._origin = origin if origin is not None else desktop_rect.topLeft()
        self._k = k                      # escala pantalla → imagen original
        self._offset = offset if offset is not None else QPoint(0, 0)
        self._shot = shot
        self._start = None
        self._cur = None
        self._rect = QRect()
        self._moving = None
        self.result = None
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setCursor(QCursor(Qt.CrossCursor))
        self.setMouseTracking(True)
        self.setGeometry(desktop_rect)
        self.setFocusPolicy(Qt.StrongFocus)

    # coordenadas globales (escritorio) de un punto del widget
    def _g(self, p):
        q = p + self._origin
        if self._k != 1.0 or not self._offset.isNull():
            q = QPoint(round(q.x() / self._k), round(q.y() / self._k)) + self._offset
        return q

    def _sz(self, v):
        return round(v / self._k) if self._k != 1.0 else v

    def _update_rect(self):
        if self._start is not None and self._cur is not None:
            self._rect = QRect(self._start, self._cur).normalized()

    def paintEvent(self, _):
        p = QPainter(self)
        p.drawPixmap(0, 0, self._shot)
        dim = QColor(0, 0, 0, 110)
        r = self._rect
        if r.isNull() or r.width() < 1 or r.height() < 1:
            p.fillRect(self.rect(), dim)
            self._hint(p)
            return
        # oscurecer todo menos el área elegida
        W, H = self.width(), self.height()
        p.fillRect(QRect(0, 0, W, r.top()), dim)
        p.fillRect(QRect(0, r.bottom() + 1, W, H - r.bottom() - 1), dim)
        p.fillRect(QRect(0, r.top(), r.left(), r.height()), dim)
        p.fillRect(QRect(r.right() + 1, r.top(), W - r.right() - 1, r.height()), dim)
        p.setPen(QPen(QColor(46, 204, 154), 2))
        p.drawRect(r.adjusted(0, 0, -1, -1))
        # etiqueta con la resolución
        g = self._g(r.topLeft())
        label = f"{self._sz(r.width())} × {self._sz(r.height())}   @ {g.x()},{g.y()}"
        f = QFont()
        f.setPointSize(10)
        f.setBold(True)
        p.setFont(f)
        fm = p.fontMetrics()
        tw, th = fm.horizontalAdvance(label) + 14, fm.height() + 8
        tx = max(0, min(r.left(), W - tw))
        ty = r.top() - th - 4 if r.top() - th - 4 >= 0 else r.top() + 4
        p.fillRect(QRect(tx, ty, tw, th), QColor(20, 20, 20, 230))
        p.setPen(QColor(255, 255, 255))
        p.drawText(QRect(tx, ty, tw, th), Qt.AlignCenter, label)

    def _hint(self, p):
        f = QFont()
        f.setPointSize(11)
        p.setFont(f)
        p.setPen(QColor(255, 255, 255))
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        c = self.rect().center() if IMAGE_MODE else scr.geometry().center() - self._origin
        p.drawText(QRect(c.x() - 260, c.y() - 20, 520, 40), Qt.AlignCenter,
                   "Arrastra para elegir el área  ·  Esc / clic derecho: cancelar")

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            self.close_with(None)
        elif e.button() == Qt.LeftButton:
            self._start = self._cur = e.position().toPoint()
            self._update_rect()
            self.update()

    def mouseMoveEvent(self, e):
        pt = e.position().toPoint()
        if self._start is None:
            return
        if self._moving is not None:        # Espacio: mover sin cambiar el tamaño
            d = pt - self._moving
            self._start += d
            self._cur += d
            self._moving = pt
        else:
            self._cur = pt
        self._update_rect()
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or self._start is None:
            return
        self._cur = e.position().toPoint()
        self._update_rect()
        self._accept()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close_with(None)
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._accept()
        elif e.key() == Qt.Key_Space and self._start is not None and not e.isAutoRepeat():
            self._moving = self.mapFromGlobal(QCursor.pos())

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._moving = None

    def _accept(self):
        r = self._rect
        if self._sz(r.width()) < 4 or self._sz(r.height()) < 4:
            self.close_with(None)
            return
        g = self._g(r.topLeft())
        # Se recorta al escritorio y se fuerzan dimensiones pares (yuv420p)
        x, y = max(0, g.x()), max(0, g.y())
        w, h = self._sz(r.width()) - (x - g.x()), self._sz(r.height()) - (y - g.y())
        w -= w % 2
        h -= h % 2
        self.close_with(f"{x},{y} {w}x{h}" if w > 0 and h > 0 else None)

    def close_with(self, value):
        self.result = value
        QApplication.quit()


def _arg(name):
    if name in sys.argv:
        i = sys.argv.index(name)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


def _run(sel, fullscreen_screen=None):
    if fullscreen_screen is not None:
        sel.show()
        wh = sel.windowHandle()
        if wh is not None:
            wh.setScreen(fullscreen_screen)
        sel.showFullScreen()
    else:
        sel.show()
    sel.raise_()
    sel.activateWindow()
    sel.setFocus()
    try:
        sel.grabKeyboard()      # Esc/Enter aunque el WM no dé foco (no-op en Wayland)
    except Exception:
        pass
    QApplication.instance().exec()
    if sel.result:
        print(sel.result)
        return 0
    return 1


def main_image():
    import re
    app = QApplication(sys.argv)
    img = QPixmap(_arg("--image"))
    if img.isNull():
        print("no se pudo abrir la imagen", file=sys.stderr)
        return 2
    cx, cy, cw, ch = 0, 0, img.width(), img.height()
    m = re.match(r"\s*(-?\d+),(-?\d+)\s+(\d+)x(\d+)", _arg("--crop") or "")
    if m:
        cx, cy, cw, ch = (int(v) for v in m.groups())
        cx, cy = max(0, cx), max(0, cy)
        cw, ch = min(cw, img.width() - cx), min(ch, img.height() - cy)
    crop = img.copy(cx, cy, cw, ch)

    want = _arg("--screen")
    screens = QGuiApplication.screens()
    scr = next((s for s in screens if want and s.name() == want), None)
    if scr is None:
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
    size = scr.geometry().size()
    shot = crop if crop.size() == size else crop.scaled(size, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    k = size.width() / cw
    sel = Selector(QRect(QPoint(0, 0), size), shot, origin=QPoint(0, 0), k=k,
                   offset=QPoint(cx, cy))
    return _run(sel, scr)


def main():
    app = QApplication(sys.argv)
    screens = QGuiApplication.screens()
    if not screens:
        return 2
    desk = screens[0].geometry()
    for s in screens[1:]:
        desk = desk.united(s.geometry())
    shot = QPixmap(desk.size())
    shot.fill(Qt.black)
    painter = QPainter(shot)
    for s in screens:
        g = s.geometry()
        painter.drawPixmap(g.topLeft() - desk.topLeft(), s.grabWindow(0))
    painter.end()

    return _run(Selector(desk, shot))


if __name__ == "__main__":
    sys.exit(main_image() if IMAGE_MODE else main())
