from pathlib import Path


def main() -> None:
    download_dir = Path("downloads")
    if not download_dir.exists():
        raise SystemExit("downloads directory does not exist")
    if not download_dir.is_dir():
        raise SystemExit("downloads path is not a directory")


if __name__ == "__main__":
    main()
