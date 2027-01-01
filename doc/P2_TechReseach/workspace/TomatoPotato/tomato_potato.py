import sys
import math
import time
from PyQt5.QtCore import Qt, QTimer, QRect
from PyQt5.QtGui import QPainter, QColor, QFont
from PyQt5.QtWidgets import QApplication, QWidget, QMenu


class Potato(QWidget):
    WORK, SHORT, LONG = 25 * 60, 5 * 60, 15 * 60
    SPRITE = [
        '.......gg.......',
        '....g..gg..g....',
        '.....ggGGgg.....',
        '....rrrrrrrr....',
        '...rhrrrrrrrd...',
        '..rhhrrrrrrrdd..',
        '..dddddddddddd..',
        '...bbbbbbbbbb...',
        '..byyyyyyyyyyb..',
        '..byyoyyyyyyyb..',
        '.byyyyyyyyyyyyb.',
        '.byyyyyyyyyyyyb.',
        '.byyyyyyyyyyyyb.',
        '.byyyyyyyyyyoyb.',
        '..byyyyyyyyyyb..',
        '..boyyyyyyyyob..',
        '...boooooooob...',
        '....bbbbbbbb....',
    ]
    COLORS = {
        'g': '#65B84B', 'G': '#327B39', 'r': '#F34840',
        'd': '#B82D32', 'h': '#FF9280', 'b': '#70432E',
        'y': '#F4CD83', 'o': '#D69B55',
    }

    def __init__(self):
        super().__init__()
        self.setWindowTitle('番茄土豆')
        self.setWindowFlags(Qt.FramelessWindowHint |
                            Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(184, 196)
        self.drag = None
        self.born = time.monotonic()
        self.reset()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(50)
        area = QApplication.primaryScreen().availableGeometry()
        self.move(area.right() - 210, area.bottom() - 220)

    def reset(self):
        self.phase = '专注'
        self.rounds = 0
        self.state = '待机'
        self.remaining = self.WORK
        self.deadline = None
        self.update()

    def start(self):
        if self.state != '运行':
            self.deadline = time.monotonic() + self.remaining
            self.state = '运行'
            self.update()

    def pause(self):
        if self.state == '运行':
            self.tick()
            self.state = '暂停'
            self.deadline = None
            self.update()

    def extend(self):
        if self.state in ('运行', '暂停'):
            self.remaining += 300
            if self.state == '运行':
                self.deadline += 300
            self.update()

    def advance(self):
        if self.phase == '专注':
            self.rounds += 1
            long_break = self.rounds % 4 == 0
            self.phase = '长休' if long_break else '短休'
            return self.LONG if long_break else self.SHORT
        self.phase = '专注'
        return self.WORK

    def tick(self):
        if self.state == '运行':
            now = time.monotonic()
            changed = False
            while now >= self.deadline:
                self.deadline += self.advance()
                changed = True
            self.remaining = self.deadline - now
            if changed:
                QApplication.beep()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        t = time.monotonic() - self.born
        breath = round(3 * math.sin(t * 2.5))
        blink = t % 4.2 < 0.16
        p.save()
        p.translate(36, 8 + breath)
        s = 7
        for y, row in enumerate(self.SPRITE):
            for x, key in enumerate(row):
                if key != '.':
                    p.fillRect(x*s, y*s, s, s, QColor(self.COLORS[key]))
        ink = QColor('#4C3028')
        for x in (5, 10):
            p.fillRect(x*s, 10*s + (5 if blink else 0),
                       s, 2 if blink else 10, ink)
        for x in (3, 11):
            p.fillRect(x*s, 12*s, 12, 5, QColor('#ED9075'))
        p.fillRect(7*s, 12*s, 14, 3, ink)
        p.fillRect(7*s-3, 12*s-3, 3, 3, ink)
        p.fillRect(9*s, 12*s-3, 3, 3, ink)
        p.restore()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(55, 38, 32, 225))
        p.drawRoundedRect(5, 141, 174, 50, 10, 10)
        p.setPen(QColor('#FFF2CF'))
        p.setFont(QFont('Microsoft YaHei', 10, QFont.Bold))
        m, sec = divmod(math.ceil(self.remaining), 60)
        label = f'{self.phase}  {m:02d}:{sec:02d}'
        p.drawText(QRect(5, 143, 174, 23), Qt.AlignCenter, label)
        p.setFont(QFont('Microsoft YaHei', 9))
        info = f'{self.state} · 已完成 {self.rounds} 轮'
        p.drawText(QRect(5, 165, 174, 22), Qt.AlignCenter, info)
        p.end()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drag = e.globalPos() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self.drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPos() - self.drag)

    def mouseReleaseEvent(self, e):
        self.drag = None

    def contextMenuEvent(self, e):
        menu = QMenu(self)
        for title, fn, enabled in [
            ('开始', self.start, self.state == '待机'),
            ('暂停', self.pause, self.state == '运行'),
            ('继续', self.start, self.state == '暂停'),
            ('延长5分钟', self.extend, self.state in ('运行', '暂停')),
            ('重置', self.reset, True),
        ]:
            action = menu.addAction(title)
            action.setEnabled(enabled)
            action.triggered.connect(fn)
        menu.addSeparator()
        menu.addAction('退出').triggered.connect(QApplication.quit)
        menu.exec_(e.globalPos())
        menu.deleteLater()


if __name__ == '__main__':
    app = QApplication(sys.argv)
    pet = Potato()
    pet.show()
    sys.exit(app.exec_())
