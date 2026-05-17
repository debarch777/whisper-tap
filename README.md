Whisper Tap (KDE/Wayland) — Global Hotkey Speech-to-Text

Overview
- KDE/Wayland-friendly speech-to-text overlay using faster-whisper (CPU)
- Global hotkey toggles recording and transcription
- Auto-pastes text into the active field via clipboard + paste simulation
- Tray icon shows active/inactive state

Features
- Smooth overlay with waveform + spinner states
- Hotkey toggle (default Ctrl+Alt+Space)
- faster-whisper CPU inference (tiny/base/small)
- Clipboard copy + auto-paste
- Configurable YAML settings
- .desktop entries (launcher + autostart)

System Dependencies (Linux)
- Python 3.9+
- ffmpeg
- xclip
- xdotool
- wtype (Wayland paste fallback)
- wl-clipboard (wl-copy)
- xrandr
- KDE/Plasma (for active output detection via qdbus)

Install (virtualenv recommended)
1) Clone or copy this repo
2) Create venv and install:
   python3 -m venv .venv
   . .venv/bin/activate
   pip install -U pip
   pip install -r requirements.txt
   pip install -e .

3) Install config:
   mkdir -p ~/.config/whisper-tap
   cp config/config.yaml.example ~/.config/whisper-tap/config.yaml

4) Install desktop entries:
   mkdir -p ~/.local/share/applications ~/.config/autostart
   cp assets/whisper-tap.desktop ~/.local/share/applications/
   cp assets/whisper-tap-autostart.desktop ~/.config/autostart/whisper-tap.desktop

5) Run:
   whisper-tap

Usage
- Press Ctrl+Alt+Space to start recording
- Press Ctrl+Alt+Space again to stop and transcribe
- Text is copied to clipboard and auto-pasted (default)

Hotkey on Wayland/KDE
- The app uses pynput for global hotkeys. On some Wayland setups, KDE may restrict it.
- A fallback IPC toggle is supported: `whisper-tap --toggle` sends a toggle to the running app.
- You can bind a KDE global shortcut to run `whisper-tap --toggle`.

Config
Edit ~/.config/whisper-tap/config.yaml
- hotkey: "<ctrl>+<alt>+<space>"
- model_size: tiny | base | small
- language: auto | en | hi | ...
- output_mode: auto_paste | clipboard_only | none

Logs
- ~/.local/share/whisper-tap/whisper-tap.log

Notes
- CPU mode uses int8 compute_type for speed.
- For best results, install the `base` or `small` model if you want higher accuracy.

License
MIT
