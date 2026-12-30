"""
Dialog for browser-based video detection.
"""

import queue
import tkinter
from typing import Callable, List, Optional

import customtkinter as ctk

from core.stream_detect import DetectedVideo
from ..managers.logger import get_logger


class VideoDetectDialog(ctk.CTkToplevel):
    """
    Dialog for detecting videos from a webpage using browser automation.
    """

    def __init__(
        self,
        master,
        on_add_videos: Callable[[List[DetectedVideo]], None],
        browser: str = "chrome",
        **kwargs
    ):
        super().__init__(master, **kwargs)

        self.on_add_videos = on_add_videos
        self.browser = browser
        self._rows: List[tuple] = []  # (video, checkbox variable, title label)
        self._detector = None
        # Detection runs in another thread, which mustn't touch the window. It
        # leaves its updates here for _process_updates().
        self._updates: queue.Queue = queue.Queue()
        self.log = get_logger()

        # Window setup
        self.title("Detect Videos from Page")
        self.geometry("600x450")
        self.minsize(500, 350)

        # Make modal
        self.transient(master)
        self._setup_ui()
        self.after(100, self._make_modal)
        self._process_updates()

    def _make_modal(self) -> None:
        try:
            self.grab_set()
        except tkinter.TclError:
            self.after(100, self._make_modal)  # Not on screen yet
            return
        self.url_entry.focus()

    def _process_updates(self) -> None:
        """Show what the detection thread has reported since last time."""
        while not self._updates.empty():
            handler, args = self._updates.get()
            handler(*args)
        self.after(50, self._process_updates)

    def _later(self, handler: Callable) -> Callable:
        """Wrap a handler so that it can be called from the detection thread."""
        return lambda *args: self._updates.put((handler, args))

    def destroy(self) -> None:
        """Close the window, and the browser if it's still looking."""
        if self._detector:
            self._detector.stop(discard=True)
        super().destroy()

    def _setup_ui(self) -> None:
        """Set up the dialog UI."""
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # URL input section
        input_frame = ctk.CTkFrame(self)
        input_frame.grid(row=0, column=0, sticky="ew", padx=16, pady=(16, 8))
        input_frame.grid_columnconfigure(0, weight=1)

        # Header with browser info
        header_frame = ctk.CTkFrame(input_frame, fg_color="transparent")
        header_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=8, pady=(8, 4))

        ctk.CTkLabel(
            header_frame,
            text="Enter the address of a video, course or collection",
            font=ctk.CTkFont(size=12),
        ).pack(side="left")

        ctk.CTkLabel(
            header_frame,
            text="Uses dedicated browser profile",
            font=ctk.CTkFont(size=11),
            text_color="#6b5b95",
        ).pack(side="right")

        self.url_entry = ctk.CTkEntry(
            input_frame,
            placeholder_text="https://example.com/video-page",
            height=36,
        )
        self.url_entry.grid(row=1, column=0, sticky="ew", padx=(8, 4), pady=(0, 8))
        self.url_entry.bind("<Return>", lambda e: self._on_detect())

        self.detect_button = ctk.CTkButton(
            input_frame,
            text="Detect",
            width=80,
            height=36,
            command=self._on_detect,
        )
        self.detect_button.grid(row=1, column=1, padx=(0, 8), pady=(0, 8))

        self._whole_course = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            input_frame,
            text="Get every video if the page has a list or menu of them",
            variable=self._whole_course,
            font=ctk.CTkFont(size=12),
            checkbox_width=20,
            checkbox_height=20,
        ).grid(row=2, column=0, columnspan=2, sticky="w", padx=8, pady=(0, 8))

        # Status label
        self.status_label = ctk.CTkLabel(
            self,
            text="Enter a URL and click Detect to find videos on the page.",
            font=ctk.CTkFont(size=11),
            text_color="gray60",
        )
        self.status_label.grid(row=1, column=0, sticky="w", padx=24, pady=(0, 8))

        # Results section (scrollable)
        results_frame = ctk.CTkFrame(self)
        results_frame.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 8))
        results_frame.grid_columnconfigure(0, weight=1)
        results_frame.grid_rowconfigure(0, weight=1)

        self.results_scroll = ctk.CTkScrollableFrame(results_frame)
        self.results_scroll.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        self.results_scroll.grid_columnconfigure(0, weight=1)

        # Bottom buttons
        button_frame = ctk.CTkFrame(self, fg_color="transparent")
        button_frame.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 16))

        self.select_all_button = ctk.CTkButton(
            button_frame,
            text="Select All",
            width=90,
            fg_color="gray40",
            hover_color="gray50",
            command=self._on_select_all,
            state="disabled",
        )
        self.select_all_button.pack(side="left", padx=(0, 8))

        self.add_button = ctk.CTkButton(
            button_frame,
            text="Add to Queue",
            width=120,
            fg_color="#2d5a27",
            hover_color="#3d7a37",
            command=self._on_add_to_queue,
            state="disabled",
        )
        self.add_button.pack(side="left")

        self.cancel_button = ctk.CTkButton(
            button_frame,
            text="Close",
            width=80,
            fg_color="gray40",
            hover_color="gray50",
            command=self.destroy,
        )
        self.cancel_button.pack(side="right")

        # Now create the placeholder (after buttons exist)
        self._update_placeholder()

    def _on_detect(self) -> None:
        """Start video detection, or stop it if it's running."""
        if self._detector:
            self._detector.stop()
            self.detect_button.configure(state="disabled", text="Stopping...")
            return

        url = ''.join(self.url_entry.get().split())
        if not url:
            self._set_status("Please enter a URL", error=True)
            return

        if not url.startswith(('http://', 'https://')):
            url = 'https://' + url
            self.url_entry.delete(0, "end")
            self.url_entry.insert(0, url)

        self.log.info(f"[Detect] Starting detection for: {url[:80]}...")
        self.log.info(f"[Detect] Using browser: {self.browser}")

        # Check if Playwright is available
        try:
            from core.browser_detect import detect_videos_async, is_playwright_available
            if not is_playwright_available():
                msg = "Playwright not installed. Run: pip install playwright && playwright install chromium"
                self.log.error(f"[Detect] {msg}")
                self._set_status(msg, error=True)
                return
        except ImportError as e:
            self.log.error(f"[Detect] Import error: {e}")
            self._set_status(f"Import error: {e}", error=True)
            return

        # Clear previous results
        self._clear_results()

        self.detect_button.configure(text="Stop")
        self._set_status("Launching browser...")

        self._detector = detect_videos_async(
            url=url,
            browser=self.browser,
            headless=False,  # Need visible browser for auth
            timeout=15000,
            whole_course=self._whole_course.get(),
            on_complete=self._later(self._finish_detection),
            on_progress=self._later(self._on_progress),
            on_video_found=self._later(self._show_video),
        )

    def _on_progress(self, message: str) -> None:
        self.log.debug(f"[Detect] {message}")
        self._set_status(message)

    def _show_video(self, video: DetectedVideo) -> None:
        """Add a video to the list, or update its title if it's already there."""
        for shown, _, label in self._rows:
            if shown is video:
                label.configure(text=self._describe(video))
                return

        # Hide placeholder if this is the first video
        if not self._rows:
            self.placeholder_label.grid_remove()
            self.select_all_button.configure(state="normal", text="Deselect All")
            self.add_button.configure(state="normal")

        video_frame = ctk.CTkFrame(self.results_scroll, fg_color="gray20")
        video_frame.grid(row=len(self._rows), column=0, sticky="ew", pady=(0, 8))
        video_frame.grid_columnconfigure(2, weight=1)

        selected = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(video_frame, text="", variable=selected, width=24).grid(
            row=0, column=0, rowspan=2, padx=(8, 4), pady=8)

        # Source badge
        source_colors = {
            "cloudflare": "#f6821f",
            "vimeo": "#1ab7ea",
            "youtube": "#ff0000",
            "kinescope": "#6b5b95",
            "getcourse": "#ff6600",
            "mux": "#fa50b5",
        }
        ctk.CTkLabel(
            video_frame,
            text=video.kind.upper() if video.source == "generic" else video.source.upper(),
            height=20,
            corner_radius=4,
            fg_color=source_colors.get(video.source, "gray40"),
            font=ctk.CTkFont(size=10, weight="bold"),
        ).grid(row=0, column=1, sticky="w", padx=(0, 8), pady=(8, 2))

        details = video.quality or ""
        if video.audio_url:
            details += "  Separate audio will be added"
        elif video.video_only:
            details += "  No audio found"
        ctk.CTkLabel(
            video_frame,
            text=details.strip(),
            height=20,
            font=ctk.CTkFont(size=10),
            text_color="#ffb347" if video.video_only else "gray60",
        ).grid(row=0, column=2, sticky="w", pady=(8, 2))

        title_label = ctk.CTkLabel(
            video_frame, text=self._describe(video), font=ctk.CTkFont(size=11), anchor="w")
        title_label.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(0, 8), pady=(0, 8))

        self._rows.append((video, selected, title_label))

    @staticmethod
    def _describe(video: DetectedVideo) -> str:
        text = video.title or video.url
        return text if len(text) <= 80 else text[:77] + "..."

    def _finish_detection(self, videos: List[DetectedVideo], error: Optional[str]) -> None:
        """Handle detection completion."""
        self._detector = None
        self.detect_button.configure(state="normal", text="Detect")

        if error:
            self.log.error(f"[Detect] Detection failed: {error}")
            if "close" in error.lower() and "browser" in error.lower():
                self._set_status(error, error=True)
            else:
                self._set_status(f"Error: {error[:100]}", error=True)
            if not self._rows:
                self.placeholder_label.configure(text="Detection failed. Try again.")
            return

        count = len(self._rows)
        self.log.info(f"[Detect] Detection complete, found {count} video(s)")

        if count == 0:
            self._set_status("No videos found on this page.", error=True)
            self.placeholder_label.configure(text="No videos found.")
        else:
            self._set_status(f"Found {count} video{'s' if count != 1 else ''}. Select videos to add to queue.")

    def _clear_results(self) -> None:
        """Clear previous results."""
        for widget in self.results_scroll.winfo_children():
            widget.destroy()

        self._rows = []

        # Show placeholder again
        self.placeholder_label = ctk.CTkLabel(
            self.results_scroll,
            text="Scanning for videos...",
            font=ctk.CTkFont(size=12),
            text_color="gray50",
        )
        self.placeholder_label.grid(row=0, column=0, pady=40)

        self.select_all_button.configure(state="disabled")
        self.add_button.configure(state="disabled")

        # Force UI update
        self.update_idletasks()

    def _set_status(self, message: str, error: bool = False) -> None:
        """Update status label."""
        color = "#ff6666" if error else "gray60"
        self.status_label.configure(text=message, text_color=color)

    def _update_placeholder(self) -> None:
        """Update placeholder based on profile setup status."""
        from core.browser_detect import is_detection_profile_setup

        if is_detection_profile_setup():
            text = (
                "Ready to detect videos.\n\n"
                "Enter a URL and click Detect."
            )
        else:
            text = (
                "Login profile not set up.\n\n"
                "Go to Settings and click 'Setup Profile'\n"
                "to log in to your video sites first."
            )

        self.placeholder_label = ctk.CTkLabel(
            self.results_scroll,
            text=text,
            font=ctk.CTkFont(size=12),
            text_color="gray50",
        )
        self.placeholder_label.grid(row=0, column=0, pady=30)

    def _on_select_all(self) -> None:
        """Toggle all checkboxes."""
        new_value = not all(selected.get() for _, selected, _ in self._rows)
        for _, selected, _ in self._rows:
            selected.set(new_value)

        # Update button text
        self.select_all_button.configure(text="Deselect All" if new_value else "Select All")

    def _on_add_to_queue(self) -> None:
        """Add selected videos to the download queue."""
        videos = [video for video, selected, _ in self._rows if selected.get()]
        if not videos:
            self._set_status("No videos selected", error=True)
            return

        self.log.info(f"[Detect] Adding {len(videos)} video(s) to queue")
        videos.sort(key=lambda v: v.lesson.position if v.lesson else 0)
        self.on_add_videos(videos)
        self.destroy()
