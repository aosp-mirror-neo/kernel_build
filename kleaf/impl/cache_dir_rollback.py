# Copyright (C) 2026 The Android Open Source Project
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Rolls back dirty files in a --cache_dir directory after an unclean exit."""

import argparse
import os
import pathlib
import sys

DEFAULT_MARGIN_SEC = 2.0
CONFIG_TAGS_FILENAME = "kleaf_config_tags.json"


def _unlink_if_exists(path: pathlib.Path) -> bool:
    """Unlinks a non-directory entry, adding parent u+w on PermissionError."""
    try:
        os.unlink(path)
        return True
    except (FileNotFoundError, IsADirectoryError):
        return False
    except PermissionError:
        parent = path.parent
        os.chmod(parent, os.stat(parent).st_mode | 0o200)
        try:
            os.unlink(path)
            return True
        except (FileNotFoundError, IsADirectoryError):
            return False


def rollback_dir(
    root: pathlib.Path,
    sentinel: pathlib.Path,
    margin_sec: float = DEFAULT_MARGIN_SEC,
) -> int | None:
    """Removes dirty entries from `root` if `sentinel` exists.

    Leaves `sentinel` and top-level `kleaf_config_tags.json` intact so a kill
    mid-rollback retries from the original sentinel mtime on the next build.

    Returns:
        Number of removed entries if `sentinel` existed, or None if `sentinel`
        was absent (clean cache).
    """
    try:
        sentinel_mtime_ns = os.lstat(sentinel).st_mtime_ns
    except FileNotFoundError:
        return None

    if not root.is_dir():
        return 0

    cutoff_ns = sentinel_mtime_ns - int(margin_sec * 1_000_000_000)
    preserved = {
        os.path.abspath(sentinel),
        os.path.abspath(root / CONFIG_TAGS_FILENAME),
    }

    removed = 0
    stack = [root]

    while stack:
        current = stack.pop()
        with os.scandir(current) as it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(pathlib.Path(entry.path))
                        continue
                except FileNotFoundError:
                    continue

                if os.path.abspath(entry.path) in preserved:
                    continue

                entry_path = pathlib.Path(entry.path)
                if entry.name.startswith(".") and entry.name.endswith(".d"):
                    stem = entry.name[1:-2]
                    if stem and stem not in (".", ".."):
                        for target in (
                            entry_path,
                            current / stem,
                            current / f".{stem}.cmd",
                        ):
                            if os.path.abspath(target) in preserved:
                                continue
                            removed += int(_unlink_if_exists(target))
                        continue

                try:
                    mtime_ns = entry.stat(follow_symlinks=False).st_mtime_ns
                except FileNotFoundError:
                    continue
                if mtime_ns >= cutoff_ns:
                    removed += int(_unlink_if_exists(entry_path))

    return removed


def main(
    cache_dir: pathlib.Path,
    sentinel: pathlib.Path,
    margin_sec: float,
) -> None:
    removed = rollback_dir(cache_dir, sentinel, margin_sec=margin_sec)
    if removed is not None:
        print(
            f"INFO: Previous build in {cache_dir} did not exit cleanly; "
            f"removed {removed} dirty files.",
            file=sys.stderr,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dir",
        dest="cache_dir",
        type=pathlib.Path,
        required=True,
        help="COMMON_OUT_DIR directory to roll back",
    )
    parser.add_argument(
        "--sentinel",
        type=pathlib.Path,
        required=True,
        help="Path to dirty sentinel file whose mtime marks build start",
    )
    parser.add_argument(
        "--margin-sec",
        type=float,
        default=DEFAULT_MARGIN_SEC,
        help="Seconds before sentinel mtime to include in rollback",
    )
    args = parser.parse_args()
    main(**vars(args))
