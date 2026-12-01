"""
main.py — ponto de entrada do Baixador de Mídia.

Execute com:  python main.py
"""
import os
import sys


def _fix_std_streams() -> None:
    """
    No .exe gerado com --noconsole, sys.stdout/sys.stderr são None e algumas
    bibliotecas (yt-dlp, gallery-dl) quebram ao tentar escrever neles.
    """
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def main() -> None:
    _fix_std_streams()
    import customtkinter as ctk

    ctk.set_appearance_mode("dark")          # tema escuro
    ctk.set_default_color_theme("blue")

    from gui import App
    App().mainloop()


if __name__ == "__main__":
    main()
