"""Top-level launcher entrypoint (safe for direct execution and PyInstaller)."""

from cat_pet.main import main

if __name__ == "__main__":
    raise SystemExit(main())
