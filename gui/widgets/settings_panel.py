"""
Settings panel widget for download options.
"""

import customtkinter as ctk
from tkinter import filedialog
from typing import Callable

from ..models.settings import AppSettings


SPEED_LIMITS = (0, 5, 10, 20, 30, 50, 75, 100, 200, 500)  # Mbit/s


class SettingsPanel(ctk.CTkFrame):
    """
    Settings panel with output folder, quality, and download options.
    """

    def __init__(
        self,
        master,
        settings: AppSettings,
        on_settings_changed: Callable[[AppSettings], None],
        **kwargs
    ):
        super().__init__(master, **kwargs)

        self.settings = settings
        self._on_settings_changed = on_settings_changed

        self._setup_ui()
        self._load_from_settings()

    def _setup_ui(self) -> None:
        """Set up the UI components."""
        # Output folder section
        self._create_folder_section(
            "Output Folder:",
            "output_folder",
            row=0,
        )

        # Quality section
        self._create_quality_section(row=2)

        # Options section
        self._create_options_section(row=5)

        # Login profile section
        self._create_profile_section(row=10)

    def _create_folder_section(self, label: str, setting_key: str, row: int) -> None:
        """Create a folder selection section."""
        label_widget = ctk.CTkLabel(
            self,
            text=label,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        label_widget.grid(row=row, column=0, sticky="w", pady=(10, 2))

        frame = ctk.CTkFrame(self, fg_color="transparent")
        frame.grid(row=row + 1, column=0, sticky="ew", pady=(0, 8))
        frame.grid_columnconfigure(0, weight=1)

        entry = ctk.CTkEntry(frame, height=28)
        entry.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        for event in ("<Return>", "<FocusOut>"):  # Typed or pasted
            entry.bind(event, lambda _: self._save_folder(entry, setting_key))

        browse_btn = ctk.CTkButton(
            frame,
            text="...",
            width=30,
            height=28,
            command=lambda: self._browse_folder(entry, setting_key),
        )
        browse_btn.grid(row=0, column=1)

        # Store reference
        setattr(self, f"_{setting_key}_entry", entry)

    def _create_quality_section(self, row: int) -> None:
        """Create quality selection section."""
        label = ctk.CTkLabel(
            self,
            text="Quality:",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        label.grid(row=row, column=0, sticky="w", pady=(10, 2))

        self._quality_var = ctk.StringVar(value="max")

        # Frame to hold radio buttons side by side
        quality_frame = ctk.CTkFrame(self, fg_color="transparent")
        quality_frame.grid(row=row + 1, column=0, sticky="w", pady=2)

        max_radio = ctk.CTkRadioButton(
            quality_frame,
            text="Max",
            variable=self._quality_var,
            value="max",
            command=self._on_quality_changed,
        )
        max_radio.pack(side="left", padx=(0, 12))

        cap_radio = ctk.CTkRadioButton(
            quality_frame,
            text="1080p",
            variable=self._quality_var,
            value="1080p",
            command=self._on_quality_changed,
        )
        cap_radio.pack(side="left")

        self._h264_var = ctk.BooleanVar()
        h264_check = ctk.CTkCheckBox(
            self,
            text="Prefer H.264 + AAC (MP4)",
            variable=self._h264_var,
            command=self._on_quality_changed,
        )
        h264_check.grid(row=row + 2, column=0, sticky="w", pady=(4, 2))

    def _create_options_section(self, row: int) -> None:
        """Create download options section."""
        label = ctk.CTkLabel(
            self,
            text="Options:",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        label.grid(row=row, column=0, sticky="w", pady=(10, 2))

        self._fast_var = ctk.BooleanVar()
        fast_check = ctk.CTkCheckBox(
            self,
            text="Fast mode (more connections)",
            variable=self._fast_var,
            command=self._on_option_changed,
        )
        fast_check.grid(row=row + 1, column=0, sticky="w", pady=2)

        limit_frame = ctk.CTkFrame(self, fg_color="transparent")
        limit_frame.grid(row=row + 2, column=0, sticky="w", pady=(4, 2))
        ctk.CTkLabel(limit_frame, text="Speed limit:").pack(side="left", padx=(0, 8))
        self._limit_menu = ctk.CTkOptionMenu(
            limit_frame,
            values=[self._limit_text(n) for n in SPEED_LIMITS],
            command=self._on_limit_changed,
            width=120,
            height=26,
        )
        self._limit_menu.pack(side="left")

        # Cookies section
        cookies_label = ctk.CTkLabel(
            self,
            text="Authentication:",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        cookies_label.grid(row=row + 3, column=0, sticky="w", pady=(12, 2))

        self._use_cookies_var = ctk.BooleanVar()
        cookies_check = ctk.CTkCheckBox(
            self,
            text="Use login profile cookies",
            variable=self._use_cookies_var,
            command=self._on_option_changed,
        )
        cookies_check.grid(row=row + 4, column=0, sticky="w", pady=2)

    def _create_profile_section(self, row: int) -> None:
        """Create login profile section."""
        label = ctk.CTkLabel(
            self,
            text="Login Profile:",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        label.grid(row=row, column=0, sticky="w", pady=(12, 2))

        profile_frame = ctk.CTkFrame(self, fg_color="transparent")
        profile_frame.grid(row=row + 1, column=0, sticky="ew", pady=(0, 4))
        profile_frame.grid_columnconfigure(0, weight=1)

        self._profile_status_label = ctk.CTkLabel(
            profile_frame,
            text="",
            font=ctk.CTkFont(size=11),
            anchor="w",
        )
        self._profile_status_label.grid(row=0, column=0, sticky="w")

        self._profile_btn = ctk.CTkButton(
            profile_frame,
            text="Setup Profile",
            height=28,
            width=120,
            command=self._on_setup_profile,
        )
        self._profile_btn.grid(row=1, column=0, sticky="w", pady=(4, 0))

        hint = ctk.CTkLabel(
            self,
            text="Log in to member sites once.\nCookies are used automatically for all downloads.",
            font=ctk.CTkFont(size=10),
            text_color="gray50",
            justify="left",
            anchor="w",
        )
        hint.grid(row=row + 2, column=0, sticky="w")

        self._refresh_profile_status()

    def _refresh_profile_status(self) -> None:
        """Update the profile status label and button text."""
        try:
            from core.browser_detect import is_detection_profile_setup
            ready = is_detection_profile_setup()
        except Exception:
            ready = False

        if ready:
            self._profile_status_label.configure(
                text="Profile: ready",
                text_color="#4caf50",
            )
            self._profile_btn.configure(text="Re-setup Profile", fg_color="gray40", hover_color="gray50")
        else:
            self._profile_status_label.configure(
                text="Profile: not set up",
                text_color="gray60",
            )
            self._profile_btn.configure(text="Setup Profile", fg_color=("#3a7ebf", "#1f538d"), hover_color=("#325882", "#14375e"))

    def _on_setup_profile(self) -> None:
        """Launch the profile setup browser."""
        from core.browser_detect import BROWSER_CLOSE_HINT, setup_detection_profile, reset_detection_profile
        reset_detection_profile()
        self._profile_btn.configure(state="disabled", text="Setting up...")
        self._profile_status_label.configure(text=f"Log in, then: {BROWSER_CLOSE_HINT}", text_color="gray60")

        def on_complete(success: bool, message: str):
            self.after(0, lambda: self._on_setup_complete(success, message))

        setup_detection_profile(on_complete=on_complete)

    def _on_setup_complete(self, success: bool, message: str) -> None:
        self._profile_btn.configure(state="normal")
        self._refresh_profile_status()

    def _save_folder(self, entry: ctk.CTkEntry, setting_key: str) -> None:
        """Use a folder that was typed or pasted. Windows copies paths in quotes."""
        folder = entry.get().strip().strip('"')
        if not folder:
            folder = getattr(self.settings, setting_key)  # Put the old one back
        if folder != entry.get():
            entry.delete(0, "end")
            entry.insert(0, folder)
        if folder != getattr(self.settings, setting_key):
            setattr(self.settings, setting_key, folder)
            self._notify_changed()

    def _browse_folder(self, entry: ctk.CTkEntry, setting_key: str) -> None:
        """Open folder browser dialog."""
        folder = filedialog.askdirectory(
            title=f"Select {setting_key.replace('_', ' ').title()}",
            initialdir=entry.get() or ".",
        )
        if folder:
            entry.delete(0, "end")
            entry.insert(0, folder)
            setattr(self.settings, setting_key, folder)
            self._notify_changed()

    def _on_quality_changed(self) -> None:
        """Handle quality selection change."""
        self.settings.quality_cap_1080p = self._quality_var.get() == "1080p"
        self.settings.prefer_h264 = self._h264_var.get()
        self._notify_changed()

    def _on_option_changed(self) -> None:
        """Handle option checkbox change."""
        self.settings.fast_mode = self._fast_var.get()
        self.settings.no_cookies = not self._use_cookies_var.get()  # Inverted
        self._notify_changed()

    @staticmethod
    def _limit_text(megabits: int) -> str:
        return f"{megabits} Mbit/s" if megabits else "None"

    def _on_limit_changed(self, text: str) -> None:
        """Handle a new speed limit."""
        self.settings.speed_limit = int(text.split()[0]) if text != "None" else 0
        self._notify_changed()

    def _notify_changed(self) -> None:
        """Notify of settings change and save."""
        self.settings.save()
        self._on_settings_changed(self.settings)

    def _load_from_settings(self) -> None:
        """Load UI state from settings."""
        # Output folder
        self._output_folder_entry.delete(0, "end")
        self._output_folder_entry.insert(0, self.settings.output_folder)

        # Quality
        self._quality_var.set("1080p" if self.settings.quality_cap_1080p else "max")
        self._h264_var.set(self.settings.prefer_h264)

        # Options
        self._fast_var.set(self.settings.fast_mode)
        self._limit_menu.set(self._limit_text(self.settings.speed_limit))
        self._use_cookies_var.set(not self.settings.no_cookies)  # Inverted

    def get_settings(self) -> AppSettings:
        """Get current settings."""
        # Update settings from entry fields
        self.settings.output_folder = self._output_folder_entry.get() or "."
        return self.settings
