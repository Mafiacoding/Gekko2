"""Source and PyInstaller entry point for Gekko2 Wii U Converter."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gekko2_converter.gui import main

if __name__ == "__main__":
    main()
