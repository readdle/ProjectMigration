#!/usr/bin/env python3
"""
Move files on disk to match Xcode group hierarchy using git mv.

Author: Deszip
Usage: python move_files_to_group_structure.py <json_path>
"""

import json
import os
import shutil
import subprocess
import sys


def find_suspicious_items(target_base, files_dict):
    """Scan target folder for files/dirs not in the group.

    files_dict: the 'files' dict from JSON with keys being
    expected relative paths and values having 'disk_path'.

    Returns a list of paths (relative to target_base) that
    exist on disk but are not part of the Xcode group.
    """
    if not os.path.isdir(target_base):
        return []

    # Set of expected post-migration relative paths
    expected = set(files_dict.keys())

    # Set of current disk paths relative to target_base
    # (these are group files at their current locations,
    # they will be moved by git mv)
    known_current = set()
    abs_base = os.path.abspath(target_base)
    for fdata in files_dict.values():
        abs_disk = os.path.abspath(fdata['disk_path'])
        if abs_disk.startswith(abs_base + '/'):
            rel = os.path.relpath(abs_disk, abs_base)
            known_current.add(rel)

    # All known files = expected destinations + current sources
    known_files = expected | known_current

    # Build set of known directory prefixes
    known_dirs = set()
    for f in known_files:
        parts = f.split('/')
        for i in range(1, len(parts)):
            known_dirs.add('/'.join(parts[:i]))

    opaque_exts = {
        '.xcassets', '.xcdatamodeld',
        '.xcmappingmodel', '.bundle',
        '.playground',
    }

    suspicious = []
    for dirpath, dirnames, filenames in os.walk(target_base):
        rel_dir = os.path.relpath(dirpath, target_base)
        if rel_dir == '.':
            rel_dir = ''

        # Don't recurse into opaque bundles
        bundles = [
            d for d in dirnames
            if os.path.splitext(d)[1] in opaque_exts
        ]
        for b in bundles:
            dirnames.remove(b)
            rel_path = (
                f"{rel_dir}/{b}" if rel_dir else b
            )
            if rel_path not in known_files:
                suspicious.append(rel_path)

        # Don't recurse into dirs that are known files
        # (folder references like Lottie animation dirs)
        folder_refs = [
            d for d in dirnames
            if (
                f"{rel_dir}/{d}" if rel_dir else d
            ) in known_files
        ]
        for fr in folder_refs:
            dirnames.remove(fr)

        for fname in filenames:
            if fname == '.DS_Store':
                continue
            rel_path = (
                f"{rel_dir}/{fname}" if rel_dir else fname
            )
            if rel_path not in known_files:
                suspicious.append(rel_path)

        for dname in dirnames:
            rel_path = (
                f"{rel_dir}/{dname}" if rel_dir else dname
            )
            if rel_path not in known_dirs:
                suspicious.append(f"{rel_path}/")

    return sorted(suspicious)


def report_suspicious(target_base, suspicious):
    """Print a warning about untracked items in the folder."""
    if not suspicious:
        return
    print()
    print("!" * 60)
    print("  SUSPICIOUS: Items on disk not in Xcode group")
    print("!" * 60)
    print()
    print(
        f"  The following items exist in '{target_base}' "
        f"but are not part"
    )
    print(
        "  of the migrated group. They were left untouched."
    )
    print()
    for item in suspicious:
        tag = "dir " if item.endswith('/') else "file"
        print(f"  [{tag}] {item}")
    print()


def is_placeholder_dir(path):
    """Return True if dir contains no real files.

    .DS_Store files and empty directories are ignored.
    """
    if not os.path.isdir(path):
        return False

    for _, _, filenames in os.walk(path):
        real_files = [
            f for f in filenames
            if f != '.DS_Store'
        ]
        if real_files:
            return False
    return True


def move_files(json_path, folder_name=None):
    """Move files to match group hierarchy."""
    print(f"\n=== Moving Files to Group Structure ===")
    print(f"JSON: {json_path}")
    print()

    try:
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        print(
            f"Error reading JSON: {e}", file=sys.stderr,
        )
        return False

    group_name = data.get('group_name')
    if not group_name:
        print(
            "Error: 'group_name' missing from JSON",
            file=sys.stderr,
        )
        return False

    parent_path = data.get('parent_path', 'Classes')
    actual_name = folder_name if folder_name else group_name
    target_base = os.path.join(parent_path, actual_name)
    files = data.get('files', {})

    print(f"Group: {group_name}")
    if folder_name and folder_name != group_name:
        print(f"Folder name: {folder_name} (override)")
    print(f"Target base: {target_base}")
    print(f"Files to process: {len(files)}")
    print()

    if not files:
        print(
            "Error: No files found in JSON",
            file=sys.stderr,
        )
        return False

    moved = 0
    skipped = 0
    errors = 0
    error_details = []

    for relative_path, file_data in files.items():
        disk_path = file_data.get('disk_path')
        if not disk_path:
            msg = (
                f"Missing disk_path for: {relative_path}"
            )
            print(f"  ERROR: {msg}")
            print(f"Error: {msg}", file=sys.stderr)
            error_details.append(msg)
            errors += 1
            continue

        target_path = os.path.join(
            target_base, relative_path,
        )
        target_dir = os.path.dirname(target_path)

        # Skip if already at target
        if (os.path.abspath(disk_path)
                == os.path.abspath(target_path)):
            print(
                f"  Skip (already at target): {disk_path}"
            )
            skipped += 1
            continue

        # Check source exists
        if not os.path.exists(disk_path):
            # Source missing — check if already at target
            if os.path.exists(target_path):
                print(
                    f"  Skip (already at target): "
                    f"{target_path}"
                )
                skipped += 1
                continue
            msg = f"Source not found: {disk_path}"
            print(f"  ERROR: {msg}")
            print(f"Error: {msg}", file=sys.stderr)
            error_details.append(msg)
            errors += 1
            continue

        # Create target directory
        if not os.path.isdir(target_dir):
            try:
                os.makedirs(target_dir, exist_ok=True)
                print(f"  Created dir: {target_dir}")
            except OSError as e:
                msg = (
                    f"Cannot create dir {target_dir}: {e}"
                )
                print(f"  ERROR: {msg}")
                print(f"Error: {msg}", file=sys.stderr)
                error_details.append(msg)
                errors += 1
                continue

        # If target path already exists as an empty placeholder
        # tree (e.g. from previous failed attempt), remove it
        # so bundle/folder moves can proceed.
        if (os.path.exists(target_path)
                and os.path.abspath(disk_path)
                != os.path.abspath(target_path)):
            if (os.path.isdir(target_path)
                    and is_placeholder_dir(target_path)):
                try:
                    shutil.rmtree(target_path)
                    print(
                        "  Removed placeholder target dir: "
                        f"{target_path}"
                    )
                except OSError as e:
                    msg = (
                        f"Cannot remove placeholder dir "
                        f"{target_path}: {e}"
                    )
                    print(f"  ERROR: {msg}")
                    print(f"Error: {msg}", file=sys.stderr)
                    error_details.append(msg)
                    errors += 1
                    continue
            else:
                msg = (
                    f"Target already exists: {target_path}"
                )
                print(f"  ERROR: {msg}")
                print(f"Error: {msg}", file=sys.stderr)
                error_details.append(msg)
                errors += 1
                continue

        # Check if file is tracked by git
        tracked = subprocess.run(
            ['git', 'ls-files', '--error-unmatch', disk_path],
            capture_output=True, text=True,
        )

        if tracked.returncode == 0:
            # Tracked — use git mv
            result = subprocess.run(
                ['git', 'mv', disk_path, target_path],
                capture_output=True, text=True,
            )
            if result.returncode != 0:
                detail = result.stderr.strip()
                msg = (
                    f"git mv failed: "
                    f"{disk_path} -> {target_path}"
                )
                if detail:
                    msg += f" ({detail})"
                print(f"  ERROR: {msg}")
                print(f"Error: {msg}", file=sys.stderr)
                error_details.append(msg)
                errors += 1
            else:
                print(
                    f"  Moved: {disk_path} -> {target_path}"
                )
                moved += 1
        else:
            # Untracked — regular move + git add
            try:
                os.rename(disk_path, target_path)
                subprocess.run(
                    ['git', 'add', target_path],
                    capture_output=True, text=True,
                )
                print(
                    f"  Moved (untracked): "
                    f"{disk_path} -> {target_path}"
                )
                moved += 1
            except OSError as e:
                msg = (
                    f"mv failed: "
                    f"{disk_path} -> {target_path}"
                    f" ({e})"
                )
                print(f"  ERROR: {msg}")
                print(f"Error: {msg}", file=sys.stderr)
                error_details.append(msg)
                errors += 1

    print()
    print(f"Summary:")
    print(f"  Moved: {moved}")
    print(f"  Skipped: {skipped}")
    print(f"  Errors: {errors}")
    print()

    if errors > 0:
        # Print error summary to stderr for easy capture
        print(
            f"\n{errors} file(s) failed to move:",
            file=sys.stderr,
        )
        for detail in error_details:
            print(f"  - {detail}", file=sys.stderr)
        return False

    print("All files moved successfully")

    # Check for untracked items in the target folder
    suspicious = find_suspicious_items(
        target_base, data['files'],
    )
    report_suspicious(target_base, suspicious)

    return True


def main():
    args = sys.argv[1:]
    folder_name = None

    if '--folder-name' in args:
        idx = args.index('--folder-name')
        if idx + 1 >= len(args):
            print("Error: --folder-name requires a value")
            sys.exit(1)
        folder_name = args[idx + 1]
        args = args[:idx] + args[idx + 2:]

    if len(args) != 1:
        print(
            "Usage: python move_files_to_group_structure.py "
            "<json_path> [--folder-name <name>]"
        )
        print()
        print("Options:")
        print(
            "  --folder-name  Override target folder name "
            "(for conflict resolution)"
        )
        sys.exit(1)

    json_path = args[0]

    if not os.path.exists(json_path):
        print(f"Error: JSON file not found: {json_path}")
        sys.exit(1)

    success = move_files(json_path, folder_name)
    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()
