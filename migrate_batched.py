#!/usr/bin/env python3
"""
Batched migration with build verification and bisection.

Author: Deszip
Usage:
  python migrate_batched.py groups_list.txt
  python migrate_batched.py --batch-size 5 groups_list.txt

Migrates groups in batches of N (default 10). After each
batch, runs xcodebuild to verify the build. If the build
fails, uses binary search to find the group that breaks it,
skips that group, and continues with the rest.

Output: writes <groups_file>.batch_result.txt with status.
"""

import os
import re
import subprocess
import sys
import time

PBXPROJ_PATH = "ReaddleDocs2.xcodeproj/project.pbxproj"
WORKSPACE_PATH = "ReaddleDocs2.xcworkspace"
PARENT_PATH = "Classes"
COMMIT_PREFIX = "[DOC-15385] - "
DEFAULT_BATCH_SIZE = 10
BUILD_TIMEOUT = 900  # 15 minutes

BUILD_CMD = [
    "xcodebuild",
    "-workspace", "ReaddleDocs2.xcworkspace",
    "-scheme", "Documents",
    "-destination",
    "platform=iOS Simulator,name=iPhone 17 Pro Max"
    ",OS=26.2",
    "-configuration", "Debug",
]


def parse_groups_file(path):
    """Parse input file into list of (uuid, name) tuples.

    Supports two formats:
    - plain lines: ``UUID  GroupName``
    - ``list_groups.py`` output, where only entries inside the
      ``Groups (...)`` section are accepted
    """
    groups = []
    in_groups_section = False
    saw_sections = False
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            if line.startswith('Classes group:'):
                continue
            if re.match(r'Groups \(\d+\):', line):
                in_groups_section = True
                saw_sections = True
                continue
            if re.match(r'(Synced folders|Files) \(\d+\):', line):
                in_groups_section = False
                saw_sections = True
                continue
            if saw_sections and not in_groups_section:
                continue
            match = re.match(
                r'([A-F0-9]{24})\s+(.+)', line,
            )
            if match:
                groups.append(
                    (match.group(1), match.group(2).strip())
                )
    return groups


def get_head():
    """Get current git HEAD commit hash."""
    r = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True, text=True,
    )
    return r.stdout.strip()


def reset_hard(commit):
    """Reset working tree to a specific commit."""
    subprocess.run(
        ["git", "reset", "--hard", commit],
        capture_output=True,
    )
    subprocess.run(
        ["git", "clean", "-fd", f"{PARENT_PATH}/"],
        capture_output=True,
    )


def run_migration(name, uuid, script_dir):
    """Run migration for a single group.

    Returns True if migration + validation succeeded.
    """
    safe = name.replace('/', '_').replace(' ', '_')
    json_path = (
        f"/tmp/xcode_target_memberships_{safe}.json"
    )

    steps = [
        ("Extract memberships", [
            sys.executable,
            os.path.join(
                script_dir,
                "extract_target_memberships.py",
            ),
            name, PBXPROJ_PATH,
            "--parent-path", PARENT_PATH,
            "--group-id", uuid,
        ]),
        ("Move files", [
            sys.executable,
            os.path.join(
                script_dir,
                "move_files_to_group_structure.py",
            ),
            json_path,
        ]),
        ("Remove group", [
            sys.executable,
            os.path.join(
                script_dir, "remove_old_group.py",
            ),
            json_path, PBXPROJ_PATH,
        ]),
        ("Add folder", [
            sys.executable,
            os.path.join(
                script_dir,
                "restore_target_memberships.py",
            ),
            json_path, PBXPROJ_PATH, name,
        ]),
        ("Validate memberships", [
            sys.executable,
            os.path.join(
                script_dir,
                "validate_memberships.py",
            ),
            "--fix", json_path, PBXPROJ_PATH,
        ]),
    ]

    for desc, cmd in steps:
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=300,
        )
        if result.returncode != 0:
            print(f"      {desc}... FAILED")
            err = result.stderr or result.stdout or ''
            for line in err.strip().split('\n')[:3]:
                if line.strip():
                    print(f"        {line.strip()}")
            return False

    return True


def validate_project(script_dir):
    """Run validate_project.py."""
    result = subprocess.run(
        [
            sys.executable,
            os.path.join(
                script_dir, "validate_project.py",
            ),
            WORKSPACE_PATH,
        ],
        capture_output=True, text=True, timeout=120,
    )
    return result.returncode == 0


def commit_group(name):
    """Stage and commit migration of a group."""
    subprocess.run(
        [
            "git", "add",
            PBXPROJ_PATH,
            f"{PARENT_PATH}/",
        ],
        capture_output=True,
    )
    msg = f"{COMMIT_PREFIX}{name}"
    result = subprocess.run(
        ["git", "commit", "-m", msg],
        capture_output=True, text=True,
    )
    return result.returncode == 0


def discard_changes():
    """Discard all uncommitted changes."""
    subprocess.run(
        [
            "git", "reset", "HEAD", "--",
            PBXPROJ_PATH, f"{PARENT_PATH}/",
        ],
        capture_output=True,
    )
    subprocess.run(
        [
            "git", "checkout", "HEAD", "--",
            PBXPROJ_PATH, f"{PARENT_PATH}/",
        ],
        capture_output=True,
    )
    subprocess.run(
        ["git", "clean", "-fd", f"{PARENT_PATH}/"],
        capture_output=True,
    )


def build_project():
    """Run xcodebuild. Returns True if build succeeds."""
    print("\n    Building project...", flush=True)
    start = time.time()
    try:
        result = subprocess.run(
            BUILD_CMD,
            capture_output=True, text=True,
            timeout=BUILD_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        elapsed = time.time() - start
        print(
            f"    Build TIMEOUT ({elapsed:.0f}s)",
            flush=True,
        )
        return False

    elapsed = time.time() - start
    if result.returncode == 0:
        print(
            f"    Build PASSED ({elapsed:.0f}s)",
            flush=True,
        )
        return True
    else:
        print(
            f"    Build FAILED ({elapsed:.0f}s)",
            flush=True,
        )
        lines = (
            result.stderr or result.stdout or ''
        ).strip().split('\n')
        # Show error lines
        error_lines = [
            l for l in lines
            if 'error:' in l.lower()
        ]
        for line in (error_lines or lines)[-10:]:
            if line.strip():
                print(f"      {line.strip()}")
        return False


def migrate_single(uuid, name, idx_label, script_dir):
    """Migrate a single group: run scripts, validate,
    commit.

    Returns (name, uuid, success, detail).
    """
    print(f"    {idx_label} Migrating {name}...", flush=True)
    start = time.time()

    ok = run_migration(name, uuid, script_dir)
    if not ok:
        elapsed = time.time() - start
        discard_changes()
        print(
            f"    {idx_label} {name}: MIGRATION FAILED"
            f" ({elapsed:.1f}s)",
        )
        return (name, uuid, False, "migration error")

    if not validate_project(script_dir):
        elapsed = time.time() - start
        discard_changes()
        print(
            f"    {idx_label} {name}: PROJECT INVALID"
            f" ({elapsed:.1f}s)",
        )
        return (name, uuid, False, "project invalid")

    commit_group(name)
    elapsed = time.time() - start
    print(
        f"    {idx_label} {name}: OK ({elapsed:.1f}s)",
    )
    return (name, uuid, True, "migrated")


def process_batch(groups, script_dir, global_offset,
                   depth=0):
    """Migrate a batch of groups with build verification
    and bisection on failure.

    Args:
        groups: list of (uuid, name) to migrate
        script_dir: path to migration scripts
        global_offset: offset for labeling
        depth: recursion depth for bisection

    Returns:
        list of (name, uuid, success, detail)
    """
    indent = "  " * depth
    checkpoint = get_head()

    # Migrate all groups in this batch
    results = []
    for i, (uuid, name) in enumerate(groups):
        label = f"[{global_offset + i + 1}]"
        r = migrate_single(
            uuid, name, label, script_dir,
        )
        results.append(r)

    migrated = [r for r in results if r[2]]
    if not migrated:
        # Nothing migrated, nothing to build-check
        return results

    # Build check
    print(
        f"\n  {indent}Build check after "
        f"{len(migrated)} migrations...",
        flush=True,
    )
    if build_project():
        print(
            f"  {indent}Batch passed build check.",
            flush=True,
        )
        return results

    # Build failed — bisect
    migrated_count = len(migrated)
    print(
        f"\n  {indent}BUILD FAILED with "
        f"{migrated_count} group(s). Bisecting...",
        flush=True,
    )
    reset_hard(checkpoint)

    if len(groups) == 1:
        name, uuid = groups[0][1], groups[0][0]
        print(
            f"  {indent}IDENTIFIED: '{name}' "
            f"breaks the build",
            flush=True,
        )
        return [(name, uuid, False, "breaks build")]

    mid = len(groups) // 2
    first_half = groups[:mid]
    second_half = groups[mid:]

    print(
        f"\n  {indent}Trying first half "
        f"({len(first_half)} groups)...",
        flush=True,
    )
    first_results = process_batch(
        first_half, script_dir,
        global_offset, depth + 1,
    )

    first_migrated = sum(1 for r in first_results if r[2])
    print(
        f"\n  {indent}Trying second half "
        f"({len(second_half)} groups)...",
        flush=True,
    )
    second_results = process_batch(
        second_half, script_dir,
        global_offset + mid, depth + 1,
    )

    return first_results + second_results


def write_results(path, results):
    """Write results file."""
    migrated = sum(1 for r in results if r[2])
    failed = sum(1 for r in results if not r[2])
    with open(path, 'w', encoding='utf-8') as f:
        f.write(
            f"# Batch migration: {migrated} migrated, "
            f"{failed} failed\n"
        )
        f.write("#\n")
        for name, uuid, ok, detail in results:
            status = "migrated" if ok else "failed"
            f.write(f"{status}\t{uuid}\t{name}\t{detail}\n")


def main():
    args = sys.argv[1:]
    batch_size = DEFAULT_BATCH_SIZE

    if '--batch-size' in args:
        idx = args.index('--batch-size')
        if idx + 1 >= len(args):
            print("Error: --batch-size requires a value")
            sys.exit(1)
        batch_size = int(args[idx + 1])
        args = args[:idx] + args[idx + 2:]

    if len(args) != 1:
        print(
            "Usage: python migrate_batched.py "
            "[--batch-size N] <groups_file>"
        )
        sys.exit(1)

    groups_file = args[0]
    if not os.path.exists(groups_file):
        print(f"Error: File not found: {groups_file}")
        sys.exit(1)

    groups = parse_groups_file(groups_file)
    if not groups:
        print("Error: No groups found in input file")
        sys.exit(1)

    script_dir = os.path.dirname(os.path.abspath(__file__))
    result_path = f"{groups_file}.batch_result.txt"

    # Split into batches
    batches = []
    for i in range(0, len(groups), batch_size):
        batches.append(groups[i:i + batch_size])

    total = len(groups)
    print(f"\nBatched Migration")
    print(f"  Groups: {total}")
    print(f"  Batch size: {batch_size}")
    print(f"  Batches: {len(batches)}")
    print(f"  Build cmd: {' '.join(BUILD_CMD[:6])}...")
    print(f"  Results: {result_path}")
    print()

    all_results = []
    overall_start = time.time()

    for batch_idx, batch in enumerate(batches):
        batch_start = time.time()
        names = [n for _, n in batch]
        offset = batch_idx * batch_size

        print("=" * 60)
        print(
            f"  BATCH {batch_idx + 1}/{len(batches)} "
            f"(groups {offset + 1}-"
            f"{offset + len(batch)}/{total})"
        )
        print(
            f"  Groups: {', '.join(names[:5])}"
            f"{'...' if len(names) > 5 else ''}"
        )
        print("=" * 60)
        print()

        batch_results = process_batch(
            batch, script_dir, offset,
        )
        all_results.extend(batch_results)

        batch_elapsed = time.time() - batch_start
        batch_ok = sum(1 for r in batch_results if r[2])
        batch_fail = sum(
            1 for r in batch_results if not r[2]
        )
        total_ok = sum(1 for r in all_results if r[2])
        total_fail = sum(
            1 for r in all_results if not r[2]
        )
        pending = total - len(all_results)

        print()
        print(f"  Batch {batch_idx + 1} done: "
              f"{batch_ok} OK, {batch_fail} failed "
              f"({batch_elapsed:.0f}s)")
        print(f"  Overall: {total_ok} migrated, "
              f"{total_fail} failed, {pending} pending")
        print()

        write_results(result_path, all_results)

    # Final summary
    overall_elapsed = time.time() - overall_start
    migrated = sum(1 for r in all_results if r[2])
    failed = sum(1 for r in all_results if not r[2])

    print()
    print("=" * 60)
    print("  MIGRATION COMPLETE")
    print("=" * 60)
    print(f"  Migrated: {migrated}")
    print(f"  Failed:   {failed}")
    print(f"  Time:     {overall_elapsed:.0f}s")
    print(f"  Results:  {result_path}")
    print()

    if failed:
        print("  Failed groups:")
        for name, uuid, ok, detail in all_results:
            if not ok:
                print(f"    - {name}: {detail}")
        print()

    write_results(result_path, all_results)


if __name__ == '__main__':
    main()
