#!/usr/bin/env python3
"""SnapWay — estación de grabación y captura de pantalla."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
