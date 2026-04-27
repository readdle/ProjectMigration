#!/usr/bin/env python3
"""
Validate target memberships after migration.

Compares expected memberships from extraction JSON with
actual memberships in the modified project file.

Author: Deszip
Usage:
  python validate_memberships.py <json_path> <project_path>
"""

import json
import os
import re
import sys


def parse_synced_group(content, group_name):
    """Find the PBXFileSystemSynchronizedRootGroup entry
    and return (group_uuid, exception_uuids)."""
    section_match = re.search(
        r'/\* Begin PBXFileSystemSynchronizedRootGroup'
        r' section \*/\n(.*?)\n'
        r'/\* End PBXFileSystemSynchronizedRootGroup'
        r' section \*/',
        content, re.DOTALL,
    )
    if not section_match:
        return None, []

    section = section_match.group(1)
    pattern = (
        rf'([A-F0-9]{{24}}) /\* '
        rf'{re.escape(group_name)} \*/ = \{{'
        rf'(.*?)\}};'
    )
    match = re.search(pattern, section, re.DOTALL)
    if not match:
        return None, []

    group_uuid = match.group(1)
    body = match.group(2)

    exc_uuids = re.findall(
        r'([A-F0-9]{24}) /\* '
        r'PBXFileSystemSynchronizedBuildFileExceptionSet',
        body,
    )
    return group_uuid, exc_uuids


def parse_exception_sets(content, filter_uuids=None):
    """Parse exception sets.

    Args:
        content: project file content
        filter_uuids: if given, only parse exception sets
            whose UUID is in this collection. This prevents
            picking up exception sets from other groups.

    Returns dict: target_uuid -> set of excluded paths.
    """
    section_match = re.search(
        r'/\* Begin PBXFileSystemSynchronized'
        r'BuildFileExceptionSet section \*/\n'
        r'(.*?)\n'
        r'/\* End PBXFileSystemSynchronized'
        r'BuildFileExceptionSet section \*/',
        content, re.DOTALL,
    )
    if not section_match:
        return {}

    section = section_match.group(1)
    result = {}

    pattern = (
        r'([A-F0-9]{24}) /\*.*?\*/ = \{\n'
        r'(.*?)\n\t\t\};'
    )
    for m in re.finditer(pattern, section, re.DOTALL):
        exc_uuid = m.group(1)

        # Skip exception sets not belonging to this group
        if filter_uuids is not None:
            if exc_uuid not in filter_uuids:
                continue

        body = m.group(2)
        target_match = re.search(
            r'target = ([A-F0-9]{24}) /\* (.+?) \*/',
            body,
        )
        if not target_match:
            continue

        target_uuid = target_match.group(1)
        excluded = set()

        members_match = re.search(
            r'membershipExceptions = \((.*?)\);',
            body, re.DOTALL,
        )
        if members_match:
            paths = re.findall(
                r'"([^"]+)"', members_match.group(1),
            )
            excluded = set(paths)

        result[target_uuid] = excluded

    return result


def find_targets_with_group(content, group_uuid):
    """Find targets that have the synced group registered.
    Returns dict: target_name -> target_uuid."""
    nt_match = re.search(
        r'/\* Begin PBXNativeTarget section \*/\n'
        r'(.*?)\n'
        r'/\* End PBXNativeTarget section \*/',
        content, re.DOTALL,
    )
    if not nt_match:
        return {}

    section = nt_match.group(1)
    targets = {}

    t_pattern = (
        r'^\t\t([A-F0-9]{24}) /\* (.+?) \*/ = \{\n'
        r'(.*?)\n\t\t\};'
    )
    for m in re.finditer(
        t_pattern, section, re.DOTALL | re.MULTILINE,
    ):
        t_uuid = m.group(1)
        t_name = m.group(2)
        body = m.group(3)

        if group_uuid in body:
            fsg_match = re.search(
                r'fileSystemSynchronizedGroups = \('
                r'(.*?)\);',
                body, re.DOTALL,
            )
            if fsg_match and group_uuid in fsg_match.group(1):
                targets[t_name] = t_uuid

    return targets


OPAQUE_BUNDLE_EXTS = {
    '.xcassets', '.xcdatamodeld', '.xcmappingmodel',
    '.bundle', '.playground',
}


def is_opaque_bundle(name):
    """Check if a directory is an opaque Xcode bundle."""
    _, ext = os.path.splitext(name)
    return ext in OPAQUE_BUNDLE_EXTS


def walk_folder_files(folder_path, expected_files=None):
    """Walk folder and return relative file paths.

    Opaque bundles (.xcassets, .xcdatamodeld, etc.) are
    treated as single files — not recursed into.

    Directories that match an expected file path (folder
    references like Lottie animation dirs) are also
    treated as single files.
    """
    files = []
    if not os.path.isdir(folder_path):
        return files

    for dirpath, dirnames, filenames in os.walk(
        folder_path,
    ):
        # Remove opaque bundles from dirnames so
        # os.walk doesn't recurse into them; instead
        # treat them as files
        bundles = [
            d for d in dirnames if is_opaque_bundle(d)
        ]
        for b in bundles:
            dirnames.remove(b)
            rel = os.path.relpath(
                os.path.join(dirpath, b), folder_path,
            )
            files.append(rel)

        # Directories that are listed as expected files
        # are folder references — treat as single files
        if expected_files is not None:
            folder_refs = [
                d for d in dirnames
                if os.path.relpath(
                    os.path.join(dirpath, d),
                    folder_path,
                ) in expected_files
            ]
            for fr in folder_refs:
                dirnames.remove(fr)
                rel = os.path.relpath(
                    os.path.join(dirpath, fr),
                    folder_path,
                )
                files.append(rel)

        for fname in filenames:
            if fname == '.DS_Store':
                continue
            full = os.path.join(dirpath, fname)
            rel = os.path.relpath(full, folder_path)
            files.append(rel)

    return sorted(files)


def analyze_memberships(json_path, project_path):
    """Analyze target memberships after migration.

    Returns a dict with analysis results or None on error.
    """
    # Read extraction JSON
    try:
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception as e:
        print(f"Error reading JSON: {e}", file=sys.stderr)
        return None

    group_name = data.get('group_name', '')
    parent_path = data.get('parent_path', 'Classes')
    folder_path = os.path.join(parent_path, group_name)

    # Read project file
    try:
        with open(project_path, 'r', encoding='utf-8') as f:
            content = f.read()
    except Exception as e:
        print(f"Error reading project: {e}", file=sys.stderr)
        return None

    # Find synced group
    group_uuid, exc_uuids = parse_synced_group(
        content, group_name,
    )
    if not group_uuid:
        print(
            f"Error: Synced group '{group_name}' "
            f"not found in project",
            file=sys.stderr,
        )
        return None

    # Find targets that include this group
    registered_targets = find_targets_with_group(
        content, group_uuid,
    )

    # Parse only this group's exception sets
    exception_sets = parse_exception_sets(
        content, filter_uuids=set(exc_uuids),
    )

    # Build target exclusion map: target_name -> excluded
    target_exclusions = {}
    for t_name, t_uuid in registered_targets.items():
        target_exclusions[t_name] = (
            exception_sets.get(t_uuid, set())
        )

    # Build expected from JSON
    expected = {}
    for rel_path, file_data in data['files'].items():
        expected[rel_path] = set(file_data['targets'])

    # Walk disk files (pass expected keys so folder
    # references are treated as single files)
    disk_files = walk_folder_files(
        folder_path, expected_files=set(expected.keys()),
    )

    # Compute actual targets for each disk file
    mismatches = []
    extra_files = []
    ok_count = 0

    for rel_path in disk_files:
        actual = set()
        for t_name in registered_targets:
            excluded = target_exclusions.get(
                t_name, set(),
            )
            if rel_path not in excluded:
                actual.add(t_name)

        if rel_path in expected:
            exp = expected[rel_path]
            if actual != exp:
                mismatches.append((rel_path, exp, actual))
            else:
                ok_count += 1
        else:
            extra_files.append((rel_path, actual))

    # Check for JSON files not on disk
    disk_set = set(disk_files)
    missing_files = []
    for rel_path in expected:
        if rel_path not in disk_set:
            missing_files.append(rel_path)

    return {
        'data': data,
        'content': content,
        'group_name': group_name,
        'group_uuid': group_uuid,
        'exc_uuids': exc_uuids,
        'registered_targets': registered_targets,
        'target_exclusions': target_exclusions,
        'disk_files': disk_files,
        'expected': expected,
        'mismatches': mismatches,
        'extra_files': extra_files,
        'missing_files': missing_files,
        'ok_count': ok_count,
    }


def print_report(analysis):
    """Print validation report. Returns True if valid."""
    group_uuid = analysis['group_uuid']
    exc_uuids = analysis['exc_uuids']
    registered_targets = analysis['registered_targets']
    disk_files = analysis['disk_files']
    expected = analysis['expected']
    mismatches = analysis['mismatches']
    extra_files = analysis['extra_files']
    missing_files = analysis['missing_files']
    ok_count = analysis['ok_count']

    print(f"Synced group: {group_uuid}")
    print(f"Exception sets: {len(exc_uuids)}")
    print(
        f"Registered targets: "
        f"{sorted(registered_targets.keys())}"
    )
    print(f"Files on disk: {len(disk_files)}")
    print(f"Files in JSON: {len(expected)}")
    print()

    print(f"Results:")
    print(f"  Matching: {ok_count}")
    print(f"  Mismatches: {len(mismatches)}")
    print(f"  Extra on disk: {len(extra_files)}")
    print(f"  Missing from disk: {len(missing_files)}")
    print()

    def log_err(msg):
        print(msg)
        print(msg, file=sys.stderr)

    if mismatches:
        log_err(
            f"MISMATCHES ({len(mismatches)} files "
            f"have wrong targets):"
        )
        for path, exp, actual in mismatches:
            added = actual - exp
            removed = exp - actual
            log_err(f"  {path}:")
            log_err(
                f"    expected: {sorted(exp)}"
            )
            log_err(
                f"    actual:   {sorted(actual)}"
            )
            if added:
                log_err(
                    f"    + wrongly added to: "
                    f"{sorted(added)}"
                )
            if removed:
                log_err(
                    f"    - missing from: "
                    f"{sorted(removed)}"
                )
        print()

    if extra_files:
        log_err(
            f"EXTRA FILES ({len(extra_files)} on disk "
            f"but not in extraction JSON):"
        )
        for path, actual in extra_files:
            log_err(
                f"  {path}: "
                f"targets={sorted(actual)}"
            )
        print()

    if missing_files:
        log_err(
            f"MISSING FILES ({len(missing_files)} "
            f"in JSON but not on disk):"
        )
        for path in missing_files:
            log_err(f"  {path}")
        print()

    success = (
        len(mismatches) == 0
        and len(extra_files) == 0
        and len(missing_files) == 0
    )

    if success:
        print("All memberships match")
    else:
        total = (
            len(mismatches)
            + len(extra_files)
            + len(missing_files)
        )
        log_err(
            f"Validation failed: {total} issue(s) — "
            f"{len(mismatches)} mismatches, "
            f"{len(extra_files)} extra, "
            f"{len(missing_files)} missing"
        )

    return success


def fix_memberships(analysis, project_path):
    """Fix exception sets to match expected memberships.

    Rewrites membershipExceptions for each target so that
    disk files get exactly the targets specified in JSON.
    Extra files (not in JSON) are excluded from all targets.
    Only modifies exception sets belonging to this group.
    """
    registered_targets = analysis['registered_targets']
    expected = analysis['expected']
    disk_files = analysis['disk_files']
    extra_files = analysis['extra_files']
    content = analysis['content']
    exc_uuids = set(analysis['exc_uuids'])

    # Compute correct exclusion set for each target
    correct_exclusions = {}
    for t_name, t_uuid in registered_targets.items():
        excluded = set()
        for rel_path in disk_files:
            if rel_path in expected:
                if t_name not in expected[rel_path]:
                    excluded.add(rel_path)
            else:
                # Extra file — exclude from all targets
                excluded.add(rel_path)
        correct_exclusions[t_uuid] = excluded

    # Find exception set section
    section_match = re.search(
        r'(/\* Begin PBXFileSystemSynchronized'
        r'BuildFileExceptionSet section \*/\n)'
        r'(.*?)\n'
        r'(/\* End PBXFileSystemSynchronized'
        r'BuildFileExceptionSet section \*/)',
        content, re.DOTALL,
    )
    if not section_match:
        print(
            "Error: Exception set section not found",
            file=sys.stderr,
        )
        return False

    section = section_match.group(2)

    # Replace membershipExceptions in each exception set
    # ONLY for sets belonging to this group (by UUID)
    exc_pattern = (
        r'(\t\t([A-F0-9]{24})) '
        r'(/\*.*?\*/ = \{\n'
        r'\t\t\tisa = PBXFileSystemSynchronized'
        r'BuildFileExceptionSet;\n'
        r'\t\t\tmembershipExceptions = \()'
        r'(.*?)'
        r'(\n\t\t\t\);\n'
        r'\t\t\ttarget = )([A-F0-9]{24})'
        r'( /\*.*?\*/;\n\t\t\};)'
    )

    fixed_targets = []

    def replace_exc(m):
        exc_prefix = m.group(1)
        exc_uuid = m.group(2)
        header = m.group(3)
        target_uuid = m.group(6)
        trailer_pre = m.group(5)
        trailer_post = m.group(7)

        # Only modify exception sets belonging to
        # this group — leave other groups' sets alone
        if exc_uuid not in exc_uuids:
            return m.group(0)

        if target_uuid not in correct_exclusions:
            return m.group(0)

        excl = correct_exclusions[target_uuid]
        if not excl:
            files_text = ''
        else:
            lines = []
            for path in sorted(excl):
                lines.append(f'\n\t\t\t\t"{path}",')
            files_text = ''.join(lines)

        # Find target name for logging
        t_name = target_uuid
        for name, uuid in registered_targets.items():
            if uuid == target_uuid:
                t_name = name
                break
        fixed_targets.append(t_name)

        return (
            exc_prefix + ' ' + header
            + files_text
            + trailer_pre + target_uuid
            + trailer_post
        )

    new_section = re.sub(
        exc_pattern, replace_exc, section, flags=re.DOTALL,
    )

    new_content = (
        content[:section_match.start(2)]
        + new_section
        + content[section_match.end(2):]
    )

    # Create missing exception sets for targets that
    # need exclusions but have no exception set
    group_name = analysis['group_name']
    group_uuid = analysis['group_uuid']
    fixed_uuids = set()
    for m in re.finditer(exc_pattern, new_section, re.DOTALL):
        if m.group(2) in exc_uuids:
            fixed_uuids.add(m.group(6))  # target UUID

    new_exc_entries = []
    new_exc_uuids = []
    for t_name, t_uuid in registered_targets.items():
        if t_uuid in fixed_uuids:
            continue
        excl = correct_exclusions.get(t_uuid, set())
        if not excl:
            continue
        # Generate a new UUID (24 hex chars)
        import hashlib
        seed = f"{group_uuid}{t_uuid}{t_name}"
        new_uuid = hashlib.md5(
            seed.encode()
        ).hexdigest()[:24].upper()
        files_text = ''.join(
            f'\n\t\t\t\t"{p}",'
            for p in sorted(excl)
        )
        entry = (
            f'\t\t{new_uuid} '
            f'/* PBXFileSystemSynchronized'
            f'BuildFileExceptionSet */ = {{\n'
            f'\t\t\tisa = PBXFileSystemSynchronized'
            f'BuildFileExceptionSet;\n'
            f'\t\t\tmembershipExceptions = ('
            f'{files_text}\n'
            f'\t\t\t);\n'
            f'\t\t\ttarget = {t_uuid} '
            f'/* {t_name} */;\n'
            f'\t\t}};'
        )
        new_exc_entries.append(entry)
        new_exc_uuids.append((new_uuid, t_name))
        fixed_targets.append(f"{t_name} (created)")

    if new_exc_entries:
        # Insert new entries before the End marker
        end_marker = (
            '/* End PBXFileSystemSynchronized'
            'BuildFileExceptionSet section */'
        )
        insert_text = '\n'.join(new_exc_entries) + '\n'
        new_content = new_content.replace(
            end_marker,
            insert_text + end_marker,
        )
        # Add new exception UUIDs to the synced group
        for new_uuid, t_name in new_exc_uuids:
            exc_ref = (
                f'{new_uuid} '
                f'/* PBXFileSystemSynchronized'
                f'BuildFileExceptionSet */'
            )
            # Find the group's exceptions list and append
            old_exc_end = re.search(
                rf'({re.escape(group_uuid)}'
                rf' /\* {re.escape(group_name)} \*/'
                rf' = \{{isa = PBXFileSystemSynchronized'
                rf'RootGroup; exceptions = \()'
                rf'(.*?)'
                rf'(\); )',
                new_content,
            )
            if old_exc_end:
                existing = old_exc_end.group(2)
                new_ref = (
                    f', {exc_ref}'
                    if existing.strip()
                    else exc_ref
                )
                new_content = (
                    new_content[:old_exc_end.end(2)]
                    + new_ref
                    + new_content[old_exc_end.end(2):]
                )

    # Write
    try:
        with open(project_path, 'w', encoding='utf-8') as f:
            f.write(new_content)
    except Exception as e:
        print(
            f"Error writing project: {e}",
            file=sys.stderr,
        )
        return False

    print(f"Fixed exception sets for: {sorted(fixed_targets)}")

    if extra_files:
        print(
            f"Excluded {len(extra_files)} extra "
            f"file(s) from all targets"
        )

    return True


def validate_memberships(json_path, project_path):
    """Validate target memberships after migration.

    Returns True if all memberships match, False otherwise.
    """
    print(f"\n=== Validating Target Memberships ===")
    print(f"JSON: {json_path}")
    print(f"Project: {project_path}")
    print()

    analysis = analyze_memberships(json_path, project_path)
    if analysis is None:
        return False

    return print_report(analysis)


def fix_and_validate(json_path, project_path):
    """Validate and fix memberships if needed.

    Returns True if valid (before or after fix).
    """
    print(f"\n=== Validating Target Memberships ===")
    print(f"JSON: {json_path}")
    print(f"Project: {project_path}")
    print()

    analysis = analyze_memberships(json_path, project_path)
    if analysis is None:
        return False

    mismatches = analysis['mismatches']
    extra_files = analysis['extra_files']

    fixable = len(mismatches) + len(extra_files)

    if fixable == 0:
        return print_report(analysis)

    # Print report first
    print_report(analysis)

    print("Fixing membership mismatches...")
    if not fix_memberships(analysis, project_path):
        return False

    # Re-validate
    print()
    print("Re-validating after fix...")
    analysis2 = analyze_memberships(json_path, project_path)
    if analysis2 is None:
        return False

    return print_report(analysis2)


def main():
    args = sys.argv[1:]
    fix_mode = False

    if '--fix' in args:
        fix_mode = True
        args.remove('--fix')

    if len(args) != 2:
        print(
            "Usage: python validate_memberships.py "
            "[--fix] <json_path> <project_path>"
        )
        print()
        print("Options:")
        print(
            "  --fix  Fix mismatches by rewriting "
            "exception sets"
        )
        sys.exit(1)

    json_path = args[0]
    project_path = args[1]

    if not os.path.exists(json_path):
        print(f"Error: {json_path} not found")
        sys.exit(1)

    if not os.path.exists(project_path):
        print(f"Error: {project_path} not found")
        sys.exit(1)

    if fix_mode:
        success = fix_and_validate(json_path, project_path)
    else:
        success = validate_memberships(json_path, project_path)

    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()
