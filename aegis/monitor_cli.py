"""Compatibility entrypoint for OS-scheduled GitHub monitoring."""

from aegis.github_monitor import main


if __name__ == "__main__":
    raise SystemExit(main())
