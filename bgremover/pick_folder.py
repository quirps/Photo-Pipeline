"""Open a native folder dialog and print the chosen path as JSON.

Run as a subprocess so a GUI toolkit problem cannot take the server down. On a
headless host (WSL, no DISPLAY) it returns an error and the UI falls back to a
typed path.
"""

from __future__ import annotations

import argparse
import json


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--initial", default="")
    parser.add_argument("--title", default="Choose a folder")
    args = parser.parse_args()
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception as exc:  # noqa: BLE001 - report the reason
        print(json.dumps({"ok": False, "error": f"tkinter unavailable: {exc}"}))
        return 2

    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        path = filedialog.askdirectory(
            initialdir=args.initial or None,
            title=args.title,
            mustexist=True,
        )
    except Exception as exc:  # noqa: BLE001 - headless or Tk failure
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass
    print(json.dumps({"ok": True, "path": path or ""}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
