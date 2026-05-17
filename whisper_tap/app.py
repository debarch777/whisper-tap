#!/usr/bin/env python3
import os
import sys
import time
import threading
import queue
import subprocess
import signal
from dataclasses import dataclass

import numpy as np
import sounddevice as sd
import yaml
from faster_whisper import WhisperModel

from PyQt6 import QtCore, QtGui, QtWidgets, QtNetwork

APP_NAME = "Whisper Tap"
CONFIG_PATH = os.path.expanduser("~/.config/whisper-tap/config.yaml")
LOG_PATH = os.path.expanduser("~/.local/share/whisper-tap/whisper-tap.log")


def log(msg: str):
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        pass


@dataclass
class Config:
    hotkey: str = "<ctrl>+<alt>+<space>"
    model_size: str = "tiny"
    language: str = "auto"
    translate: bool = False
    beam_size: int = 5
    vad_filter: bool = True
    compute_type: str = "int8"
    output_mode: str = "auto_paste"
    sample_rate: int = 16000
    channels: int = 1
    overlay_width: int = 520
    overlay_height: int = 200


def load_config() -> Config:
    if not os.path.exists(CONFIG_PATH):
        return Config()
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    cfg = Config()
    for k, v in data.items():
        if hasattr(cfg, k):
            setattr(cfg, k, v)
    return cfg


def run(cmd, check=False):
    return subprocess.run(cmd, shell=True, check=check, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def xdotool_get_active_window_id():
    r = run("xdotool getactivewindow")
    if r.returncode != 0:
        return None
    return r.stdout.strip()


def xdotool_get_focus_window_id():
    r = run("xdotool getwindowfocus")
    if r.returncode != 0:
        return None
    return r.stdout.strip()


def xdotool_focus_window(win_id: str):
    if not win_id:
        return
    run(f"xdotool windowactivate --sync {win_id}")


def xdotool_paste():
    run("xdotool key --clearmodifiers ctrl+v")


def wtype_paste():
    run("wtype -M ctrl -k v -m ctrl")


def xclip_copy(text: str):
    p = subprocess.Popen("xclip -selection clipboard", shell=True, stdin=subprocess.PIPE)
    p.communicate(input=text.encode("utf-8"))


def wl_copy(text: str):
    p = subprocess.Popen("wl-copy", stdin=subprocess.PIPE)
    p.communicate(input=text.encode("utf-8"))


def get_active_output_name():
    try:
        r = run("/usr/lib/qt6/bin/qdbus org.kde.KWin /KWin org.kde.KWin.activeOutputName")
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return None


def get_output_geometry():
    r = run("xrandr --query")
    outputs = {}
    if r.returncode != 0:
        return outputs
    for line in r.stdout.splitlines():
        if " connected" in line:
            parts = line.split()
            name = parts[0]
            for p in parts:
                if "+" in p and "x" in p:
                    geom = p
                    try:
                        wh, xy = geom.split("+")[0], geom.split("+")[1:]
                        w, h = map(int, wh.split("x"))
                        x, y = map(int, xy)
                        outputs[name] = (x, y, w, h)
                    except Exception:
                        pass
                    break
    return outputs


def center_for_active_output(width, height):
    outputs = get_output_geometry()
    active = get_active_output_name()
    if active and active in outputs:
        x, y, w, h = outputs[active]
    else:
        if outputs:
            x, y, w, h = list(outputs.values())[0]
        else:
            return 100, 100
    cx = x + (w - width) // 2
    cy = y + (h - height) // 2
    return cx, cy


class Overlay(QtWidgets.QWidget):
    def __init__(self, cfg: Config):
        super().__init__()
        self.cfg = cfg
        # For Wayland/KDE opacity, we must set some specific hints
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        # If the platform doesn't support opacity, we'll use a solid background
        self.opacity_anim = QtCore.QPropertyAnimation(self, b"windowOpacity")
        self.opacity_anim.setDuration(220)
        self.opacity_anim.setEasingCurve(QtCore.QEasingCurve.Type.InOutQuad)

        self.state_label = QtWidgets.QLabel("Listening...", self)
        self.state_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.state_label.setStyleSheet("color: white; font-size: 18px; font-weight: 600;")

        self.wave = WaveWidget(self)
        self.spinner = Spinner(self)
        self.spinner.hide()

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.addWidget(self.wave, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        layout.addSpacing(8)
        layout.addWidget(self.spinner, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.state_label, alignment=QtCore.Qt.AlignmentFlag.AlignCenter)

        self.resize(self.cfg.overlay_width, self.cfg.overlay_height)
        self.update_position()

    def update_position(self):
        x, y = center_for_active_output(self.width(), self.height())
        self.move(x, y)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(0, 0, -1, -1)
        # fallback to slightly more opaque if windowOpacity is ignored
        alpha = int(220 * self.windowOpacity()) if self.windowOpacity() < 1.0 else 220
        bg = QtGui.QColor(20, 20, 24, alpha)
        painter.setBrush(QtGui.QBrush(bg))
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 40), 1))
        painter.drawRoundedRect(rect, 18, 18)

    def show_listening(self):
        log("Showing listening overlay")
        self.update_position()
        self.state_label.setText("Listening...")
        self.wave.show()
        self.spinner.hide()

        self.show()
        self.raise_()

        self.opacity_anim.stop()
        try:
            self.opacity_anim.finished.disconnect()
        except:
            pass

        self.opacity_anim.setStartValue(0.0)
        self.opacity_anim.setEndValue(1.0)
        self.opacity_anim.start()
        self.wave.start()

    def show_transcribing(self):
        log("Showing transcribing overlay")
        self.state_label.setText("Transcribing...")
        self.wave.stop()
        self.wave.hide()
        self.spinner.show()
        self.spinner.start()

    def fade_out_and_hide(self):
        log("Fading out overlay")
        self.spinner.stop()
        self.wave.stop()
        self.opacity_anim.stop()
        try:
            self.opacity_anim.finished.disconnect()
        except:
            pass
        self.opacity_anim.finished.connect(self._on_fade_out_finished)
        self.opacity_anim.setStartValue(self.windowOpacity())
        self.opacity_anim.setEndValue(0.0)
        self.opacity_anim.start()

    def _on_fade_out_finished(self):
        log("Overlay hidden")
        self.hide()
        try:
            self.opacity_anim.finished.disconnect()
        except:
            pass


class WaveWidget(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._phase = 0.0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self.advance)
        self.setFixedHeight(70)
        self.setFixedWidth(280)

    def start(self):
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        if self._timer.isActive():
            self._timer.stop()
        self.update()

    def advance(self):
        self._phase += 0.2
        self.parent().update()
        self.update()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()
        pen = QtGui.QPen(QtGui.QColor(110, 180, 255, 220), 3)
        painter.setPen(pen)
        path = QtGui.QPainterPath()
        mid = h / 2
        amp = 14
        path.moveTo(0, mid)
        for x in range(0, w, 4):
            y = mid + amp * np.sin((x / 20.0) + self._phase)
            path.lineTo(x, y)
        painter.drawPath(path)


class Spinner(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._angle = 0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self.advance)
        self.setFixedSize(48, 48)

    def start(self):
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        if self._timer.isActive():
            self._timer.stop()
        self.update()

    def advance(self):
        self._angle = (self._angle + 12) % 360
        self.parent().update()
        self.update()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(6, 6, -6, -6)
        pen = QtGui.QPen(QtGui.QColor(255, 255, 255, 220), 3)
        painter.setPen(pen)
        painter.drawArc(rect, self._angle * 16, 120 * 16)


class Tray(QtWidgets.QSystemTrayIcon):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setIcon(self.default_icon(False))
        self.setToolTip(APP_NAME)
        menu = QtWidgets.QMenu()
        quit_action = menu.addAction("Quit")
        quit_action.triggered.connect(QtWidgets.QApplication.quit)
        self.setContextMenu(menu)

    def default_icon(self, active: bool):
        pix = QtGui.QPixmap(64, 64)
        pix.fill(QtCore.Qt.GlobalColor.transparent)
        painter = QtGui.QPainter(pix)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        color = QtGui.QColor(110, 180, 255) if active else QtGui.QColor(200, 200, 200)
        painter.setBrush(color)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.drawEllipse(8, 8, 48, 48)
        painter.end()
        return QtGui.QIcon(pix)

    def set_active(self, active: bool):
        self.setIcon(self.default_icon(active))


class Recorder(threading.Thread):
    def __init__(self, cfg: Config, out_queue: queue.Queue):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.out_queue = out_queue
        self._stop_event = threading.Event()
        self._frames = []

    def run(self):
        def callback(indata, frames, time_info, status):
            self._frames.append(indata.copy())
            if self._stop_event.is_set():
                raise sd.CallbackStop()

        with sd.InputStream(
            samplerate=self.cfg.sample_rate,
            channels=self.cfg.channels,
            dtype="float32",
            callback=callback,
        ):
            while not self._stop_event.is_set():
                sd.sleep(50)

        audio = np.concatenate(self._frames, axis=0) if self._frames else np.zeros((0, self.cfg.channels), dtype=np.float32)
        log(f"Recorded frames: {audio.shape}")
        self.out_queue.put(audio)

    def stop(self):
        self._stop_event.set()


class App(QtCore.QObject):
    toggle_signal = QtCore.pyqtSignal()
    start_signal = QtCore.pyqtSignal()
    stop_signal = QtCore.pyqtSignal()
    transcription_done_signal = QtCore.pyqtSignal(str)

    def __init__(self, cfg: Config):
        super().__init__()
        self.cfg = cfg
        self.overlay = Overlay(cfg)
        self.tray = Tray()
        self.tray.show()

        log(f"Loading model: {self.cfg.model_size}")
        self.model = WhisperModel(
            self.cfg.model_size,
            device="cpu",
            compute_type=self.cfg.compute_type,
        )
        log("Model loaded")

        self.recording = False
        self.recorder = None
        self.audio_queue = queue.Queue()
        self.last_active_window = None

        self.toggle_signal.connect(self.toggle)
        self.start_signal.connect(self.start_recording)
        self.stop_signal.connect(self.stop_recording)
        self.transcription_done_signal.connect(self._handle_transcription_done)

        # IPC server for global shortcut under Wayland
        self.ipc_server = QtNetwork.QLocalServer(self)
        sock_path = os.path.expanduser("~/.local/share/whisper-tap/whisper-tap.sock")
        try:
            if os.path.exists(sock_path):
                os.remove(sock_path)
        except:
            pass
        if self.ipc_server.listen(sock_path):
            self.ipc_server.newConnection.connect(self._on_ipc_connection)
            log(f"IPC server listening at {sock_path}")
        else:
            log(f"IPC server failed: {self.ipc_server.errorString()}")

        # Global hotkey activation via pynput (best-effort, often works on Wayland/KDE)
        try:
            from pynput import keyboard
            self.hotkey_listener = keyboard.GlobalHotKeys({
                self.cfg.hotkey: lambda: self.toggle_signal.emit()
            })
            self.hotkey_listener.start()
            log(f"pynput hotkey listener started for {self.cfg.hotkey}")
        except Exception as e:
            log(f"pynput hotkey failed: {e}")

    def _on_ipc_connection(self):
        sock = self.ipc_server.nextPendingConnection()
        if sock:
            sock.readyRead.connect(lambda s=sock: self._handle_ipc(s))

    def _handle_ipc(self, sock):
        data = bytes(sock.readAll()).decode("utf-8", errors="ignore").strip()
        if data == "TOGGLE":
            self.toggle_signal.emit()
        sock.close()

    def toggle(self):
        log(f"Toggle signal received (recording={self.recording})")
        if not self.recording:
            self.start_signal.emit()
        else:
            self.stop_signal.emit()

    def start_recording(self):
        if self.recording:
            return
        self.recording = True
        log("Recording started")
        self.tray.set_active(True)
        self.overlay.show_listening()

        active = xdotool_get_active_window_id()
        focus = xdotool_get_focus_window_id()
        self.last_active_window = focus or active
        log(f"Target window: {self.last_active_window}")

        self.audio_queue = queue.Queue()
        self.recorder = Recorder(self.cfg, self.audio_queue)
        self.recorder.start()

    def stop_recording(self):
        if not self.recording:
            return
        self.recording = False
        log("Recording stopped")
        self.tray.set_active(False)
        if self.recorder:
            self.recorder.stop()
        self.overlay.show_transcribing()
        threading.Thread(target=self.transcribe_worker, daemon=True).start()

    def transcribe_worker(self):
        log("transcribe_worker started")
        audio = self.audio_queue.get()
        if audio is None or len(audio) == 0:
            text = ""
        else:
            log(f"Transcribing audio {audio.shape}")
            audio_mono = audio[:, 0] if audio.ndim > 1 else audio
            segments, info = self.model.transcribe(
                audio_mono,
                language=None if self.cfg.language == "auto" else self.cfg.language,
                beam_size=self.cfg.beam_size,
                vad_filter=self.cfg.vad_filter,
                task="translate" if self.cfg.translate else "transcribe",
            )
            parts = [seg.text for seg in segments]
            text = "".join(parts).strip()
        log(f"Transcription length: {len(text)}")
        self.transcription_done_signal.emit(text)

    def _handle_transcription_done(self, text: str):
        log(f"Transcription handled: '{text}'")
        if text:
            if self.cfg.output_mode in ("auto_paste", "clipboard_only"):
                xclip_copy(text)
                try:
                    wl_copy(text)
                except Exception:
                    pass

            if self.cfg.output_mode == "auto_paste":
                self.overlay.fade_out_and_hide()

                def do_paste():
                    log(f"Pasting: {text}")
                    try:
                        from pynput.keyboard import Controller
                        c = Controller()
                        c.type(text)
                        log("pynput type done")
                    except Exception as e:
                        log(f"pynput type failed: {e}")

                    try:
                        wtype_paste()
                    except Exception:
                        pass
                    time.sleep(0.05)
                    xdotool_paste()

                QtCore.QTimer.singleShot(260, do_paste)
                return

        self.overlay.fade_out_and_hide()


def main():
    os.environ.setdefault("QT_QPA_PLATFORMTHEME", "kde")
    cfg = load_config()

    if len(sys.argv) > 1 and sys.argv[1] == "--toggle":
        sock_path = os.path.expanduser("~/.local/share/whisper-tap/whisper-tap.sock")
        sock = QtNetwork.QLocalSocket()
        sock.connectToServer(sock_path)
        if sock.waitForConnected(500):
            sock.write(b"TOGGLE")
            sock.flush()
            sock.waitForBytesWritten(500)
            sock.close()
            print("ok")
        else:
            print("not-running")
        return

    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    _core = App(cfg)
    log(f"Started session {os.environ.get('XDG_SESSION_TYPE')}")
    signal.signal(signal.SIGTERM, lambda *args: app.quit())
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
