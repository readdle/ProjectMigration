#!/usr/bin/env python3
"""
Extract Xcode target memberships for files in a group.

Author: Deszip
Usage: python extract_target_memberships.py <group_name> <project_path> [--parent-path <path>]
"""

import json
import os
import re
import sys
from collections import defaultdict


class PBXProjectParser:
    """Parser for Xcode project.pbxproj files"""

    def __init__(self, project_path):
        self.project_path = project_path
        self.content = self.read_project()
        self.sections = self.parse_sections()
        self.collected_group_uuids = []
        self.nested_synced_groups = []
        self.nested_synced_files = []
        # Discover all targets and build phases dynamically
        (
            self.target_uuids,
            self.build_phase_to_target,
        ) = self._discover_targets()

    def read_project(self):
        """Read project.pbxproj file"""
        try:
            with open(self.project_path, 'r', encoding='utf-8') as f:
                return f.read()
        except Exception as e:
            print(f"Error reading project file: {e}")
            sys.exit(1)

    def parse_sections(self):
        """Extract key sections from pbxproj"""
        sections = {}

        section_names = [
            'PBXFileReference',
            'PBXBuildFile',
            'PBXGroup',
            'PBXSourcesBuildPhase',
            'PBXResourcesBuildPhase',
            'PBXNativeTarget',
            'PBXFileSystemSynchronizedRootGroup',
            'PBXFileSystemSynchronized'
            'BuildFileExceptionSet',
        ]

        for section_name in section_names:
            sections[section_name] = self.extract_section(section_name)

        return sections

    def extract_section(self, section_name):
        """Extract a section like /* Begin PBXFileReference */ ... /* End */"""
        pattern = (
            rf'/\* Begin {section_name} section \*/\n'
            rf'(.*?)'
            rf'\n/\* End {section_name} section \*/'
        )
        match = re.search(pattern, self.content, re.DOTALL)
        if match:
            return match.group(1)
        return ""

    def _discover_targets(self):
        """Parse PBXNativeTarget section to discover all targets
        and map their build phases back to target UUIDs."""
        target_uuids = {}  # target_uuid -> target_name
        build_phase_to_target = {}  # phase_uuid -> target_uuid

        section = self.sections.get('PBXNativeTarget', '')
        if not section:
            return target_uuids, build_phase_to_target

        # Each target entry: UUID /* Name */ = { ... };
        pattern = (
            r'^\t\t([A-F0-9]{24}) /\* (.+?) \*/ = \{\n'
            r'(.*?)\n\t\t\};'
        )
        for m in re.finditer(
            pattern, section, re.DOTALL | re.MULTILINE
        ):
            t_uuid = m.group(1)
            t_name = m.group(2)
            t_body = m.group(3)

            target_uuids[t_uuid] = t_name

            # Map all build phase UUIDs to this target
            phases_match = re.search(
                r'buildPhases = \((.*?)\);',
                t_body, re.DOTALL,
            )
            if phases_match:
                phase_uuids = re.findall(
                    r'([A-F0-9]{24})',
                    phases_match.group(1),
                )
                for p_uuid in phase_uuids:
                    build_phase_to_target[p_uuid] = t_uuid

        return target_uuids, build_phase_to_target

    def find_group_by_name(self, group_name):
        """Find PBXGroup UUID by name (first match)"""
        matches = self.find_all_groups_by_name(group_name)
        if matches:
            return matches[0][0], matches[0][1]
        return None, None

    def find_all_groups_by_name(self, group_name):
        """Find ALL PBXGroup/SyncedGroup entries with given name.
        Returns list of (uuid, section_type) tuples."""
        results = []
        for section_name in [
            'PBXGroup',
            'PBXFileSystemSynchronizedRootGroup',
        ]:
            pattern = (
                rf'([A-F0-9]{{24}}) /\* '
                rf'{re.escape(group_name)} \*/ = \{{'
            )
            for m in re.finditer(
                pattern, self.sections.get(section_name, '')
            ):
                results.append((m.group(1), section_name))
        return results

    def find_group_by_uuid(self, uuid):
        """Find a group by its UUID directly.
        Returns (uuid, section_type) or (None, None)."""
        for section_name in [
            'PBXGroup',
            'PBXFileSystemSynchronizedRootGroup',
        ]:
            section = self.sections.get(section_name, '')
            pattern = rf'{uuid} /\* .+? \*/ = \{{'
            if re.search(pattern, section):
                return uuid, section_name
        return None, None

    def get_group_hierarchy_path(self, target_uuid):
        """Trace parent groups to build a hierarchy path string
        like 'Classes/Models/VFS/iCloud'."""
        section = self.sections.get('PBXGroup', '')
        # Build child->parent map
        parent_map = {}
        group_entries = re.finditer(
            r'([A-F0-9]{24}) /\* (.+?) \*/ = \{'
            r'[^}]*?children = \((.*?)\);',
            section, re.DOTALL,
        )
        for m in group_entries:
            g_uuid = m.group(1)
            children_text = m.group(3)
            child_uuids = re.findall(
                r'([A-F0-9]{24})', children_text
            )
            for c in child_uuids:
                parent_map[c] = g_uuid

        # Walk up from target_uuid
        chain = []
        current = target_uuid
        visited = set()
        while current and current not in visited:
            visited.add(current)
            name = self.get_group_name(current)
            if name:
                chain.append(name)
            current = parent_map.get(current)

        chain.reverse()
        return '/'.join(chain) if chain else '(root)'

    def get_group_direct_files(self, group_uuid):
        """Get list of direct file names in a group (non-recursive)."""
        pattern = (
            rf'^\t\t{group_uuid} /\* [^*]+ \*/ = \{{\n'
            rf'(.*?)\n\t\t\}};'
        )
        match = re.search(
            pattern, self.sections['PBXGroup'],
            re.DOTALL | re.MULTILINE,
        )
        if not match:
            return [], []

        group_content = match.group(1)
        children_match = re.search(
            r'children = \((.*?)\);', group_content, re.DOTALL
        )
        if not children_match:
            return [], []

        child_uuids = re.findall(
            r'([A-F0-9]{24})', children_match.group(1)
        )

        files = []
        subgroups = []
        for child_uuid in child_uuids:
            if self.is_file_reference(child_uuid):
                name = self.get_file_name(child_uuid)
                if name:
                    files.append(name)
            elif self.is_group(child_uuid):
                name = self.get_group_name(child_uuid)
                if name:
                    subgroups.append(name)
        return files, subgroups

    def get_group_path_attribute(self, group_uuid):
        """Get the 'path' attribute of a group (None if virtual/name-only)"""
        pattern = rf'^\t\t{group_uuid} /\* [^*]+ \*/ = \{{\n(.*?)\n\t\t\}};'
        match = re.search(
            pattern, self.sections['PBXGroup'],
            re.DOTALL | re.MULTILINE,
        )
        if match:
            group_content = match.group(1)
            path_match = re.search(r'path = (.*?);', group_content)
            if path_match:
                return path_match.group(1).strip('"')
        return None

    def get_group_files(
        self, group_uuid, section_type='PBXGroup',
        path_prefix='', disk_path_prefix=''
    ):
        """Recursively collect all file UUIDs in a group.

        Returns list of (uuid, relative_path, disk_path_prefix) tuples.
        """
        if section_type == 'PBXFileSystemSynchronizedRootGroup':
            print(
                f"Warning: Group is a filesystem synchronized group. "
                f"Cannot enumerate files from project file."
            )
            return []

        # Find group entry in PBXGroup section
        pattern = rf'^\t\t{group_uuid} /\* [^*]+ \*/ = \{{\n(.*?)\n\t\t\}};'
        match = re.search(
            pattern, self.sections['PBXGroup'],
            re.DOTALL | re.MULTILINE,
        )
        if not match:
            return []

        group_content = match.group(1)

        # Extract children array
        children_match = re.search(
            r'children = \((.*?)\);', group_content, re.DOTALL
        )
        if not children_match:
            return []

        children_text = children_match.group(1)

        # Extract child UUIDs
        child_pattern = r'([A-F0-9]{24})'
        child_uuids = re.findall(child_pattern, children_text)

        # Recursively process children (could be files or subgroups)
        all_files = []
        for child_uuid in child_uuids:
            # Check if it's a file
            if self.is_file_reference(child_uuid):
                all_files.append((child_uuid, path_prefix, disk_path_prefix))
            # Check if it's a subgroup
            elif self.is_group(child_uuid):
                self.collected_group_uuids.append(child_uuid)
                subgroup_name = self.get_group_name(child_uuid)
                # Build new logical path prefix (always uses group name)
                new_prefix = (
                    f"{path_prefix}{subgroup_name}/"
                    if path_prefix
                    else f"{subgroup_name}/"
                )
                # Build new disk path prefix:
                # groups with 'path' attr have a real dir on disk
                # groups with only 'name' are virtual
                subgroup_path = self.get_group_path_attribute(child_uuid)
                if subgroup_path:
                    new_disk_prefix = f"{disk_path_prefix}{subgroup_path}/"
                else:
                    new_disk_prefix = disk_path_prefix
                all_files.extend(
                    self.get_group_files(
                        child_uuid,
                        path_prefix=new_prefix,
                        disk_path_prefix=new_disk_prefix,
                    )
                )
            # Check if it's a nested synced folder
            elif self.is_synced_group(child_uuid):
                self._process_nested_synced_group(
                    child_uuid,
                    path_prefix,
                    disk_path_prefix,
                )

        return all_files

    def _process_nested_synced_group(
        self, child_uuid, path_prefix,
        disk_path_prefix,
    ):
        """Handle a nested synced folder found inside
        a PBXGroup. Enumerates its files from disk and
        records them for inclusion in the migration."""
        synced_name = self.get_synced_group_name(
            child_uuid
        )
        synced_path = self.get_synced_group_path(
            child_uuid
        )
        if not synced_name or not synced_path:
            return

        new_prefix = (
            f"{path_prefix}{synced_name}/"
            if path_prefix
            else f"{synced_name}/"
        )
        new_disk_prefix = (
            f"{disk_path_prefix}{synced_path}/"
        )

        synced_targets = self.get_synced_group_targets(
            child_uuid
        )
        synced_exceptions = (
            self.get_synced_group_exception_sets(
                child_uuid
            )
        )

        self.nested_synced_groups.append({
            'uuid': child_uuid,
            'name': synced_name,
            'path': synced_path,
            'targets': synced_targets,
            'exceptions': {
                k: sorted(v)
                for k, v in synced_exceptions.items()
            },
        })

        # Enumerate files from disk
        disk_folder = new_disk_prefix.rstrip('/')
        synced_file_entries = (
            self.enumerate_synced_folder_files(
                disk_folder,
            )
        )

        print(
            f"  Nested synced folder: {synced_name} "
            f"({len(synced_file_entries)} files, "
            f"targets: {', '.join(synced_targets)})"
        )

        for fname, rel_in_synced, full_disk in (
            synced_file_entries
        ):
            # Compute per-file target list
            file_targets = list(synced_targets)
            for t_name, excluded in (
                synced_exceptions.items()
            ):
                if (rel_in_synced in excluded
                        and t_name in file_targets):
                    file_targets.remove(t_name)

            self.nested_synced_files.append({
                'file_name': fname,
                'relative_path': (
                    f"{new_prefix}{rel_in_synced}"
                ),
                'disk_path': full_disk,
                'targets': file_targets,
                'from_synced_group': child_uuid,
            })

    def get_group_name(self, group_uuid):
        """Get the display name of a group.

        Searches within the group's own entry only to avoid
        matching attributes from other groups.
        """
        # Find the group's full entry block
        # ^ + MULTILINE ensures we match the definition at
        # 2-tab indentation, not a child reference at 4 tabs
        pattern = (
            rf'^\t\t{group_uuid} /\* (.+?) \*/ = \{{\n'
            rf'(.*?)\n\t\t\}};'
        )
        match = re.search(
            pattern, self.sections['PBXGroup'],
            re.DOTALL | re.MULTILINE,
        )
        if not match:
            return ""

        comment_name = match.group(1)
        group_body = match.group(2)

        # Check for explicit name attribute within this entry
        name_match = re.search(
            r'name = "(.*?)";', group_body
        )
        if name_match:
            return name_match.group(1)

        # Unquoted name
        name_match = re.search(
            r'name = ([^";]+);', group_body
        )
        if name_match:
            return name_match.group(1).strip()

        # Fall back to the comment name
        return comment_name

    def is_file_reference(self, uuid):
        """Check if UUID is a PBXFileReference"""
        # PBXFileReference entries are single-line definitions,
        # so matching uuid + = { on same line is safe
        pattern = rf'{uuid} /\*[^*]+\*/ = \{{isa = PBXFileReference'
        return bool(re.search(
            pattern, self.sections['PBXFileReference']
        ))

    def is_group(self, uuid):
        """Check if UUID is a PBXGroup definition (not just
        a child reference). Looks for 'UUID /* name */ = {'
        which only appears in group definitions."""
        pattern = rf'{uuid} /\*[^*]+\*/ = \{{'
        return bool(re.search(
            pattern, self.sections['PBXGroup']
        ))

    def is_synced_group(self, uuid):
        """Check if UUID is a
        PBXFileSystemSynchronizedRootGroup."""
        section = self.sections.get(
            'PBXFileSystemSynchronizedRootGroup', ''
        )
        if not section:
            return False
        pattern = (
            rf'{uuid} /\*[^*]+\*/ = \{{isa = '
            rf'PBXFileSystemSynchronizedRootGroup'
        )
        return bool(re.search(pattern, section))

    def get_synced_group_name(self, uuid):
        """Get display name of a synced root group."""
        section = self.sections.get(
            'PBXFileSystemSynchronizedRootGroup', ''
        )
        pattern = rf'{uuid} /\* (.+?) \*/ ='
        match = re.search(pattern, section)
        return match.group(1) if match else None

    def get_synced_group_path(self, uuid):
        """Get path attribute of a synced root group."""
        section = self.sections.get(
            'PBXFileSystemSynchronizedRootGroup', ''
        )
        pattern = (
            rf'{uuid} /\*[^*]+\*/ = \{{.*?'
            rf'path = (.*?);'
        )
        match = re.search(pattern, section)
        if match:
            return match.group(1).strip('"')
        return None

    def get_synced_group_targets(self, synced_uuid):
        """Find targets that include this synced group in
        their fileSystemSynchronizedGroups.
        Returns list of target names."""
        targets = []
        section = self.sections.get(
            'PBXNativeTarget', ''
        )
        pattern = (
            r'^\t\t([A-F0-9]{24}) /\* (.+?) \*/ = \{\n'
            r'(.*?)\n\t\t\};'
        )
        for m in re.finditer(
            pattern, section,
            re.DOTALL | re.MULTILINE,
        ):
            t_name = m.group(2)
            t_body = m.group(3)
            fsg_match = re.search(
                r'fileSystemSynchronizedGroups'
                r' = \((.*?)\);',
                t_body, re.DOTALL,
            )
            if (fsg_match
                    and synced_uuid
                    in fsg_match.group(1)):
                targets.append(t_name)
        return targets

    def get_synced_group_exception_sets(
        self, synced_uuid,
    ):
        """Parse exception sets for a synced group.
        Returns dict: target_name -> set of excluded paths.
        Empty dict means all files go to all targets."""
        section = self.sections.get(
            'PBXFileSystemSynchronizedRootGroup', ''
        )
        pattern = (
            rf'{synced_uuid} /\*[^*]+\*/ = \{{.*?'
            rf'exceptions = \((.*?)\)'
        )
        match = re.search(pattern, section)
        if not match:
            return {}

        exc_uuids = re.findall(
            r'([A-F0-9]{24})', match.group(1),
        )
        if not exc_uuids:
            return {}

        exc_section = self.sections.get(
            'PBXFileSystemSynchronized'
            'BuildFileExceptionSet', '',
        )
        if not exc_section:
            return {}

        result = {}
        for exc_uuid in exc_uuids:
            exc_pattern = (
                rf'{exc_uuid}.*?= \{{\n(.*?)\n\t\t\}};'
            )
            exc_match = re.search(
                exc_pattern, exc_section, re.DOTALL,
            )
            if not exc_match:
                continue
            body = exc_match.group(1)

            target_match = re.search(
                r'target = [A-F0-9]{24}'
                r' /\* (.+?) \*/',
                body,
            )
            if not target_match:
                continue

            excluded = set()
            members_match = re.search(
                r'membershipExceptions = \((.*?)\);',
                body, re.DOTALL,
            )
            if members_match:
                excluded = set(re.findall(
                    r'"([^"]+)"',
                    members_match.group(1),
                ))
            result[target_match.group(1)] = excluded

        return result

    def enumerate_synced_folder_files(
        self, disk_path,
    ):
        """Walk disk dir and return list of
        (file_name, relative_path, abs_disk_path).
        Opaque bundles treated as single files."""
        files = []
        if not os.path.isdir(disk_path):
            return files

        opaque_exts = {
            '.xcassets', '.xcdatamodeld',
            '.xcmappingmodel', '.bundle',
            '.playground',
        }

        for dirpath, dirnames, filenames in os.walk(
            disk_path,
        ):
            bundles = [
                d for d in dirnames
                if os.path.splitext(d)[1]
                in opaque_exts
            ]
            for b in bundles:
                dirnames.remove(b)
                rel = os.path.relpath(
                    os.path.join(dirpath, b),
                    disk_path,
                )
                files.append((
                    b, rel,
                    os.path.join(dirpath, b),
                ))

            for fname in filenames:
                if fname == '.DS_Store':
                    continue
                full = os.path.join(dirpath, fname)
                rel = os.path.relpath(full, disk_path)
                files.append((fname, rel, full))

        return files

    def get_file_path(self, file_uuid):
        """Get relative path for file UUID"""
        pattern = (
            rf'{file_uuid} /\* (.*?) \*/ = \{{.*?'
            rf'path = (.*?);'
        )
        match = re.search(
            pattern, self.sections['PBXFileReference'],
            re.DOTALL,
        )
        if match:
            path = match.group(2).strip('"')
            return path
        return None

    def get_file_source_tree(self, file_uuid):
        """Get sourceTree attribute for a file reference.

        Common values:
          '<group>'     - path relative to the group
          'SOURCE_ROOT' - path relative to project root
        """
        pattern = (
            rf'{file_uuid} /\* [^*]+ \*/ = \{{.*?'
            rf'sourceTree = (.*?);'
        )
        match = re.search(
            pattern, self.sections['PBXFileReference'],
            re.DOTALL,
        )
        if match:
            return match.group(1).strip('"')
        return '"<group>"'

    def get_file_name(self, file_uuid):
        """Get filename from comment for file UUID"""
        pattern = rf'{file_uuid} /\* (.*?) \*/ ='
        match = re.search(pattern, self.sections['PBXFileReference'])
        if match:
            return match.group(1)
        return None

    def get_file_targets(self, file_uuid):
        """Get list of targets that include this file"""
        # Find all PBXBuildFile entries for this file
        pattern = (
            rf'([A-F0-9]{{24}}).*?fileRef = {file_uuid}'
        )
        build_file_uuids = re.findall(
            pattern, self.sections['PBXBuildFile']
        )

        if not build_file_uuids:
            return [], {}

        file_targets = []
        build_files_by_target = {}

        for bf_uuid in build_file_uuids:
            target_uuid = self.find_target_for_build_file(
                bf_uuid
            )
            if target_uuid:
                t_name = self.target_uuids.get(target_uuid)
                if t_name:
                    file_targets.append(t_name)
                    build_files_by_target[t_name] = bf_uuid

        return file_targets, build_files_by_target

    def find_target_for_build_file(self, build_file_uuid):
        """Find which target contains the given build file UUID.
        Searches Sources and Resources build phases."""
        for section_name in [
            'PBXSourcesBuildPhase',
            'PBXResourcesBuildPhase',
        ]:
            section = self.sections.get(section_name, '')
            if not section:
                continue
            # Match each phase entry and its files list
            pattern = (
                r'([A-F0-9]{24}) /\* [^*]+ \*/ = \{.*?'
                r'files = \((.*?)\);'
            )
            for m in re.finditer(
                pattern, section, re.DOTALL
            ):
                phase_uuid = m.group(1)
                files_text = m.group(2)
                if build_file_uuid in files_text:
                    return self.build_phase_to_target.get(
                        phase_uuid
                    )

        return None

    def find_file_ref_by_name(self, file_name):
        """Find PBXFileReference UUID by filename.
        Returns list of (uuid, path) tuples for all matches."""
        escaped = re.escape(file_name)
        pattern = (
            rf'([A-F0-9]{{24}}) /\* {escaped} \*/ = '
            rf'\{{isa = PBXFileReference;.*?'
            rf'path = (.*?);'
        )
        results = []
        for m in re.finditer(
            pattern,
            self.sections['PBXFileReference'],
            re.DOTALL,
        ):
            uuid = m.group(1)
            path = m.group(2).strip('"')
            results.append((uuid, path))
        return results


def extract_target_memberships(
    group_name, project_path, parent_path='Classes',
    group_uuid_override=None,
):
    """Main extraction function"""
    print(f"\n=== Extracting Target Memberships ===")
    print(f"Group: {group_name}")
    print(f"Parent path: {parent_path}")
    print(f"Project: {project_path}")
    if group_uuid_override:
        print(f"Group ID: {group_uuid_override}")
    print()

    parser = PBXProjectParser(project_path)

    if group_uuid_override:
        # Direct UUID lookup
        group_uuid, section_type = parser.find_group_by_uuid(
            group_uuid_override
        )
        if not group_uuid:
            print(
                f"Error: Group with UUID "
                f"'{group_uuid_override}' not found"
            )
            return None
    else:
        # Name-based lookup with disambiguation
        all_matches = parser.find_all_groups_by_name(group_name)

        if not all_matches:
            print(f"Error: Group '{group_name}' not found")
            return None

        if len(all_matches) > 1:
            print(
                f"Error: Found {len(all_matches)} groups "
                f"named '{group_name}'."
            )
            print(
                "Re-run with --group-id <UUID> to "
                "specify the correct one."
            )
            print()
            for uuid, stype in all_matches:
                path = parser.get_group_hierarchy_path(uuid)
                files, subgroups = (
                    parser.get_group_direct_files(uuid)
                )
                print(f"  UUID: {uuid}")
                print(f"  Path: {path}")
                print(f"  Type: {stype}")
                if subgroups:
                    print(f"  Subgroups ({len(subgroups)}):")
                    for sg in subgroups:
                        print(f"    {sg}/")
                if files:
                    print(f"  Files ({len(files)}):")
                    for fn in files:
                        print(f"    {fn}")
                print()
            return None

        group_uuid, section_type = all_matches[0]

    print(f"Found group UUID: {group_uuid}")
    print(f"Group type: {section_type}")
    print()

    # Determine initial disk_path_prefix from parent path
    # and whether the group itself has a path attribute
    group_path_attr = parser.get_group_path_attribute(group_uuid)
    if group_path_attr:
        initial_disk_prefix = f"{parent_path}/{group_path_attr}/"
    else:
        initial_disk_prefix = f"{parent_path}/"

    # Get all files in group
    # Returns list of (uuid, relative_path, disk_path_prefix) tuples
    file_entries = parser.get_group_files(
        group_uuid, section_type,
        disk_path_prefix=initial_disk_prefix,
    )

    if not file_entries:
        print(
            "Warning: No files found in group "
            "or group is filesystem synchronized"
        )
        print(
            "For filesystem synchronized groups, "
            "files are auto-discovered from disk"
        )
        return None

    print(f"Found {len(file_entries)} files in group")
    print()

    # Collect all group UUIDs (root + nested)
    all_group_uuids = (
        [group_uuid] + parser.collected_group_uuids
    )

    # Build inverse map: target_name -> target_uuid
    name_to_uuid = {
        v: k for k, v in parser.target_uuids.items()
    }

    # Extract memberships for each file
    files_dict = {}
    files_with_targets = 0
    files_without_targets = 0

    for file_uuid, relative_path, disk_prefix in file_entries:
        file_name = parser.get_file_name(file_uuid)

        if not file_name:
            print(
                f"Warning: Could not find name "
                f"for file UUID {file_uuid}"
            )
            continue

        file_ref_path = (
            parser.get_file_path(file_uuid) or file_name
        )
        source_tree = parser.get_file_source_tree(
            file_uuid
        )

        targets, build_files = parser.get_file_targets(
            file_uuid
        )

        if targets:
            files_with_targets += 1
        else:
            files_without_targets += 1

        full_relative_path = f"{relative_path}{file_name}"

        # SOURCE_ROOT paths are relative to project root,
        # not to the group — use them as-is
        if source_tree == 'SOURCE_ROOT':
            disk_path = file_ref_path
        else:
            disk_path = f"{disk_prefix}{file_ref_path}"

        files_dict[full_relative_path] = {
            'file_ref_uuid': file_uuid,
            'file_name': file_name,
            'disk_path': disk_path,
            'targets': targets,
            'build_files': build_files,
        }

    # Merge files from nested synced folders
    for sf in parser.nested_synced_files:
        rel_path = sf['relative_path']
        files_dict[rel_path] = {
            'file_ref_uuid': '',
            'file_name': sf['file_name'],
            'disk_path': sf['disk_path'],
            'targets': sf['targets'],
            'build_files': {},
            'from_synced_group': sf['from_synced_group'],
        }
        if sf['targets']:
            files_with_targets += 1
        else:
            files_without_targets += 1

    print(f"Summary:")
    print(f"  Files with targets: {files_with_targets}")
    print(
        f"  Files without targets: {files_without_targets}"
    )
    if parser.nested_synced_files:
        print(
            f"  From nested synced folders: "
            f"{len(parser.nested_synced_files)}"
        )
    print()

    # Scan disk folder for files not in the Xcode group.
    # These files will be auto-discovered by the synced
    # folder and need proper exclusion entries.
    folder_path = os.path.join(parent_path, group_name)
    extra_files_count = 0
    if os.path.isdir(folder_path):
        known_disk_paths = set()
        for fdata in files_dict.values():
            known_disk_paths.add(
                os.path.abspath(fdata['disk_path'])
            )

        opaque_exts = {
            '.xcassets', '.xcdatamodeld',
            '.xcmappingmodel', '.bundle',
            '.playground',
        }

        # Known relative paths — dirs matching these
        # are folder references (treated as single files)
        known_rel_paths = set(files_dict.keys())

        for dirpath, dirnames, filenames in os.walk(
            folder_path,
        ):
            # Don't recurse into opaque bundles;
            # they are treated as single file refs
            bundles = [
                d for d in dirnames
                if os.path.splitext(d)[1] in opaque_exts
            ]
            # Also treat dirs matching known file paths
            # as opaque (folder references)
            folder_refs = [
                d for d in dirnames
                if d not in [b for b in bundles]
                and os.path.relpath(
                    os.path.join(dirpath, d),
                    folder_path,
                ) in known_rel_paths
            ]
            for fr in folder_refs:
                dirnames.remove(fr)
                frfull = os.path.join(dirpath, fr)
                if (os.path.abspath(frfull)
                        in known_disk_paths):
                    continue
                # Already known from group extraction
                frrel = os.path.relpath(
                    frfull, folder_path,
                )
                if frrel in files_dict:
                    continue

            for b in bundles:
                dirnames.remove(b)
                bfull = os.path.join(dirpath, b)
                if (os.path.abspath(bfull)
                        in known_disk_paths):
                    continue
                brel = os.path.relpath(
                    bfull, folder_path,
                )
                if brel in files_dict:
                    # Keep entry extracted from PBXGroup.
                    # Overwriting it here can replace the real
                    # source path with a stale on-disk duplicate.
                    continue
                refs = parser.find_file_ref_by_name(b)
                targets = []
                build_files = {}
                file_uuid = None
                for ref_uuid, ref_path in refs:
                    t, bf = parser.get_file_targets(
                        ref_uuid,
                    )
                    if t or ref_path == b:
                        targets = t
                        build_files = bf
                        file_uuid = ref_uuid
                        break
                files_dict[brel] = {
                    'file_ref_uuid': file_uuid or '',
                    'file_name': b,
                    'disk_path': bfull,
                    'targets': targets,
                    'build_files': build_files,
                    'extra_on_disk': True,
                }
                extra_files_count += 1

            for fname in filenames:
                if fname == '.DS_Store':
                    continue
                full = os.path.join(dirpath, fname)
                if os.path.abspath(full) in known_disk_paths:
                    continue

                rel = os.path.relpath(full, folder_path)
                if rel in files_dict:
                    # Keep original file-ref mapping when a file
                    # with the same relative path already exists.
                    continue

                # Look up file reference by name
                refs = parser.find_file_ref_by_name(fname)
                targets = []
                build_files = {}
                file_uuid = None

                # Find the matching ref (may have
                # multiple files with same name)
                for ref_uuid, ref_path in refs:
                    t, bf = parser.get_file_targets(
                        ref_uuid,
                    )
                    if t or ref_path == fname:
                        targets = t
                        build_files = bf
                        file_uuid = ref_uuid
                        break

                files_dict[rel] = {
                    'file_ref_uuid': file_uuid or '',
                    'file_name': fname,
                    'disk_path': full,
                    'targets': targets,
                    'build_files': build_files,
                    'extra_on_disk': True,
                }
                extra_files_count += 1

        if extra_files_count:
            print(
                f"Extra files on disk (not in group): "
                f"{extra_files_count}"
            )
            for rel, fdata in sorted(files_dict.items()):
                if fdata.get('extra_on_disk'):
                    t = fdata['targets'] or ['(none)']
                    print(
                        f"  {rel}: {', '.join(t)}"
                    )
            print()

    # Build targets dict from actual file memberships
    # Only include targets that have at least one file
    relevant_targets = {}
    target_counts = defaultdict(int)
    for file_data in files_dict.values():
        for t_name in file_data['targets']:
            target_counts[t_name] += 1
            if t_name not in relevant_targets:
                t_uuid = name_to_uuid.get(t_name)
                if t_uuid:
                    relevant_targets[t_name] = t_uuid

    print("Target distribution:")
    for t_name in sorted(target_counts.keys()):
        count = target_counts[t_name]
        print(f"  {t_name}: {count} files")
    print()

    result = {
        'group_name': group_name,
        'group_uuid': group_uuid,
        'group_uuids': all_group_uuids,
        'parent_path': parent_path,
        'targets': relevant_targets,
        'files': files_dict,
        'nested_synced_groups': (
            parser.nested_synced_groups
        ),
    }

    return result


def parse_optional_arg(args, flag):
    """Extract an optional --flag value from args list."""
    if flag not in args:
        return args, None
    idx = args.index(flag)
    if idx + 1 >= len(args):
        print(f"Error: {flag} requires a value")
        sys.exit(1)
    value = args[idx + 1]
    remaining = args[:idx] + args[idx + 2:]
    return remaining, value


def main():
    args = sys.argv[1:]

    args, parent_path = parse_optional_arg(args, '--parent-path')
    if parent_path is None:
        parent_path = 'Classes'

    args, group_id = parse_optional_arg(args, '--group-id')

    if len(args) != 2:
        print(
            "Usage: python extract_target_memberships.py "
            "<group_name> <project_path>"
        )
        print(
            "       [--parent-path <path>] "
            "[--group-id <UUID>]"
        )
        print()
        print("Options:")
        print("  --parent-path  Parent path (default: Classes)")
        print(
            "  --group-id     Group UUID (to disambiguate "
            "groups with same name)"
        )
        print()
        print("Example:")
        print(
            "  python extract_target_memberships.py "
            "\"Statistics\" \\"
        )
        print(
            "    \"ReaddleDocs2.xcodeproj/project.pbxproj\""
        )
        sys.exit(1)

    group_name = args[0]
    project_path = args[1]

    result = extract_target_memberships(
        group_name, project_path, parent_path, group_id
    )

    if result:
        # Create safe filename from group name
        safe_group_name = group_name.replace('/', '_').replace(' ', '_')
        output_file = f"/tmp/xcode_target_memberships_{safe_group_name}.json"

        with open(output_file, 'w', encoding='utf-8') as f:
            json.dump(result, f, indent=2, ensure_ascii=False)

        # Also save a simple membership file (file -> targets)
        membership = {}
        for fpath, fdata in result['files'].items():
            membership[fpath] = fdata['targets']
        membership_file = (
            f"/tmp/xcode_membership_{safe_group_name}.json"
        )
        with open(membership_file, 'w', encoding='utf-8') as f:
            json.dump(
                membership, f, indent=2, ensure_ascii=False,
            )

        print(f"✓ Extracted {len(result['files'])} files")
        print(f"✓ Saved to: {output_file}")
        print(f"✓ Membership: {membership_file}")
        print()
        return 0
    else:
        print("✗ Failed to extract target memberships")
        return 1


if __name__ == '__main__':
    sys.exit(main())
