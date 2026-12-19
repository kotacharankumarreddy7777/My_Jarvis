"""Pure-black cinematic Home screen (PySide6): reactor, live metrics, quick actions, tasks, models, voice.

Everything shown is real: CPU/RAM/network come from psutil, the waveform from the microphone level, task list from the
database, model cards from the provider status. Features that do not exist yet are greyed out and say so.
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QIcon, QPainter, QPen, QPixmap, QRadialGradient,
                           QTextCharFormat, QTextCursor)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFormLayout, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSizeGrip, QStackedWidget,
                               QSystemTrayIcon, QTextBrowser, QVBoxLayout, QWidget)

from . import __version__, config, hardware, keys, llm, pages, prefs

BLACK, PANEL = "#000000", "#050A10"
CYAN, BLUE, GREEN, AMBER, RED, MUTED = "#27d9ff", "#1565ff", "#2ee59d", "#ffb02e", "#ff4d5e", "#5f7c8c"


class Bus(QObject):
    """Thread-safe signals: worker threads emit, the UI thread reacts."""
    user = Signal(str)
    text = Signal(str)
    end = Signal()
    status = Signal(str)
    level = Signal(float)
    error = Signal(str)
    notice = Signal(str)
    approval = Signal(object)
    toggle_window = Signal()
    toggle_mic = Signal()
    update = Signal(object)


STATE_COLORS = {"idle": CYAN, "listening": GREEN, "transcribing": GREEN, "thinking": AMBER, "running": "#a98bff",
                "speaking": CYAN, "error": RED, "waiting": "#ff8a3d", "hands-free": GREEN}
STATE_SPEED = {"idle": 0.35, "listening": 1.2, "transcribing": 1.6, "thinking": 2.4, "running": 2.0,
               "speaking": 1.0, "error": 0.3, "waiting": 0.6, "hands-free": 0.8}


def state_of(status: str) -> str:
    s = status.lower()
    for key in ("listening", "transcribing", "thinking", "running", "speaking", "waiting", "hands-free", "error"):
        if s.startswith(key):
            return key
    return "idle"


class Reactor(QWidget):
    """Animated arc reactor. Speed and colour follow the real assistant state; the pulse follows the mic level."""

    def __init__(self):
        super().__init__()
        self.setMinimumSize(220, 220)
        self.state, self.t, self.level = "idle", 0.0, 0.0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self._calm = config.REDUCE_MOTION or hardware.PROFILE.reduce_motion
        self.timer.start(int(1000 / (10 if self._calm else hardware.PROFILE.fps)))

    def _tick(self) -> None:
        self.t += 0.033 * STATE_SPEED.get(self.state, 0.4) * (0.4 if self._calm else 1.0)
        self.level *= 0.9
        if self.isVisible():
            self.update()

    def set_state(self, s: str) -> None:
        self.state = s

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        c = QPointF(w / 2, h / 2)
        R = min(w, h) / 2 - 8
        col = QColor(STATE_COLORS.get(self.state, CYAN))
        # core glow
        g = QRadialGradient(c, R * 0.55)
        a = QColor(col)
        a.setAlpha(int(110 + 90 * min(1, self.level * 2 + 0.3 * (0.5 + 0.5 * math.sin(self.t * 3)))))
        g.setColorAt(0, a)
        g.setColorAt(1, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(g))
        p.drawEllipse(c, R * 0.55, R * 0.55)
        core = QColor(col)
        core.setAlpha(230)
        p.setBrush(core)
        p.drawEllipse(c, R * (0.12 + 0.05 * self.level), R * (0.12 + 0.05 * self.level))
        # rings
        rings = [(0.95, 1.2, 8, 2.0, 1), (0.8, 2.0, 5, 3.0, -1), (0.66, 3.2, 3, 4.0, 1), (0.5, 1.4, 12, 1.5, -1)]
        for rad, spd, segs, width, direction in rings:
            pen = QPen(col, width)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            rect = QRectF(c.x() - R * rad, c.y() - R * rad, 2 * R * rad, 2 * R * rad)
            start = (self.t * spd * 57.3 * direction) % 360
            span = 360 / segs
            for i in range(segs):
                p.drawArc(rect, int((start + i * span) * 16), int(span * 0.55 * 16))
        # outer thin ring and ticks
        p.setPen(QPen(QColor(BLUE), 1))
        p.drawEllipse(c, R, R)
        p.setPen(QPen(QColor(CYAN), 1))
        for i in range(60):
            ang = math.radians(i * 6 + self.t * 8)
            r1, r2 = R * 1.0, R * (1.04 if i % 5 else 1.08)
            p.drawLine(QPointF(c.x() + r1 * math.cos(ang), c.y() + r1 * math.sin(ang)),
                       QPointF(c.x() + r2 * math.cos(ang), c.y() + r2 * math.sin(ang)))
        p.setPen(QColor(CYAN))
        f = QFont("Segoe UI", max(9, int(R * 0.1)), QFont.Bold)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 3)
        p.setFont(f)
        p.drawText(QRectF(0, c.y() + R * 0.22, w, 28), Qt.AlignHCenter, "J.A.R.V.I.S")


class Wave(QWidget):
    """Bar waveform driven by the REAL microphone level (flat when the mic is not in use)."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(34)
        self.bars = [0.0] * 40
        self.pending = 0.0
        t = QTimer(self)
        t.timeout.connect(self._tick)
        t.start(60)

    def push(self, v: float) -> None:
        self.pending = max(self.pending, v)

    def _tick(self) -> None:
        self.bars = self.bars[1:] + [self.pending]
        self.pending *= 0.6
        if self.isVisible():
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        n, w, h = len(self.bars), self.width(), self.height()
        bw = w / n
        for i, v in enumerate(self.bars):
            bh = max(2.0, v * h)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(CYAN if v > 0.05 else MUTED))
            p.drawRoundedRect(QRectF(i * bw + 1, (h - bh) / 2, bw - 2, bh), 1.5, 1.5)


class BorderGlowWidget(QWidget):
    """Infinite loop glowing border overlay for screen monitoring."""
    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.t = 0.0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(30)
    
    def _tick(self):
        self.t += 0.05
        self.update()
        
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(CYAN), 6)
        p.setPen(pen)
        p.drawRect(3, 3, self.width()-6, self.height()-6)


class PetWidget(QWidget):
    """Compact pet mode."""
    def __init__(self, toggle_fn):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setStyleSheet("background: #000; border: 2px solid cyan; border-radius: 20px;")
        self.setFixedSize(60, 60)
        lay = QVBoxLayout(self)
        b = QPushButton("JARVIS")
        b.clicked.connect(toggle_fn)
        lay.addWidget(b)

class DragBar(QWidget):
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.window().windowHandle():
            self.window().windowHandle().startSystemMove()


def make_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(BLACK))
    p.setPen(QPen(QColor(CYAN), 3))
    p.drawEllipse(4, 4, 56, 56)
    p.setPen(QPen(QColor(BLUE), 2))
    p.drawEllipse(14, 14, 36, 36)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(CYAN))
    p.drawEllipse(25, 25, 14, 14)
    p.end()
    return QIcon(pm)


STYLE = f"""
QWidget {{ font-family: 'Segoe UI'; }}
QFrame#root {{ background: {BLACK}; border: 1px solid rgba(39,217,255,110); border-radius: 14px; }}
QFrame.card {{ background: {PANEL}; border: 1px solid rgba(39,217,255,70); border-radius: 12px; }}
QLabel {{ color: #bfe9f7; background: transparent; }}
QLabel#brand {{ color: {CYAN}; font-weight: 800; font-size: 17px; letter-spacing: 4px; }}
QLabel#sub {{ color: {MUTED}; font-size: 10px; letter-spacing: 2px; }}
QLabel#h {{ color: {CYAN}; font-weight: 700; font-size: 11px; letter-spacing: 2px; }}
QLabel#mic {{ color: {RED}; font-weight: 800; font-size: 11px; }}
QLabel#metric {{ color: #e6f6ff; font-size: 12px; }}
QLabel#dim {{ color: {MUTED}; font-size: 11px; }}
QTextBrowser {{ background: transparent; border: none; color: #e6f1ff; font-size: 13px; }}
QLineEdit {{ background: #03080d; border: 1px solid rgba(39,217,255,110); border-radius: 18px; padding: 9px 16px;
            color: #ffffff; font-size: 13px; selection-background-color: {BLUE}; }}
QPushButton {{ background: #04101a; color: {CYAN}; border: 1px solid rgba(39,217,255,90); border-radius: 10px;
              padding: 6px 10px; font-size: 12px; }}
QPushButton:hover {{ background: #082235; border-color: {CYAN}; }}
QPushButton:checked {{ background: rgba(46,229,157,60); color: #ffffff; border-color: {GREEN}; }}
QPushButton:disabled {{ color: #35505e; border-color: #12303f; }}
QPushButton#stop {{ color: #ff8a95; border-color: rgba(255,77,94,140); }}
QPushButton#round {{ border-radius: 20px; min-width: 40px; min-height: 40px; font-size: 16px; }}
QCheckBox {{ color: #bfe9f7; }}
QDialog {{ background: {BLACK}; }}
"""


def card(title: str) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setProperty("class", "card")
    f.setStyleSheet(f"QFrame {{ background: {PANEL}; border: 1px solid rgba(39,217,255,70); border-radius: 12px; }}"
                    "QLabel { border: none; }")
    lay = QVBoxLayout(f)
    lay.setContentsMargins(12, 10, 12, 10)
    lay.setSpacing(4)
    h = QLabel(title.upper())
    h.setObjectName("h")
    lay.addWidget(h)
    return f, lay


class SettingsDialog(QDialog):
    """Paste free API keys here. They are saved in Windows Credential Manager, not in a file."""
    ROWS = [("groq", "Groq", "console.groq.com/keys  (free, also powers voice input)"),
            ("gemini", "Google Gemini", "aistudio.google.com/apikey  (free tier, good at Telugu)"),
            ("nvidia", "NVIDIA NIM", "build.nvidia.com  (free developer access)"),
            ("openrouter", "OpenRouter", "openrouter.ai/keys  (free ':free' models only)"),
            ("deepseek", "DeepSeek (paid)", "platform.deepseek.com  (blocked in free-only mode)"),
            ("omniroute", "OmniRoute", "your gateway key; set OMNIROUTE_BASE_URL in .env")]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("JARVIS settings")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        intro = QLabel("Paste API keys. They are stored in Windows Credential Manager on this PC only.\n"
                       "Leave a box empty to keep what is saved. Type '-' to delete a saved key.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        form = QFormLayout()
        self.edits: dict[str, QLineEdit] = {}
        for name, title, hint in self.ROWS:
            e = QLineEdit()
            e.setEchoMode(QLineEdit.Password)
            e.setPlaceholderText("saved ✓" if config.PROVIDERS[name].key else hint)
            self.edits[name] = e
            form.addRow(QLabel(title), e)
        lay.addLayout(form)
        form2 = QFormLayout()
        self.identity = QComboBox()
        self.identity.addItems(["JARVIS", "FRIDAY", "EDITH", "KAREN"])
        self.identity.setCurrentText(config.ASSISTANT_NAME.upper() if config.ASSISTANT_NAME.upper() in ("JARVIS", "FRIDAY", "EDITH", "KAREN") else "JARVIS")
        form2.addRow(QLabel("Assistant name / wake word"), self.identity)
        self.mail: dict[str, QLineEdit] = {}
        for k, label, hint, secret in (("email_address", "Email address", "you@gmail.com", False),
                                       ("email_password", "Email app password", "Gmail: Account > Security > App passwords", True),
                                       ("smtp_host", "SMTP server", "smtp.gmail.com (default)", False),
                                       ("imap_host", "IMAP server", "imap.gmail.com (default)", False)):
            e = QLineEdit()
            if secret:
                e.setEchoMode(QLineEdit.Password)
            e.setPlaceholderText("saved ✓" if keys.get(k) and secret else (keys.get(k) or hint))
            self.mail[k] = e
            form2.addRow(QLabel(label), e)
        lay.addLayout(form2)
        self.paid = QCheckBox("Allow paid providers (DeepSeek, unknown-cost gateways). Off = free-only mode.")
        self.paid.setChecked(config.ALLOW_PAID)
        lay.addWidget(self.paid)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        row = QHBoxLayout()
        b_save, b_close = QPushButton("Save"), QPushButton("Close")
        b_save.clicked.connect(self._save)
        b_close.clicked.connect(self.accept)
        row.addStretch()
        row.addWidget(b_save)
        row.addWidget(b_close)
        lay.addLayout(row)

    def _save(self) -> None:
        saved, failed = 0, 0
        for name, e in self.edits.items():
            v = e.text().strip()
            if not v:
                continue
            ok = keys.save(name, "" if v == "-" else v)
            if ok:
                config.PROVIDERS[name].key = "" if v == "-" else v
                saved += 1
            else:
                failed += 1
            e.clear()
            e.setPlaceholderText("saved ✓" if config.PROVIDERS[name].key else "empty")
        for k, e in self.mail.items():
            v = e.text().strip()
            if v:
                if keys.save(k, "" if v == "-" else v):
                    saved += 1
                else:
                    failed += 1
                e.clear()
        name = self.identity.currentText()
        prefs.save(assistant_name=name)
        config.ASSISTANT_NAME, config.WAKE_WORD = name, name.lower()
        config.ALLOW_PAID = self.paid.isChecked()
        msg = f"{saved} setting(s) saved." if saved else "No key changed."
        if failed:
            msg += f" {failed} could not be saved (is the 'keyring' package installed?). Use the .env file instead."
        self.note.setText(msg + " Active providers: " + (", ".join(llm.enabled_providers()) or "none"))
        llm.warmup()


class MainWindow(QWidget):
    def __init__(self, bus: Bus, ctl):
        super().__init__()
        self.bus, self.ctl = bus, ctl
        self.setWindowTitle("J.A.R.V.I.S.")
        self.setWindowIcon(make_icon())
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.resize(1120, 700)
        self.setMinimumSize(420, 240)
        self.setStyleSheet(STYLE)
        self._streaming, self._compact = False, False
        self._net = (time.time(), 0, 0)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        root = QFrame()
        root.setObjectName("root")
        outer.addWidget(root)
        rl = QVBoxLayout(root)
        rl.setContentsMargins(14, 10, 14, 10)

        # ---------- header
        head = DragBar()
        hl = QHBoxLayout(head)
        hl.setContentsMargins(0, 0, 0, 0)
        brand = QLabel("J.A.R.V.I.S.")
        brand.setObjectName("brand")
        sub = QLabel("JUST A RATHER VERY INTELLIGENT SYSTEM")
        sub.setObjectName("sub")
        bl = QVBoxLayout()
        bl.setSpacing(0)
        bl.addWidget(brand)
        bl.addWidget(sub)
        hl.addLayout(bl)
        hl.addStretch()
        self.banner = QLabel("● ONLINE")
        self.banner.setObjectName("h")
        self.mic_live = QLabel("")
        self.mic_live.setObjectName("mic")
        self.clock = QLabel("")
        self.clock.setObjectName("metric")
        hl.addWidget(self.mic_live)
        hl.addWidget(self.banner)
        hl.addSpacing(16)
        hl.addWidget(self.clock)
        hl.addSpacing(12)
        b_set = QPushButton("⚙")
        b_set.setToolTip("Settings and API keys")
        b_set.clicked.connect(self._settings)
        b_cmp = QPushButton("◧")
        b_cmp.setToolTip("Compact mode (hide side panels)")
        b_cmp.clicked.connect(self._toggle_compact)
        b_hide = QPushButton("✕")
        b_hide.setToolTip("Hide to tray. JARVIS keeps running.")
        b_hide.clicked.connect(self.hide)
        for b in (b_set, b_cmp, b_hide):
            b.setFixedWidth(36)
            hl.addWidget(b)
        rl.addWidget(head)

        shell = QHBoxLayout()
        rl.addLayout(shell, 1)
        self.rail = QWidget()
        rail_l = QVBoxLayout(self.rail)
        rail_l.setContentsMargins(0, 0, 6, 0)
        rail_l.setSpacing(4)
        self.rail.setFixedWidth(92)
        shell.addWidget(self.rail)
        self.stack = QStackedWidget()
        shell.addWidget(self.stack, 1)
        home = QWidget()
        body = QHBoxLayout(home)
        body.setContentsMargins(0, 0, 0, 0)

        # ---------- left column
        self.left = QWidget()
        ll = QVBoxLayout(self.left)
        ll.setContentsMargins(0, 0, 0, 0)
        c1, l1 = card("Listening")
        self.listen_state = QLabel("Idle")
        self.listen_state.setObjectName("metric")
        self.wave = Wave()
        l1.addWidget(self.listen_state)
        l1.addWidget(self.wave)
        ll.addWidget(c1)
        c2, l2 = card("System status (live)")
        self.m_cpu, self.m_ram, self.m_net, self.m_bat, self.m_gpu = (QLabel("") for _ in range(5))
        for w in (self.m_cpu, self.m_ram, self.m_net, self.m_bat, self.m_gpu):
            w.setObjectName("metric")
            l2.addWidget(w)
        self.m_gpu.setText("GPU: not measured")
        self.m_gpu.setObjectName("dim")
        ll.addWidget(c2)
        c3, l3 = card("Quick actions")
        grid = [("📸 Screenshot", "take a screenshot"), ("👁 What's on screen?", "what is on my screen right now"),
                ("🌤 Weather", "what's the weather"), ("🕒 Time", "what time is it"),
                ("🔇 Mute", "mute"), ("🔒 Lock", "lock the screen")]
        for i in range(0, len(grid), 2):
            r = QHBoxLayout()
            for label, cmd in grid[i:i + 2]:
                b = QPushButton(label)
                b.clicked.connect(lambda _=False, c=cmd: self.ctl.submit(c))
                r.addWidget(b)
            l3.addLayout(r)
        ll.addWidget(c3)
        ll.addStretch()
        self.left.setFixedWidth(250)
        body.addWidget(self.left)

        # ---------- centre
        centre = QVBoxLayout()
        self.reactor = Reactor()
        centre.addWidget(self.reactor, 3)
        self.status = QLabel("starting…")
        self.status.setObjectName("dim")
        self.status.setAlignment(Qt.AlignCenter)
        centre.addWidget(self.status)
        self.chat = QTextBrowser()
        self.chat.setOpenExternalLinks(True)
        centre.addWidget(self.chat, 3)
        row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText("Ask JARVIS anything…   /   ఏదైనా అడగండి…")
        self.input.returnPressed.connect(self._send)
        b_mic = QPushButton("🎙")
        b_mic.setObjectName("round")
        b_mic.setToolTip("Talk (Ctrl+Alt+Space). Press again to finish early.")
        b_mic.clicked.connect(self.ctl.toggle_mic)
        b_stop = QPushButton("■")
        b_stop.setObjectName("stop")
        b_stop.setProperty("class", "x")
        b_stop.setToolTip("Stop everything now")
        b_stop.clicked.connect(self.ctl.stop)
        b_stop.setFixedWidth(40)
        row.addWidget(self.input, 1)
        row.addWidget(b_mic)
        row.addWidget(b_stop)
        centre.addLayout(row)
        body.addLayout(centre, 1)

        # ---------- right column
        self.right = QWidget()
        rr = QVBoxLayout(self.right)
        rr.setContentsMargins(0, 0, 0, 0)
        c4, l4 = card("Today's tasks")
        self.tasks_lbl = QLabel("")
        self.tasks_lbl.setObjectName("metric")
        self.tasks_lbl.setWordWrap(True)
        l4.addWidget(self.tasks_lbl)
        rr.addWidget(c4)
        c5, l5 = card("Travel booking")
        nt = QLabel("Not available yet.\nSearching and booking need official provider access that is not built.")
        nt.setObjectName("dim")
        nt.setWordWrap(True)
        l5.addWidget(nt)
        rr.addWidget(c5)
        c6, l6 = card("AI models")
        self.models_lbl = QLabel("")
        self.models_lbl.setObjectName("metric")
        self.models_lbl.setWordWrap(True)
        l6.addWidget(self.models_lbl)
        rr.addWidget(c6)
        c7, l7 = card("Voice control")
        self.b_hf = QPushButton("Hands-free  (say “Jarvis …”)")
        self.b_hf.setCheckable(True)
        self.b_hf.toggled.connect(self._hands_free)
        self.b_clap = QPushButton("Clap twice to wake")
        self.b_clap.setCheckable(True)
        self.b_clap.toggled.connect(self.ctl.set_clap)
        self.b_tts = QPushButton("Spoken replies")
        self.b_tts.setCheckable(True)
        self.b_tts.setChecked(self.ctl.tts.enabled)
        self.b_tts.toggled.connect(self._tts_toggle)
        l7.addWidget(self.b_hf)
        l7.addWidget(self.b_clap)
        l7.addWidget(self.b_tts)
        rr.addWidget(c7)
        rr.addStretch()
        self.right.setFixedWidth(270)
        body.addWidget(self.right)

        # ---------- navigation rail + workspace pages (a broken page must never take the app down)
        self.stack.addWidget(home)
        group = QButtonGroup(self)
        group.setExclusive(True)
        entries = [("⌂ Home", "Home", None)]
        try:
            for label, tip, widget in pages.build_pages(ctl, ctl.agent.mem):
                self.stack.addWidget(widget)
                entries.append((label, tip, widget))
        except Exception as e:  # pragma: no cover
            import logging
            logging.getLogger("jarvis.ui").exception("pages failed: %s", e)
        for i, (label, tip, _w) in enumerate(entries):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setChecked(i == 0)
            b.clicked.connect(lambda _=False, idx=i: self.stack.setCurrentIndex(idx))
            group.addButton(b)
            rail_l.addWidget(b)
        rail_l.addStretch()

        foot = QHBoxLayout()
        self.footer = QLabel(f"J.A.R.V.I.S. v{__version__}   •   Ctrl+Alt+Space talk   •   Ctrl+Alt+J show/hide   •   Ctrl+Alt+Esc emergency stop")
        self.footer.setObjectName("dim")
        foot.addWidget(self.footer)
        foot.addStretch()
        foot.addWidget(QSizeGrip(self), 0, Qt.AlignBottom | Qt.AlignRight)
        rl.addLayout(foot)

        # ---------- signals
        bus.user.connect(self._on_user)
        bus.text.connect(self._on_text)
        bus.end.connect(self._on_end)
        bus.status.connect(self._on_status)
        bus.level.connect(self._on_level)
        bus.error.connect(lambda m: self._note("⚠ " + m, RED))
        bus.notice.connect(lambda m: self._note(m, "#8fb8c9"))
        bus.approval.connect(self._approval)
        bus.toggle_window.connect(self._toggle_visible)
        bus.toggle_mic.connect(self.ctl.toggle_mic)
        bus.update.connect(lambda u: self._note(f"Update available: {u['tag']}  {u['url']}", AMBER))

        self.t_fast = QTimer(self)
        self.t_fast.timeout.connect(self._poll_speaking)
        self.t_fast.start(150)
        self.t_slow = QTimer(self)
        self.t_slow.timeout.connect(self._refresh_panels)
        self.t_slow.start(2000)
        self._refresh_panels()
        self._build_tray()
        self._set_status("idle")

    # ---------- live panels (all real data)
    def _refresh_panels(self) -> None:
        import datetime
        self.clock.setText(datetime.datetime.now().strftime("%a %d %b  %I:%M %p"))
        try:
            import psutil
            self.m_cpu.setText(f"CPU   {psutil.cpu_percent():.0f}%")
            vm = psutil.virtual_memory()
            self.m_ram.setText(f"RAM   {vm.percent:.0f}%   ({vm.used / 2**30:.1f} / {vm.total / 2**30:.1f} GB)")
            io = psutil.net_io_counters()
            now, (t0, s0, r0) = time.time(), self._net
            dt = max(0.1, now - t0)
            self.m_net.setText(f"NET   ↓ {(io.bytes_recv - r0) / dt / 1024:.0f} KB/s   ↑ {(io.bytes_sent - s0) / dt / 1024:.0f} KB/s")
            self._net = (now, io.bytes_sent, io.bytes_recv)
            b = psutil.sensors_battery()
            self.m_bat.setText(f"BAT   {b.percent:.0f}%{' (charging)' if b.power_plugged else ''}" if b else "BAT   n/a")
        except Exception:
            self.m_cpu.setText("psutil not available")
        tasks = self.ctl.agent.mem.tasks()[:6]
        if tasks:
            lines = []
            for t in tasks:
                due = f"  ⏰ {time.strftime('%I:%M %p', time.localtime(t['due'])).lstrip('0')}" if t["due"] else ""
                lines.append(f"• {t['text'][:42]}{due}")
            self.tasks_lbl.setText("\n".join(lines))
        else:
            self.tasks_lbl.setText("Nothing pending.\nSay: “remind me in 10 minutes to stretch”.")
        lines = []
        for name in config.ORDER_EN:
            p = config.PROVIDERS.get(name)
            if not p or not p.enabled:
                continue
            st = llm.stats.get(name)
            tag = "✓" if p.usable else "✕ blocked"
            lat = f"  {st['seconds']}s" if st and st["ok"] else ("  failed" if st else "")
            lines.append(f"{tag} {p.label or name}{lat}")
        self.models_lbl.setText("\n".join(lines) or "No key yet.\nOpen ⚙ and paste a free key.")

    # ---------- chat rendering
    def _fmt(self, color: str, bold=False) -> QTextCharFormat:
        f = QTextCharFormat()
        f.setForeground(QColor(color))
        f.setFontWeight(700 if bold else 400)
        return f

    def _write(self, text: str, color: str, bold=False, newline=False) -> None:
        c = self.chat.textCursor()
        c.movePosition(QTextCursor.End)
        if newline and not self.chat.document().isEmpty():
            c.insertBlock()
        c.insertText(text, self._fmt(color, bold))
        self.chat.setTextCursor(c)
        self.chat.verticalScrollBar().setValue(self.chat.verticalScrollBar().maximum())

    def _note(self, text: str, color: str) -> None:
        self._write(text, color, newline=True)

    def _on_user(self, text: str) -> None:
        self._write("You  ", "#6aa6ff", True, newline=True)
        self._write(text, "#ffffff")
        self._streaming = False

    def _on_text(self, delta: str) -> None:
        if not self._streaming:
            self._write("JARVIS  ", CYAN, True, newline=True)
            self._streaming = True
        self._write(delta, "#e6f1ff")

    def _on_end(self) -> None:
        self._streaming = False

    def _on_level(self, v: float) -> None:
        self.wave.push(v)
        self.reactor.level = max(self.reactor.level, v)

    # ---------- status
    def _set_status(self, s: str) -> None:
        st = state_of(s)
        self.reactor.set_state(st)
        self.status.setText(s)
        self.listen_state.setText({"listening": "Listening…", "transcribing": "Transcribing…", "hands-free": "Waiting for “Jarvis”"}.get(st, "Idle"))
        live = st in ("listening", "transcribing") or self.ctl.hands_free
        self.mic_live.setText("● MIC LIVE" if live else "")
        col = {"error": RED, "thinking": AMBER, "waiting": AMBER}.get(st, GREEN)
        self.banner.setStyleSheet(f"color: {col};")
        self.banner.setText("● " + {"idle": "ONLINE", "thinking": "THINKING", "running": "EXECUTING", "speaking": "SPEAKING",
                                    "waiting": "AWAITING APPROVAL", "error": "ERROR"}.get(st, st.upper()))

    def _on_status(self, s: str) -> None:
        self._set_status(s)

    def _poll_speaking(self) -> None:
        if state_of(self.status.text()) == "idle" and self.ctl.tts.busy():
            self._set_status("speaking")
        elif self.status.text() == "speaking" and not self.ctl.tts.busy():
            self._set_status("idle")

    # ---------- actions
    def _send(self) -> None:
        t = self.input.text()
        self.input.clear()
        self.ctl.submit(t)

    def _hands_free(self, on: bool) -> None:
        self.ctl.set_hands_free(on)
        self._set_status("hands-free" if on else "idle")

    def _tts_toggle(self, on: bool) -> None:
        self.ctl.tts.enabled = on
        if not on:
            self.ctl.tts.stop()

    def _toggle_compact(self) -> None:
        self._compact = not self._compact
        self.left.setVisible(not self._compact)
        self.right.setVisible(not self._compact)
        self.rail.setVisible(not self._compact)
        if self._compact:
            self.stack.setCurrentIndex(0)
        self.reactor.setMinimumSize(120 if self._compact else 220, 120 if self._compact else 220)
        self.resize(560 if self._compact else 1120, 560 if self._compact else 700)

    def _settings(self) -> None:
        SettingsDialog(self).exec()
        self._refresh_panels()

    def _toggle_visible(self) -> None:
        if self.isVisible():
            self.hide()
        else:
            self.show()
            self.raise_()
            self.activateWindow()
            self.input.setFocus()

    def _approval(self, req: dict) -> None:
        self.show()
        self.raise_()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("JARVIS needs your approval")
        box.setText(req["title"])
        box.setInformativeText(req["detail"])
        allow = box.addButton("Allow", QMessageBox.AcceptRole)
        deny = box.addButton("Deny", QMessageBox.RejectRole)
        box.setDefaultButton(deny)
        box.exec()
        req["result"] = box.clickedButton() is allow
        req["event"].set()
        self._set_status("thinking")

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(make_icon(), self)
        m = QMenu()
        for text, fn in (("Show / hide", self._toggle_visible), ("Talk", self.ctl.toggle_mic),
                         ("Settings", self._settings), ("Quit JARVIS", QApplication.instance().quit)):
            a = QAction(text, self)
            a.triggered.connect(fn)
            m.addAction(a)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: self._toggle_visible() if r == QSystemTrayIcon.Trigger else None)
        self.tray.setToolTip("J.A.R.V.I.S.")
        self.tray.show()
