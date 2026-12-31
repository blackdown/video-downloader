"""
Right-click menu for text boxes.
"""

import sys
import tkinter as tk


def _paste(box) -> None:
    """Replace the selection, as Tk on Linux would insert next to it."""
    if box.winfo_class() == "Entry" and box.selection_present():
        box.delete("sel.first", "sel.last")
    box.event_generate("<<Paste>>")


def _has_clipboard_text(box) -> bool:
    try:
        return bool(box.clipboard_get())
    except tk.TclError:  # Empty, or holding something like a picture
        return False


def build_menu(box) -> tk.Menu:
    """The menu for a text box in its current state."""
    is_entry = box.winfo_class() == "Entry"
    editable = str(box.cget("state")) == "normal"
    selected = box.selection_present() if is_entry else bool(box.tag_ranges("sel"))

    def state(enabled) -> str:
        return "normal" if enabled else "disabled"

    menu = tk.Menu(box, tearoff=False)
    if is_entry:
        menu.add_command(label="Cut", state=state(selected and editable),
                         command=lambda: box.event_generate("<<Cut>>"))
    menu.add_command(label="Copy", state=state(selected), command=lambda: box.event_generate("<<Copy>>"))
    if is_entry:
        menu.add_command(label="Paste", state=state(editable and _has_clipboard_text(box)),
                         command=lambda: _paste(box))
    menu.add_separator()
    menu.add_command(label="Select All", command=lambda: box.event_generate("<<SelectAll>>"))
    return menu


def _show(event) -> str:
    box = event.widget
    box.focus_set()  # Also clears the hint text of an empty box
    menu = build_menu(box)
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        menu.grab_release()
    return "break"


def install(root) -> None:
    """Add the menu to every text box in the app, including other windows."""
    # The right button is number 2 on a Mac, where Ctrl+click is also a right click
    clicks = ("<Button-2>", "<Control-Button-1>") if sys.platform == "darwin" else ("<Button-3>",)
    for click in clicks:
        for box_class in ("Entry", "Text"):
            root.bind_class(box_class, click, _show)
