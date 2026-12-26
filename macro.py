"""Simple Macro Programmer.

Record keyboard + mouse, name it, play it back at any speed.
Macros are saved as JSON files in the macros/ folder next to this script.

Hotkeys (global — they work from inside a game, no alt-tabbing needed):
    F9   start / stop recording   (press it already at your start position)
    F10  start / stop playback of the selected macro
"""

import json
import math
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

import customtkinter as ctk
from pynput import keyboard, mouse
from tkinter import messagebox

APP_DIR = Path(__file__).resolve().parent
MACROS_DIR = APP_DIR / "macros"

STOP_RECORD_KEY = keyboard.Key.f9
STOP_PLAY_KEY = keyboard.Key.f10

CLICK_SETTLE_S = 0.015    # pause after moving to a click point, before pressing
MIN_CLICK_HOLD_S = 0.06   # shortest allowed button-down time during playback

RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


# --------------------------------------------------------------------------
# Storage helpers
# --------------------------------------------------------------------------

def sanitize(name: str) -> str:
    """Make a macro name safe to use as a filename."""
    cleaned = "".join(c for c in name if c not in '<>:"/\\|?*').strip().rstrip(". ")
    cleaned = cleaned[:80].strip().rstrip(". ")
    if not cleaned:
        cleaned = "macro"
    if cleaned.lower() in RESERVED_NAMES:
        cleaned += "_"
    return cleaned


def load_macros() -> list[dict]:
    MACROS_DIR.mkdir(exist_ok=True)
    macros = []
    for path in sorted(MACROS_DIR.glob("*.json"), key=lambda p: p.name.lower()):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data.get("name"), str) or not isinstance(data.get("events"), list):
                continue
            data["_path"] = str(path)
            macros.append(data)
        except Exception:
            continue  # skip a corrupt/hand-edited file rather than crashing
    macros.sort(key=lambda m: m["name"].lower())
    return macros


def save_macro(macro: dict) -> Path:
    MACROS_DIR.mkdir(exist_ok=True)
    path = MACROS_DIR / f"{sanitize(macro['name'])}.json"
    clean = {k: v for k, v in macro.items() if not k.startswith("_")}
    path.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    macro["_path"] = str(path)
    return path


def macro_meta(macro: dict) -> str:
    events = macro.get("events", [])
    duration = float(macro.get("duration") or (events[-1]["t"] if events else 0))
    return f"{duration:.1f}s  ·  {len(events)} events"


def fmt_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


# --------------------------------------------------------------------------
# Key encoding (so events survive being saved to JSON)
# --------------------------------------------------------------------------

def encode_key(key) -> dict:
    if isinstance(key, keyboard.Key):
        return {"k": "key", "v": key.name}
    if key.char is not None:
        return {"k": "char", "v": key.char}
    return {"k": "vk", "v": key.vk or 0}


def decode_key(data: dict):
    kind, value = data.get("k"), data.get("v")
    if kind == "key":
        return getattr(keyboard.Key, str(value), keyboard.Key.esc)
    if kind == "char":
        return keyboard.KeyCode.from_char(str(value))
    try:
        return keyboard.KeyCode(vk=int(value))
    except Exception:
        return keyboard.KeyCode(vk=0)


def _ident(encoded: dict) -> tuple:
    return (encoded.get("k"), encoded.get("v"))


# --------------------------------------------------------------------------
# Recorder
# --------------------------------------------------------------------------

class Recorder:
    """Captures keyboard + mouse into a timestamped event list."""

    def __init__(self, on_stop):
        self.events: list[dict] = []
        self.on_stop = on_stop
        self._start = None
        self._stopped = True
        self._lock = threading.Lock()
        self._pressed_keys: set = set()
        self._pressed_buttons: set = set()
        self._last_move = None  # (x, y, t)
        self._kb_listener = None
        self._mouse_listener = None

    @property
    def is_recording(self) -> bool:
        return self._start is not None and not self._stopped

    def elapsed(self) -> float:
        return time.perf_counter() - self._start if self._start else 0.0

    def start(self):
        self._start = time.perf_counter()
        self._stopped = False
        self._kb_listener = keyboard.Listener(
            on_press=self._on_key_press, on_release=self._on_key_release)
        self._mouse_listener = mouse.Listener(
            on_move=self._on_move, on_click=self._on_click, on_scroll=self._on_scroll)
        self._kb_listener.start()
        self._mouse_listener.start()

    def stop(self):
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
        for listener in (self._kb_listener, self._mouse_listener):
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass
        self.on_stop()

    # -- callbacks (run on listener threads; they only append to a list) --

    def _now(self) -> float:
        return time.perf_counter() - self._start

    def _on_key_press(self, key):
        if key == STOP_RECORD_KEY:
            return  # the app's global F9 hotkey handles stopping; never record F9 itself
        encoded = encode_key(key)
        ident = _ident(encoded)
        if ident in self._pressed_keys:  # key auto-repeat
            return
        self._pressed_keys.add(ident)
        self.events.append({"t": self._now(), "type": "key_down", "key": encoded})

    def _on_key_release(self, key):
        if key == STOP_RECORD_KEY:
            return
        encoded = encode_key(key)
        ident = _ident(encoded)
        if ident not in self._pressed_keys:
            return
        self._pressed_keys.discard(ident)
        self.events.append({"t": self._now(), "type": "key_up", "key": encoded})

    def _on_move(self, x, y):
        t = self._now()
        if self._last_move is not None:
            lx, ly, lt = self._last_move
            if abs(x - lx) + abs(y - ly) < 2 and t - lt < 0.03:
                return  # throttle: keeps files small, playback still smooth
        self._last_move = (x, y, t)
        self.events.append({"t": t, "type": "mouse_move", "x": x, "y": y})

    def _on_click(self, x, y, button, pressed):
        name = str(button).split(".")[-1]
        if pressed:
            if name in self._pressed_buttons:
                return
            self._pressed_buttons.add(name)
            self.events.append(
                {"t": self._now(), "type": "mouse_down", "button": name, "x": x, "y": y})
        else:
            if name not in self._pressed_buttons:
                return
            self._pressed_buttons.discard(name)
            self.events.append(
                {"t": self._now(), "type": "mouse_up", "button": name, "x": x, "y": y})

    def _on_scroll(self, x, y, dx, dy):
        self.events.append(
            {"t": self._now(), "type": "scroll", "x": x, "y": y, "dx": int(dx), "dy": int(dy)})


# --------------------------------------------------------------------------
# Player
# --------------------------------------------------------------------------

class Player:
    def __init__(self, events, speed, delay, loop, status_q):
        self.events = events
        self.speed = max(0.05, float(speed))
        self.delay = max(0.0, float(delay))
        self.loop = bool(loop)
        self.status_q = status_q
        self._stop = threading.Event()
        self._held_keys = []
        self._held_buttons = []
        self._press_times: dict = {}

    def stop(self):
        self._stop.set()

    def _wait(self, seconds: float) -> bool:
        """Sleep interruptibly. Returns False if stopped."""
        end = time.perf_counter() + seconds
        while True:
            if self._stop.is_set():
                return False
            remaining = end - time.perf_counter()
            if remaining <= 0:
                return True
            time.sleep(min(0.01, remaining))

    def _wait_until(self, target: float) -> bool:
        while True:
            if self._stop.is_set():
                return False
            remaining = target - time.perf_counter()
            if remaining <= 0:
                return True
            time.sleep(min(0.005, remaining))

    def run(self):
        kb = keyboard.Controller()
        ms = mouse.Controller()
        stopped = False
        try:
            if self.delay > 0:
                self.status_q.put(("countdown", math.ceil(self.delay)))
                end = time.perf_counter() + self.delay
                last_shown = math.ceil(self.delay)
                while time.perf_counter() < end:
                    if self._stop.is_set():
                        break
                    shown = math.ceil(end - time.perf_counter())
                    if shown != last_shown:
                        last_shown = shown
                        self.status_q.put(("countdown", shown))
                    time.sleep(0.05)
            if self._stop.is_set():
                stopped = True
            else:
                self.status_q.put(("playing", None))
                while not self._stop.is_set():
                    if not self._play_once(kb, ms):
                        stopped = True
                        break
                    if not self.loop:
                        break
        finally:
            # Never leave a key/button stuck down if playback was stopped mid-hold.
            for key in self._held_keys:
                try:
                    kb.release(key)
                except Exception:
                    pass
            for button in self._held_buttons:
                try:
                    ms.release(button)
                except Exception:
                    pass
            self.status_q.put(("playback_done", stopped))

    def _play_once(self, kb, ms) -> bool:
        start = time.perf_counter()
        for event in self.events:
            if not self._wait_until(start + float(event.get("t", 0)) / self.speed):
                return False
            self._dispatch(kb, ms, event)
        return True

    def _dispatch(self, kb, ms, event):
        etype = event.get("type")
        try:
            if etype == "key_down":
                key = decode_key(event["key"])
                kb.press(key)
                self._held_keys.append(key)
            elif etype == "key_up":
                key = decode_key(event["key"])
                kb.release(key)
                if key in self._held_keys:
                    self._held_keys.remove(key)
            elif etype == "mouse_move":
                ms.position = (event["x"], event["y"])
            elif etype == "mouse_down":
                button = getattr(mouse.Button, event.get("button", "left"))
                if "x" in event and "y" in event:
                    # Don't trust the last throttled move event — go to the exact
                    # recorded click point and let the target register the hover.
                    ms.position = (event["x"], event["y"])
                    if not self._wait(CLICK_SETTLE_S):
                        return
                ms.press(button)
                self._held_buttons.append(button)
                self._press_times[button] = time.perf_counter()
            elif etype == "mouse_up":
                button = getattr(mouse.Button, event.get("button", "left"))
                if "x" in event and "y" in event:
                    ms.position = (event["x"], event["y"])
                # At high playback speeds a recorded click can shrink to a few ms;
                # apps/emulators polling per frame miss those. Enforce a minimum hold.
                pressed_at = self._press_times.pop(button, None)
                if pressed_at is not None:
                    remaining = MIN_CLICK_HOLD_S - (time.perf_counter() - pressed_at)
                    if remaining > 0:
                        self._wait(remaining)
                ms.release(button)
                if button in self._held_buttons:
                    self._held_buttons.remove(button)
            elif etype == "scroll":
                if "x" in event and "y" in event:
                    ms.position = (event["x"], event["y"])
                ms.scroll(int(event.get("dx", 0)), int(event.get("dy", 0)))
        except Exception:
            pass  # one bad event shouldn't kill the whole playback


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------

class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.title("Simple Macro Programmer")
        self.geometry("680x640")
        self.minsize(560, 520)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.macros = load_macros()
        self.selected_name = None
        self.recording = False
        self.playing = False
        self.recorder = None
        self.player = None
        self._pending_name = None
        self._q: queue.Queue = queue.Queue()

        self._build_ui()
        self._refresh_list()
        self._refresh_controls()
        # Always-on hotkeys so recording/playback can start from inside a game,
        # already positioned at the start point — no alt-tab transit recorded.
        self._hotkey_listener = keyboard.Listener(on_press=self._on_global_key)
        self._hotkey_listener.start()
        self.after(50, self._poll)

    def _on_global_key(self, key):
        """Listener-thread callback: only enqueues; the UI poll does the work."""
        try:
            if key == STOP_RECORD_KEY:
                self._q.put(("hotkey", "f9"))
            elif key == STOP_PLAY_KEY:
                self._q.put(("hotkey", "f10"))
        except Exception:
            pass

    # -- layout ------------------------------------------------------------

    def _build_ui(self):
        pad = {"padx": 20}

        ctk.CTkLabel(self, text="Simple Macro Programmer",
                     font=ctk.CTkFont(size=24, weight="bold")).pack(anchor="w", **pad, pady=(16, 0))
        self.status_label = ctk.CTkLabel(self, text="Ready", text_color="#7cc7ff",
                                         font=ctk.CTkFont(size=13, weight="bold"))
        self.status_label.pack(anchor="w", **pad, pady=(0, 10))

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", **pad)
        self.name_entry = ctk.CTkEntry(row, placeholder_text="Name your macro  (e.g. Snap Daily)")
        self.name_entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.record_btn = ctk.CTkButton(
            row, text="●  Record", width=150, fg_color="#a4262c", hover_color="#7d1a20",
            command=self._toggle_record)
        self.record_btn.pack(side="left")

        ctk.CTkLabel(self, text="YOUR MACROS", text_color="gray70",
                     font=ctk.CTkFont(size=11, weight="bold")).pack(anchor="w", **pad, pady=(16, 4))
        self.list_frame = ctk.CTkScrollableFrame(self, height=170)
        self.list_frame.pack(fill="x", expand=True, **pad)
        self.empty_label = ctk.CTkLabel(
            self.list_frame,
            text="No macros yet.\nName one above and hit Record, then go do your thing in the game.\nOr just alt-tab to your game, stand at your start point, and press F9 to start — F9 again to stop.",
            text_color="gray70", justify="left")

        ctk.CTkLabel(self, text="", font=ctk.CTkFont(size=5)).pack(pady=2)
        self.selected_label = ctk.CTkLabel(self, text="Selected: none", text_color="gray80",
                                           font=ctk.CTkFont(size=13, weight="bold"))
        self.selected_label.pack(anchor="w", **pad, pady=(2, 6))

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", **pad)
        self.play_btn = ctk.CTkButton(btn_row, text="▶  Play", fg_color="#1f7a4d",
                                      hover_color="#15603c", command=self._toggle_play)
        self.play_btn.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.rename_btn = ctk.CTkButton(btn_row, text="Rename", width=100,
                                        fg_color="transparent", border_width=1,
                                        border_color="gray40", command=self._rename_selected)
        self.rename_btn.pack(side="left", padx=(0, 8))
        self.delete_btn = ctk.CTkButton(btn_row, text="Delete", width=100,
                                        fg_color="#5a1f24", hover_color="#47181d",
                                        command=self._delete_selected)
        self.delete_btn.pack(side="left")

        controls = ctk.CTkFrame(self)
        controls.pack(fill="x", **pad, pady=(14, 0))

        self.speed_var = ctk.DoubleVar(value=1.0)
        self.speed_label = ctk.CTkLabel(controls, text="Speed", width=110, anchor="e")
        self.speed_label.pack(side="left", padx=(12, 8), pady=10)
        ctk.CTkSlider(controls, from_=0.25, to=3.0, number_of_steps=55,
                      variable=self.speed_var, command=self._on_speed).pack(side="left", fill="x", expand=True)
        self.speed_value = ctk.CTkLabel(controls, text="1.00x", width=48, anchor="w")
        self.speed_value.pack(side="left", padx=(8, 12))

        delay_row = ctk.CTkFrame(controls, fg_color="transparent")
        delay_row.pack(fill="x")
        self.delay_var = ctk.DoubleVar(value=3.0)
        ctk.CTkLabel(delay_row, text="Start delay", width=110, anchor="e").pack(side="left", padx=(12, 8), pady=(0, 10))
        ctk.CTkSlider(delay_row, from_=0, to=10, number_of_steps=10,
                      variable=self.delay_var, command=self._on_delay).pack(side="left", fill="x", expand=True)
        self.delay_value = ctk.CTkLabel(delay_row, text="3s", width=48, anchor="w")
        self.delay_value.pack(side="left", padx=(8, 12))

        self.loop_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(controls, text="Loop  (repeats until you stop it — handy for AFK farming)",
                        variable=self.loop_var).pack(anchor="w", padx=12, pady=(0, 12))

        ctk.CTkLabel(self, text="F9 — start/stop recording      ·      F10 — start/stop playback (selected macro)",
                     text_color="gray60", font=ctk.CTkFont(size=11)).pack(pady=(12, 14))

    # -- macro list --------------------------------------------------------

    def _refresh_list(self):
        for child in self.list_frame.winfo_children():
            child.destroy()
        if not self.macros:
            self.empty_label = ctk.CTkLabel(
                self.list_frame,
                text="No macros yet.\nName one above and hit Record, then go do your thing in the game.\nOr just alt-tab to your game, stand at your start point, and press F9 to start — F9 again to stop.",
                text_color="gray70", justify="left")
            self.empty_label.pack(anchor="w", padx=8, pady=8)
            return
        for macro in self.macros:
            is_selected = macro["name"] == self.selected_name
            btn = ctk.CTkButton(
                self.list_frame,
                text=f"{macro['name']}\n{macro_meta(macro)}",
                anchor="w", height=46,
                fg_color="#274e7d" if is_selected else "#2b2b2b",
                hover_color="#1f3f66" if is_selected else "#383838",
                font=ctk.CTkFont(size=13),
                command=lambda n=macro["name"]: self._select(n))
            btn.pack(fill="x", padx=4, pady=3)

    def _select(self, name):
        if self.recording or self.playing:
            return
        self.selected_name = name
        self._refresh_list()
        self._refresh_controls()

    def _selected_macro(self):
        for macro in self.macros:
            if macro["name"] == self.selected_name:
                return macro
        return None

    def _refresh_controls(self):
        macro = self._selected_macro()
        self.selected_label.configure(text=f"Selected: {macro['name']}" if macro else "Selected: none")
        can_use = macro is not None and not self.recording
        for btn in (self.rename_btn, self.delete_btn):
            btn.configure(state="normal" if can_use else "disabled")
        if not self.playing:
            self.play_btn.configure(
                state="normal" if (macro is not None and not self.recording) else "disabled",
                text="▶  Play")

    def _set_status(self, text, color="#7cc7ff"):
        self.status_label.configure(text=text, text_color=color)

    # -- naming ------------------------------------------------------------

    def _uniquify(self, name: str, exclude=None) -> str:
        taken = {m["name"].lower() for m in self.macros if m is not exclude}
        candidate = name
        counter = 2
        while candidate.lower() in taken or (
                (MACROS_DIR / f"{sanitize(candidate)}.json").exists()
                and not (exclude is not None and Path(exclude.get("_path", "")) == MACROS_DIR / f"{sanitize(candidate)}.json")):
            candidate = f"{name} ({counter})"
            counter += 1
        return candidate

    def _auto_name(self) -> str:
        taken = {m["name"].lower() for m in self.macros}
        i = 1
        while f"macro {i}" in taken:
            i += 1
        return f"Macro {i}"

    # -- recording -----------------------------------------------------------

    def _toggle_record(self):
        if self.playing:
            return
        if self.recording:
            if self.recorder:
                self.recorder.stop()  # finalises via the queue poll
            return
        name = self.name_entry.get().strip() or self._auto_name()
        self._pending_name = self._uniquify(name)
        self.name_entry.delete(0, "end")
        self.recorder = Recorder(on_stop=lambda: self._q.put(("recorded", None)))
        self.recording = True
        self.recorder.start()
        self.record_btn.configure(text="■  Stop  (F9)")
        self._refresh_controls()
        self._set_status(f"● Recording “{self._pending_name}” …  (F9 to stop)", "#ff6b6b")

    def _finish_recording(self):
        recorder, self.recorder = self.recorder, None
        self.recording = False
        self.record_btn.configure(text="●  Record")
        events = recorder.events if recorder else []
        try:
            for event in events:
                event["t"] = round(float(event["t"]), 3)
        except Exception:
            pass
        macro = {
            "name": self._pending_name or self._auto_name(),
            "created": datetime.now().isoformat(timespec="seconds"),
            "duration": round(events[-1]["t"], 3) if events else 0.0,
            "events": events,
        }
        try:  # if recording was started in-game while minimized, bring the app back
            if self.state() == "iconic":
                self.deiconify()
                self.lift()
        except Exception:
            pass
        if events:
            save_macro(macro)
            self.macros.append(macro)
            self.macros.sort(key=lambda m: m["name"].lower())
            self.selected_name = macro["name"]
            self._set_status(f"Saved “{macro['name']}”  ·  {macro_meta(macro)}", "#7fe0a8")
        else:
            self._set_status("Recording was empty — nothing saved.", "#ffb86b")
        self._refresh_list()
        self._refresh_controls()

    # -- playback ------------------------------------------------------------

    def _toggle_play(self):
        if self.recording:
            return
        if self.playing:
            if self.player:
                self.player.stop()
            return
        macro = self._selected_macro()
        if macro is None or not macro.get("events"):
            self._set_status("No macro selected — pick one in the app first, then press F10.", "#ffb86b")
            return
        self.player = Player(
            events=macro["events"],
            speed=self.speed_var.get(),
            delay=self.delay_var.get(),
            loop=self.loop_var.get(),
            status_q=self._q)
        self.playing = True
        self.play_btn.configure(text="■  Stop  (F10)", state="normal")
        threading.Thread(target=self.player.run, daemon=True).start()
        if self.delay_var.get() > 0:
            self._set_status(f"Playing “{macro['name']}” in {int(math.ceil(self.delay_var.get()))}…  — switch to your game!")
        else:
            self._set_status(f"▶ Playing “{macro['name']}” at {self.speed_var.get():.2f}x …", "#7fe0a8")

    # -- rename / delete -------------------------------------------------------

    def _rename_selected(self):
        macro = self._selected_macro()
        if macro is None:
            return
        dialog = ctk.CTkInputDialog(text="New name for this macro:", title="Rename macro")
        new_name = dialog.get_input()
        if not new_name or not new_name.strip():
            return
        new_name = new_name.strip()
        if new_name.lower() == macro["name"].lower():
            return
        if any(m["name"].lower() == new_name.lower() for m in self.macros if m is not macro):
            messagebox.showwarning("Name taken", f"A macro named “{new_name}” already exists.", parent=self)
            return
        old_path = Path(macro["_path"]) if macro.get("_path") else None
        macro["name"] = new_name
        save_macro(macro)
        new_path = Path(macro["_path"])
        if old_path is not None and old_path != new_path and old_path.exists():
            old_path.unlink()
        self.macros.sort(key=lambda m: m["name"].lower())
        self.selected_name = new_name
        self._refresh_list()
        self._refresh_controls()
        self._set_status(f"Renamed to “{new_name}”", "#7fe0a8")

    def _delete_selected(self):
        macro = self._selected_macro()
        if macro is None:
            return
        if not messagebox.askyesno("Delete macro",
                                   f"Delete “{macro['name']}”?\nThis can't be undone.", parent=self):
            return
        if macro.get("_path") and Path(macro["_path"]).exists():
            try:
                Path(macro["_path"]).unlink()
            except Exception:
                pass
        self.macros.remove(macro)
        self.selected_name = None
        self._refresh_list()
        self._refresh_controls()
        self._set_status(f"Deleted “{macro['name']}”", "#ffb86b")

    # -- sliders / polling -----------------------------------------------------

    def _on_speed(self, value):
        self.speed_value.configure(text=f"{float(value):.2f}x")

    def _on_delay(self, value):
        self.delay_value.configure(text=f"{int(round(float(value)))}s")

    def _poll(self):
        try:
            while True:
                kind, payload = self._q.get_nowait()
                if kind == "hotkey":
                    if payload == "f9":
                        self._toggle_record()
                    else:
                        self._toggle_play()
                elif kind == "recorded":
                    self._finish_recording()
                elif kind == "countdown":
                    name = self.selected_name or "macro"
                    self._set_status(f"▶ Playing “{name}” in {payload}…  — switch to your game!", "#7cc7ff")
                elif kind == "playing":
                    self._set_status("▶ Playing…  (F10 to stop)", "#7fe0a8")
                elif kind == "playback_done":
                    self.playing = False
                    self.player = None
                    self._refresh_controls()
                    self._set_status("Stopped." if payload else "Done.", "#7cc7ff")
        except queue.Empty:
            pass

        if self.recording and self.recorder is not None:
            self._set_status(
                f"● Recording “{self._pending_name}” …  {fmt_time(self.recorder.elapsed())}"
                f"  ·  {len(self.recorder.events)} events  (F9 to stop)", "#ff6b6b")
        self.after(50, self._poll)

    def _on_close(self):
        listener = getattr(self, "_hotkey_listener", None)
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
        if self.recorder is not None:
            try:
                self.recorder.stop()
            except Exception:
                pass
        if self.player is not None:
            self.player.stop()
        self.destroy()


def main():
    try:  # physical pixels everywhere, so recorded and played-back coordinates match
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except Exception:
        pass
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
