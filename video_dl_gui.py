#!/usr/bin/env python3
"""
Video Downloader - GUI Application
Supports Vimeo, YouTube, Kinescope, GetCourse, and direct m3u8 streams.
"""

import sys


def main():
    """Launch the GUI application."""
    if "--self-test" in sys.argv:
        from core.selftest import run
        position = sys.argv.index("--self-test") + 1
        sys.exit(run(sys.argv[position] if position < len(sys.argv) else "self-test.txt"))

    # Import here to avoid loading GUI modules when not needed
    from gui.app import MainWindow

    app = MainWindow()
    app.mainloop()


if __name__ == "__main__":
    main()
