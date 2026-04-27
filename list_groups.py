#!/usr/bin/env python3
"""
List all root-level children of the Classes group.

Author: Deszip
Usage: python list_groups.py [project_path]
"""

import re
import sys

DEFAULT_PROJECT = "ReaddleDocs2.xcodeproj/project.pbxproj"


def main():
    project_path = (
        sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PROJECT
    )

    with open(project_path, 'r', encoding='utf-8') as f:
        content = f.read()

    # Extract PBXGroup section
    grp_match = re.search(
        r'/\* Begin PBXGroup section \*/\n(.*?)'
        r'\n/\* End PBXGroup section \*/',
        content, re.DOTALL,
    )
    if not grp_match:
        print("Error: PBXGroup section not found")
        sys.exit(1)
    grp_section = grp_match.group(1)

    # Extract PBXFileSystemSynchronizedRootGroup section
    sync_section = ''
    sync_match = re.search(
        r'/\* Begin PBXFileSystemSynchronizedRootGroup section \*/\n'
        r'(.*?)\n/\* End PBXFileSystemSynchronizedRootGroup section \*/',
        content, re.DOTALL,
    )
    if sync_match:
        sync_section = sync_match.group(1)

    # Find Classes group
    classes_pattern = (
        r'^\t\t([A-F0-9]{24}) /\* Classes \*/ = \{\n'
        r'(.*?)\n\t\t\};'
    )
    classes_match = re.search(
        classes_pattern, grp_section,
        re.DOTALL | re.MULTILINE,
    )
    if not classes_match:
        print("Error: Classes group not found")
        sys.exit(1)

    classes_uuid = classes_match.group(1)
    classes_body = classes_match.group(2)

    # Extract children UUIDs
    children_match = re.search(
        r'children = \((.*?)\);', classes_body, re.DOTALL,
    )
    if not children_match:
        print("Error: Classes group has no children")
        sys.exit(1)

    child_entries = re.findall(
        r'([A-F0-9]{24}) /\* (.+?) \*/',
        children_match.group(1),
    )

    groups = []
    synced_folders = []
    files = []

    for uuid, name in child_entries:
        # Check if it's a synced folder
        if re.search(
            rf'{uuid} /\*.*?\*/ = \{{isa = '
            r'PBXFileSystemSynchronizedRootGroup',
            sync_section,
        ):
            synced_folders.append((uuid, name))
        # Check if it's a PBXGroup
        elif re.search(
            rf'^\t\t{uuid} /\*.*?\*/ = \{{',
            grp_section,
            re.MULTILINE,
        ):
            groups.append((uuid, name))
        else:
            files.append((uuid, name))

    print(
        f"Classes group: {classes_uuid} "
        f"({len(child_entries)} children)"
    )
    print()

    if groups:
        print(f"Groups ({len(groups)}):")
        for uuid, name in groups:
            print(f"  {uuid}  {name}")
        print()

    if synced_folders:
        print(f"Synced folders ({len(synced_folders)}):")
        for uuid, name in synced_folders:
            print(f"  {uuid}  {name}")
        print()

    if files:
        print(f"Files ({len(files)}):")
        for uuid, name in files:
            print(f"  {uuid}  {name}")
        print()


if __name__ == '__main__':
    main()
