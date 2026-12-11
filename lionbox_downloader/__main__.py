"""`python -m lionbox_downloader` opens the window; with arguments it runs on the command line."""

import sys


def main() -> int:
    if len(sys.argv) > 1:
        from .cli import main as cli_main

        return cli_main()
    try:
        from .gui import main as gui_main
    except ImportError as e:  # Python built without Tk
        print(f"The window could not open ({e}). Use the command line instead:\n")
        from .cli import build_parser

        build_parser().print_help()
        return 2
    gui_main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
