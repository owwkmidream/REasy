from __future__ import annotations

import argparse
import sys
from pathlib import Path


def find_repo_root(explicit_repo_root: str | None) -> Path:
    candidates: list[Path] = []

    if explicit_repo_root:
        candidates.append(Path(explicit_repo_root).expanduser().resolve())

    env_repo_root = Path.cwd()
    env_value = __import__("os").environ.get("REASY_REPO_ROOT")
    if env_value:
        candidates.append(Path(env_value).expanduser().resolve())

    candidates.append(env_repo_root)
    candidates.extend(env_repo_root.parents)

    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if (
            (candidate / "REasy.py").is_file()
            and (candidate / "tools" / "rsz_user_cli.py").is_file()
            and (candidate / "file_handlers").is_dir()
        ):
            return candidate

    raise SystemExit(
        "Could not locate the REasy repo root. "
        "Pass --repo-root or set REASY_REPO_ROOT."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--repo-root")
    args, remaining = parser.parse_known_args(argv)

    repo_root = find_repo_root(args.repo_root)
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from tools.rsz_user_cli import main as cli_main

    return cli_main(remaining)


if __name__ == "__main__":
    raise SystemExit(main())
