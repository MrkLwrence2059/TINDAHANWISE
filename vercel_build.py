"""Publish Flask assets at their existing /static URLs through Vercel's CDN."""

from pathlib import Path
import shutil


def main():
    root = Path(__file__).resolve().parent
    shutil.copytree(root / "static", root / "public" / "static", dirs_exist_ok=True)


if __name__ == "__main__":
    main()
