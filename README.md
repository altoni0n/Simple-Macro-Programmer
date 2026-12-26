# Simple Macro Programmer

A small Windows app to record keyboard and mouse actions, save them as named
macros, and play them back at an adjustable speed.

## Features

- Record keyboard presses/releases, mouse movement, clicks, and scrolling
- Global hotkeys: start/stop recording and playback from any window
- Named macros with rename and delete
- Playback speed control (0.25x–3x), optional start delay, and looping
- Macros are saved as plain JSON files you can inspect or copy

## Requirements

- Windows 10/11
- Python 3.10 or newer

## Quick start

Double-click **`run.bat`** — it installs the Python dependencies on first run
and launches the app.

Or run it manually:

```powershell
pip install -r requirements.txt
python macro.py
```

## Usage

1. (Optional) Type a name for your macro, e.g. `Snap Daily`. Leave it blank to
   auto-name it (`Macro 1`, `Macro 2`, …).
2. Switch to the app or game you want to record in, position your mouse where
   the macro should start, and press **F9**.
3. Do your thing, then press **F9** again to stop. The macro is saved
   automatically and selected in the list.
4. Select the macro, adjust **Speed**, **Start delay**, and **Loop** if you
   want, then press **F10** to play it back, **F10** again to stop.

The **Record** and **Play** buttons do the same things as the hotkeys.

| Hotkey | Action |
| --- | --- |
| `F9` | Start / stop recording |
| `F10` | Start / stop playback of the selected macro |

Because recording starts on the F9 press, move to your start position *before*
pressing it — whatever you did before that isn't recorded.

## Where macros are stored

Each macro is a JSON file in the `macros/` folder next to `macro.py`, named
after the macro (e.g. `macros/Snap Daily.json`). The folder is gitignored, so
your recordings aren't uploaded by accident. Copy a `.json` file to share a
macro with someone else.

## Tips

- Play a macro back with the target window in the same position, size, and
  zoom as when you recorded it — the mouse positions are absolute screen
  coordinates.
- For sequences where the app/game plays animations between steps, start at
  1x. Higher speeds also speed up those animations, and clicks can land
  before buttons appear.
- Playback enforces a minimum 60ms mouse-button hold so very fast clicks
  aren't missed by apps that poll mouse state per frame.

## Limitations

- Playback uses standard synthetic Windows input. Games or apps using raw
  input or anti-cheat may ignore it. Use responsibly and check the rules of
  whatever you're using it with.
- `F9` and `F10` are reserved hotkeys while the app is running: `F9` is never
  recorded, and pressing `F10` inside a macro will stop that playback.

## Project structure

```
macro.py            the whole app (UI, recorder, player, storage)
run.bat             double-click launcher (installs deps, starts the app)
requirements.txt    Python dependencies
macros/             your saved macros (created automatically)
```
