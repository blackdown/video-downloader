"""
URL input widget with batch file support.
"""

import customtkinter as ctk
from tkinter import filedialog
from typing import Callable, Optional


class URLInput(ctk.CTkFrame):
    """
    URL input widget with entry field, filename field, and batch file button.
    """

    def __init__(
        self,
        master,
        on_url_submit: Callable[[str, Optional[str]], None],
        on_batch_file: Callable[[str], None],
        on_url_submit_with_referer: Optional[Callable[[str, Optional[str], Optional[str], Optional[str]], None]] = None,
        **kwargs
    ):
        super().__init__(master, **kwargs)

        self._on_url_submit = on_url_submit
        self._on_batch_file = on_batch_file
        self._on_url_submit_with_referer = on_url_submit_with_referer

        self._setup_ui()

    def _setup_ui(self) -> None:
        """Set up the UI components."""
        self.grid_columnconfigure(0, weight=1)

        # First row: the URL and the buttons
        self.url_entry = ctk.CTkEntry(
            self,
            placeholder_text="Enter video URL...",
            height=36,
        )
        self.url_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.add_button = ctk.CTkButton(
            self,
            text="+ Add",
            width=70,
            height=36,
            command=self._on_add_clicked,
        )
        self.add_button.grid(row=0, column=1, padx=(0, 8))

        self.batch_button = ctk.CTkButton(
            self,
            text="Batch File",
            width=90,
            height=36,
            fg_color="gray40",
            hover_color="gray50",
            command=self._on_batch_clicked,
        )
        self.batch_button.grid(row=0, column=2)

        # Second row: optional details
        options = ctk.CTkFrame(self, fg_color="transparent")
        options.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        options.grid_columnconfigure((0, 1, 2), weight=1, uniform="options")

        # Used as Referer for embedded videos and direct streams
        self.referer_entry = ctk.CTkEntry(
            options, placeholder_text="Source page (optional)", height=30)
        # Muxed with the video when the video URL has no sound of its own
        self.audio_entry = ctk.CTkEntry(
            options, placeholder_text="Audio URL (optional)", height=30)
        self.filename_entry = ctk.CTkEntry(
            options, placeholder_text="Filename (optional)", height=30)
        self._option_entries = (self.referer_entry, self.audio_entry, self.filename_entry)
        for column, entry in enumerate(self._option_entries):
            entry.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else 8, 0))

        for entry in (self.url_entry, *self._option_entries):
            entry.bind("<Return>", self._on_entry_submit)

    def _on_entry_submit(self, event=None) -> None:
        """Handle Enter key in entry."""
        self._on_add_clicked()

    def _on_add_clicked(self) -> None:
        """Handle Add button click."""
        url = ''.join(self.url_entry.get().split())  # Strip ALL whitespace including newlines
        if url:
            referer = ''.join(self.referer_entry.get().split()) or None
            audio_url = ''.join(self.audio_entry.get().split()) or None
            filename = self.filename_entry.get().strip() or None
            if filename:
                filename = ' '.join(filename.split())
            if self._on_url_submit_with_referer:
                self._on_url_submit_with_referer(url, filename, referer, audio_url)
            else:
                self._on_url_submit(url, filename)
            for entry in (self.url_entry, *self._option_entries):
                # delete() on an empty entry would erase its placeholder text
                if entry.get():
                    entry.delete(0, "end")
            self.url_entry.focus_set()  # Ready for the next URL

    def _on_batch_clicked(self) -> None:
        """Handle Batch File button click."""
        filepath = filedialog.askopenfilename(
            title="Select Batch File",
            filetypes=[
                ("Text files", "*.txt"),
                ("All files", "*.*"),
            ],
        )
        if filepath:
            self._on_batch_file(filepath)

    def focus_entry(self) -> None:
        """Focus the URL entry field."""
        self.url_entry.focus_set()

    def set_enabled(self, enabled: bool) -> None:
        """Enable or disable the input."""
        state = "normal" if enabled else "disabled"
        self.url_entry.configure(state=state)
        for entry in self._option_entries:
            entry.configure(state=state)
        self.add_button.configure(state=state)
        self.batch_button.configure(state=state)
