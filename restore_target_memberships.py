#!/usr/bin/env python3
"""
Restore Xcode target memberships after filesystem migration.

Author: Deszip
Usage: python restore_target_memberships.py <json_path> <project_path> <group_name>
"""

import json
import re
import sys
import os
from collections import Counter, defaultdict
from secrets import token_hex


class PBXProjectWriter:
    """Writer for modifying Xcode project.pbxproj files"""

    def __init__(self, project_path):
        self.project_path = project_path
        try:
            with open(project_path, 'r', encoding='utf-8') as f:
                self.content = f.read()
        except Exception as e:
            print(f"Error reading project file: {e}")
            sys.exit(1)

    def generate_uuid(self):
        """Generate Xcode-compatible 24-char hex UUID"""
        return token_hex(12).upper()

    def add_synced_root_group(self, group_name, path, parent_uuid, exception_uuids):
        """Add PBXFileSystemSynchronizedRootGroup with inline format"""
        group_uuid = self.generate_uuid()

        # Build exceptions array inline
        if exception_uuids:
            exceptions_list = ', '.join([
                f'{uuid} /* PBXFileSystemSynchronizedBuildFileExceptionSet */'
                for uuid in exception_uuids
            ])
            exceptions_str = f'exceptions = ({exceptions_list}, ); '
        else:
            exceptions_str = ''

        # Single-line format matching existing entries
        entry = (
            f'\t\t{group_uuid} /* {group_name} */ = '
            f'{{isa = PBXFileSystemSynchronizedRootGroup; '
            f'{exceptions_str}'
            f'explicitFileTypes = {{}}; explicitFolders = (); '
            f'path = "{path}"; sourceTree = "<group>"; }};\n'
        )

        # Find PBXFileSystemSynchronizedRootGroup section
        section_start = self.content.find(
            '/* Begin PBXFileSystemSynchronizedRootGroup section */'
        )
        if section_start == -1:
            print(
                "Error: Could not find PBXFileSystemSynchronizedRootGroup section"
            )
            return None

        # Insert after section header
        insert_pos = self.content.find('\n', section_start) + 1
        self.content = self.content[:insert_pos] + entry + self.content[insert_pos:]

        # Add to parent group's children
        self.add_child_to_group(parent_uuid, group_uuid, group_name)

        return group_uuid

    def _ensure_exception_set_section(self):
        """Create PBXFileSystemSynchronizedBuildFileExceptionSet
        section if it doesn't exist yet."""
        marker = (
            '/* Begin '
            'PBXFileSystemSynchronizedBuildFileExceptionSet'
            ' section */'
        )
        if marker in self.content:
            return True

        # Insert before PBXFileSystemSynchronizedRootGroup
        # (alphabetical order of sections)
        anchor = (
            '/* Begin '
            'PBXFileSystemSynchronizedRootGroup'
            ' section */'
        )
        pos = self.content.find(anchor)
        if pos == -1:
            print(
                "Error: Could not find "
                "PBXFileSystemSynchronizedRootGroup "
                "section to insert before"
            )
            return False

        new_section = (
            '/* Begin '
            'PBXFileSystemSynchronized'
            'BuildFileExceptionSet section */\n'
            '/* End '
            'PBXFileSystemSynchronized'
            'BuildFileExceptionSet section */\n\n'
        )
        self.content = (
            self.content[:pos]
            + new_section
            + self.content[pos:]
        )
        return True

    def add_exception_set(
        self, target_uuid, target_name, excluded_files,
    ):
        """Add PBXFileSystemSynchronizedBuildFileExceptionSet.
        Creates the section if it doesn't exist."""
        exception_uuid = self.generate_uuid()

        # Format file paths — always quote to handle
        # special chars (+, spaces, slashes, etc.)
        formatted_files = []
        for path in excluded_files:
            formatted_files.append(
                f'\t\t\t\t"{path}",'
            )

        files_text = '\n'.join(formatted_files)

        entry = (
            f'\t\t{exception_uuid} '
            f'/* PBXFileSystemSynchronized'
            f'BuildFileExceptionSet */ = {{\n'
            f'\t\t\tisa = PBXFileSystemSynchronized'
            f'BuildFileExceptionSet;\n'
            f'\t\t\tmembershipExceptions = (\n'
            f'{files_text}\n'
            f'\t\t\t);\n'
            f'\t\t\ttarget = {target_uuid} '
            f'/* {target_name} */;\n'
            f'\t\t}};\n'
        )

        # Ensure section exists
        if not self._ensure_exception_set_section():
            return None

        section_start = self.content.find(
            '/* Begin '
            'PBXFileSystemSynchronized'
            'BuildFileExceptionSet section */'
        )
        insert_pos = (
            self.content.find('\n', section_start) + 1
        )
        self.content = (
            self.content[:insert_pos]
            + entry
            + self.content[insert_pos:]
        )

        return exception_uuid

    def add_child_to_group(self, parent_uuid, child_uuid, child_name):
        """Add child UUID to parent group's children array"""
        # Match multi-line PBXGroup: UUID on one line, children = ( on a
        # later line (standard format for most groups including Classes)
        pattern = (
            rf'({parent_uuid} /\*[^*]*\*/ = \{{.*?'
            rf'children = \()(.*?)(\n\t\t\t\);)'
        )
        match = re.search(pattern, self.content, re.DOTALL)

        if match:
            children_text = match.group(2)
            new_child = (
                f'\n\t\t\t\t{child_uuid} /* {child_name} */,'
            )
            new_children = children_text + new_child
            replacement = (
                match.group(1) + new_children + match.group(3)
            )
            self.content = (
                self.content[:match.start()]
                + replacement
                + self.content[match.end():]
            )
        else:
            print(
                f"Warning: Could not find parent group {parent_uuid}"
            )

    def _find_target_entry(self, target_uuid, target_name):
        """Find boundaries of a PBXNativeTarget entry.
        Returns (start, end) positions or (None, None)."""
        pattern = (
            rf'^\t\t{re.escape(target_uuid)} /\* '
            rf'{re.escape(target_name)} \*/ = \{{\n'
            rf'.*?\n\t\t\}};'
        )
        match = re.search(
            pattern, self.content,
            re.DOTALL | re.MULTILINE,
        )
        if match:
            return match.start(), match.end()
        return None, None

    def add_group_to_target_synced_groups(
        self, target_uuid, target_name,
        group_uuid, group_name,
    ):
        """Add synced group to target's
        fileSystemSynchronizedGroups."""
        # Find the target entry boundaries first
        # to avoid cross-boundary regex matching
        entry_start, entry_end = self._find_target_entry(
            target_uuid, target_name,
        )
        if entry_start is None:
            print(
                f"Warning: Could not find target "
                f"{target_name} ({target_uuid})"
            )
            return

        entry = self.content[entry_start:entry_end]

        # Try to find existing array within this entry
        fsg_pattern = (
            r'(fileSystemSynchronizedGroups = \()'
            r'(.*?)'
            r'(\n\t\t\t\);)'
        )
        fsg_match = re.search(fsg_pattern, entry, re.DOTALL)

        if fsg_match:
            new_entry = (
                f'\n\t\t\t\t{group_uuid} '
                f'/* {group_name} */,'
            )
            new_text = (
                fsg_match.group(1)
                + fsg_match.group(2) + new_entry
                + fsg_match.group(3)
            )
            entry = (
                entry[:fsg_match.start()]
                + new_text
                + entry[fsg_match.end():]
            )
        else:
            # Array doesn't exist — insert before 'name = '
            name_match = re.search(
                r'(\n\t\t\tname = )', entry,
            )
            if name_match:
                new_array = (
                    f'\n\t\t\tfileSystemSynchronizedGroups = ('
                    f'\n\t\t\t\t{group_uuid} '
                    f'/* {group_name} */,'
                    f'\n\t\t\t);'
                )
                entry = (
                    entry[:name_match.start()]
                    + new_array
                    + entry[name_match.start():]
                )
            else:
                print(
                    f"Warning: Could not find "
                    f"'name' in target "
                    f"{target_name} ({target_uuid})"
                )
                return

        self.content = (
            self.content[:entry_start]
            + entry
            + self.content[entry_end:]
        )

    def update_synced_group_exceptions(
        self, group_uuid, group_name, exception_uuids,
    ):
        """Add or replace exceptions on an existing
        PBXFileSystemSynchronizedRootGroup entry."""
        if exception_uuids:
            exc_list = ', '.join([
                f'{u} /* '
                f'PBXFileSystemSynchronizedBuildFileExceptionSet */'
                for u in exception_uuids
            ])
            exc_str = f'exceptions = ({exc_list}, ); '
        else:
            exc_str = ''

        # Find existing entry
        pattern = (
            rf'(\t\t{re.escape(group_uuid)} /\* '
            rf'{re.escape(group_name)} \*/ = \{{)'
            rf'(isa = PBXFileSystemSynchronizedRootGroup; )'
            rf'((?:exceptions = \([^)]*\); )?)'
        )
        match = re.search(pattern, self.content)
        if not match:
            print(
                f"Error: Could not find synced group "
                f"{group_name} ({group_uuid})"
            )
            return False

        replacement = (
            match.group(1) + match.group(2) + exc_str
        )
        self.content = (
            self.content[:match.start()]
            + replacement
            + self.content[match.end():]
        )
        return True

    def is_group_in_target_synced_groups(
        self, target_uuid, target_name, group_uuid,
    ):
        """Check if a synced group is already registered
        with a target."""
        pattern = (
            rf'{re.escape(target_uuid)} /\* '
            rf'{re.escape(target_name)} \*/ = \{{.*?'
            rf'fileSystemSynchronizedGroups = \('
            rf'.*?{re.escape(group_uuid)}.*?\)'
        )
        return bool(
            re.search(pattern, self.content, re.DOTALL)
        )

    def write(self):
        """Write modified content back to file"""
        try:
            with open(self.project_path, 'w', encoding='utf-8') as f:
                f.write(self.content)
        except Exception as e:
            print(f"Error writing project file: {e}")
            sys.exit(1)


def calculate_file_path_in_group(file_path, group_name):
    """Calculate relative path within group folder"""
    # Just use the filename since files are organized in subdirectories
    return os.path.basename(file_path)


def restore_with_synced_group(
    json_path, project_path, group_name,
    group_path, dry_run=False,
):
    """Restore target memberships using filesystem
    synchronized group"""

    print(f"\n=== Restoring Target Memberships ===")
    if dry_run:
        print(f"*** DRY RUN — no changes will be written ***")
    print(f"Group: {group_name}")
    print(f"JSON: {json_path}")
    print(f"Project: {project_path}")
    print()

    # Read memberships
    try:
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception as e:
        print(f"Error reading JSON file: {e}")
        return False

    print(f"Loaded {len(data['files'])} file memberships")
    print()

    writer = PBXProjectWriter(project_path)

    # Analyze target distribution
    target_counts = Counter()
    for file_data in data['files'].values():
        for target in file_data['targets']:
            target_counts[target] += 1

    print("Target distribution from JSON:")
    for target in ['Documents', 'DocumentsDemo', 'PDFExpert', 'PDFExpert Demo']:
        count = target_counts.get(target, 0)
        print(f"  {target}: {count} files")
    print()

    # Find Classes group UUID
    classes_pattern = r'([A-F0-9]{24}) /\* Classes \*/ = \{'
    classes_match = re.search(classes_pattern, writer.content)

    if not classes_match:
        print("Error: Could not find Classes group UUID")
        return False

    classes_group_uuid = classes_match.group(1)
    print(f"Found Classes group UUID: {classes_group_uuid}")
    print()

    # Determine which targets have at least one file
    targets_with_files = set()
    for file_data in data['files'].values():
        for target in file_data['targets']:
            targets_with_files.add(target)

    total_files = len(data['files'])

    print("Target membership:")
    for target_name in data['targets']:
        count = target_counts.get(target_name, 0)
        included = target_name in targets_with_files
        status = "will include group" if included else "skip"
        print(f"  {target_name}: {count}/{total_files} files ({status})")
    print()

    # Create exception sets only for targets that include the group
    print("Calculating target exceptions...")

    exception_uuids = []

    for target_name, target_uuid in data['targets'].items():
        if target_name not in targets_with_files:
            print(f"  {target_name}: Not included (no files)")
            continue

        excluded_files = []

        for file_path, file_data in data['files'].items():
            if target_name not in file_data['targets']:
                excluded_files.append(file_path)

        if excluded_files:
            print(
                f"  {target_name}: "
                f"Excluding {len(excluded_files)} files"
            )
            exception_uuid = writer.add_exception_set(
                target_uuid, target_name, excluded_files
            )

            if exception_uuid:
                exception_uuids.append(exception_uuid)
        else:
            print(
                f"  {target_name}: "
                f"No exclusions (all files included)"
            )

    print()
    print(f"Created {len(exception_uuids)} exception sets")
    print()

    # Create synced root group with exception UUIDs
    print(
        f"Creating filesystem synchronized group "
        f"for '{group_name}'..."
    )
    group_uuid = writer.add_synced_root_group(
        group_name, group_path,
        classes_group_uuid, exception_uuids,
    )

    if not group_uuid:
        print("Error: Failed to create synced root group")
        return False

    print(f"Created group with UUID: {group_uuid}")
    print()

    # Register group in each relevant target's
    # fileSystemSynchronizedGroups array
    print("Registering group with targets...")
    for target_name, target_uuid in data['targets'].items():
        if target_name not in targets_with_files:
            continue
        writer.add_group_to_target_synced_groups(
            target_uuid, target_name,
            group_uuid, group_name,
        )
        print(f"  Added to {target_name}")

    print()

    # Write back
    if dry_run:
        print("Dry run — skipping write")
    else:
        print("Writing modified project file...")
        writer.write()

    print()
    print(
        f"  Created filesystem synchronized group "
        f"for '{group_name}'"
    )
    print(
        f"  Added {len(exception_uuids)} target exception sets"
    )
    print(
        f"  Registered with "
        f"{len(targets_with_files)} targets"
    )
    print()

    return True


def restore_membership_for_folder(
    membership_path, project_path, folder_name,
):
    """Restore target memberships for an existing
    PBXFileSystemSynchronizedRootGroup folder.

    Reads a simple membership JSON (file -> [targets]),
    finds the synced folder in the project, creates
    exception sets and registers with targets.
    """
    print(f"\n=== Restoring Membership for Folder ===")
    print(f"Folder: {folder_name}")
    print(f"Membership: {membership_path}")
    print(f"Project: {project_path}")
    print()

    # Read membership file
    try:
        with open(membership_path, 'r', encoding='utf-8') as f:
            membership = json.load(f)
    except Exception as e:
        print(f"Error reading membership file: {e}")
        return False

    print(f"Loaded {len(membership)} file memberships")
    print()

    writer = PBXProjectWriter(project_path)

    # Find the synced group by folder name
    section = ''
    section_marker = (
        '/* Begin PBXFileSystemSynchronizedRootGroup section */'
    )
    start = writer.content.find(section_marker)
    if start != -1:
        end = writer.content.find(
            '/* End PBXFileSystemSynchronizedRootGroup section */',
            start,
        )
        if end != -1:
            section = writer.content[start:end]

    # Try quoted and unquoted path
    group_uuid = None
    for name_variant in [folder_name, f'"{folder_name}"']:
        pattern = (
            rf'([A-F0-9]{{24}}) /\* '
            rf'{re.escape(folder_name)} \*/ = \{{'
        )
        m = re.search(pattern, section)
        if m:
            group_uuid = m.group(1)
            break

    if not group_uuid:
        print(
            f"Error: Could not find synced folder "
            f"'{folder_name}' in project.\n"
            f"Make sure it is a "
            f"PBXFileSystemSynchronizedRootGroup."
        )
        return False

    print(f"Found synced folder UUID: {group_uuid}")
    print()

    # Discover all targets dynamically from the project
    target_section_text = ''
    t_marker = '/* Begin PBXNativeTarget section */'
    t_start = writer.content.find(t_marker)
    if t_start != -1:
        t_end = writer.content.find(
            '/* End PBXNativeTarget section */', t_start,
        )
        if t_end != -1:
            target_section_text = writer.content[
                t_start:t_end
            ]

    target_name_to_uuid = {}
    t_pattern = (
        r'^\t\t([A-F0-9]{24}) /\* (.+?) \*/ = \{\n'
        r'(.*?)\n\t\t\};'
    )
    for tm in re.finditer(
        t_pattern, target_section_text,
        re.DOTALL | re.MULTILINE,
    ):
        target_name_to_uuid[tm.group(2)] = tm.group(1)

    # Determine which targets have files
    targets_with_files = set()
    target_counts = Counter()
    for fpath, targets in membership.items():
        for t_name in targets:
            targets_with_files.add(t_name)
            target_counts[t_name] += 1

    total_files = len(membership)
    print("Target membership:")
    for t_name in sorted(targets_with_files):
        count = target_counts[t_name]
        t_uuid = target_name_to_uuid.get(t_name)
        status = "OK" if t_uuid else "NOT FOUND"
        print(
            f"  {t_name}: {count}/{total_files} "
            f"files ({status})"
        )
    print()

    # Verify all target names resolve to UUIDs
    missing_targets = [
        t for t in targets_with_files
        if t not in target_name_to_uuid
    ]
    if missing_targets:
        print(
            f"Error: These targets not found in project: "
            f"{missing_targets}"
        )
        return False

    # Create exception sets
    print("Creating exception sets...")
    exception_uuids = []

    for t_name in sorted(targets_with_files):
        t_uuid = target_name_to_uuid[t_name]

        excluded = [
            fpath for fpath, targets in membership.items()
            if t_name not in targets
        ]

        if excluded:
            print(
                f"  {t_name}: "
                f"Excluding {len(excluded)} files"
            )
            exc_uuid = writer.add_exception_set(
                t_uuid, t_name, excluded,
            )
            if exc_uuid:
                exception_uuids.append(exc_uuid)
        else:
            print(
                f"  {t_name}: "
                f"No exclusions (all files included)"
            )

    print()
    print(f"Created {len(exception_uuids)} exception sets")
    print()

    # Update synced group with exception references
    print("Updating synced group exceptions...")
    writer.update_synced_group_exceptions(
        group_uuid, folder_name, exception_uuids,
    )

    # Register group with each relevant target
    print("Registering group with targets...")
    registered = 0
    for t_name in sorted(targets_with_files):
        t_uuid = target_name_to_uuid[t_name]

        if writer.is_group_in_target_synced_groups(
            t_uuid, t_name, group_uuid,
        ):
            print(f"  {t_name}: already registered")
            continue

        writer.add_group_to_target_synced_groups(
            t_uuid, t_name, group_uuid, folder_name,
        )
        print(f"  {t_name}: added")
        registered += 1

    print()

    # Write back
    print("Writing modified project file...")
    writer.write()

    print()
    print(
        f"  Updated synced folder '{folder_name}'"
    )
    print(
        f"  {len(exception_uuids)} exception sets"
    )
    print(
        f"  Registered with {registered} new targets"
    )
    print()

    return True


def main():
    args = sys.argv[1:]
    folder_path = None
    dry_run = False

    if '--dry-run' in args:
        args.remove('--dry-run')
        dry_run = True

    if '--folder-path' in args:
        idx = args.index('--folder-path')
        if idx + 1 >= len(args):
            print("Error: --folder-path requires a value")
            sys.exit(1)
        folder_path = args[idx + 1]
        args = args[:idx] + args[idx + 2:]

    if len(args) != 3:
        print(
            "Usage: python restore_target_memberships.py "
            "<json_path> <project_path> <group_name> "
            "[--folder-path <path>] [--dry-run]"
        )
        print()
        print("Options:")
        print(
            "  --folder-path  Override folder path on disk "
            "(for conflict resolution)"
        )
        print(
            "  --dry-run      Run without writing changes "
            "to the project file"
        )
        print()
        print("Example:")
        print(
            "  python restore_target_memberships.py \\\n"
            "    \"/tmp/xcode_target_memberships_Statistics"
            ".json\" \\\n"
            "    \"ReaddleDocs2.xcodeproj/project.pbxproj\""
            " \\\n"
            "    \"Statistics\""
        )
        sys.exit(1)

    json_path = args[0]
    project_path = args[1]
    group_name = args[2]

    # Use folder_path override or default to group_name
    group_path = folder_path if folder_path else group_name

    success = restore_with_synced_group(
        json_path, project_path, group_name,
        group_path, dry_run=dry_run,
    )

    if success:
        print("✓ Target memberships restored successfully")
        print()
        print("Next steps:")
        print("1. Open Xcode and verify the folder appears correctly")
        print("2. Build all targets to verify no files are missing")
        print("3. Check file memberships in File Inspector")
        return 0
    else:
        print("✗ Failed to restore target memberships")
        return 1


if __name__ == '__main__':
    sys.exit(main())
