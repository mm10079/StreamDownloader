import os
import sys

if __package__ in (None, "") and not getattr(sys, "frozen", False):
    # 直接執行此檔案時（python streamdl_gui/__main__.py）讓套件可被匯入
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from streamdl_gui.app import main

if __name__ == "__main__":
    main()
