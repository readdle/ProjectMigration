#!/usr/bin/env python3
"""
Batch migration of Xcode PBXGroups to synced folders.

Author: Deszip
Usage:
  python migrate_all.py <groups_file>
  python migrate_all.py --verbose <groups_file>

Input file format (one group per line):
  UUID  GroupName

Lines starting with # are ignored. Empty lines are skipped.
Generate input with: python list_groups.py | grep -A999 'Groups ('

Output: writes <groups_file>.result.txt with migration status.
"""

import os
import re
import subprocess
import sys
import time

PBXPROJ_PATH = "ReaddleDocs2.xcodeproj/project.pbxproj"
WORKSPACE_PATH = "ReaddleDocs2.xcworkspace"
COMMIT_PREFIX = "[DOC-15385] - "
PARENT_PATH = "Classes"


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
            else:
                print(
                    f"Warning: skipping unrecognized "
                    f"line: {line}"
                )
    return groups


def run_step(description, cmd, verbose=False):
    """Run a subprocess step. Returns (success, result).

    Quiet mode: prints one compact line per step.
    Verbose mode: prints command and full output.
    """
    if verbose:
        print(f"  Running: {' '.join(cmd)}")
    else:
        sys.stdout.write(f"  {description}...")
        sys.stdout.flush()

    start = time.time()
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=300,
    )
    elapsed = time.time() - start

    if verbose:
        if result.stdout:
            for line in result.stdout.strip().split('\n'):
                print(f"    {line}")
        if result.returncode != 0 and result.stderr:
            for line in result.stderr.strip().split('\n'):
                print(f"    [err] {line}")
    else:
        if result.returncode == 0:
            print(f" OK ({elapsed:.1f}s)")
        else:
            print(f" FAILED ({elapsed:.1f}s)")
            err = result.stderr or result.stdout or ''
            for line in err.strip().split('\n')[:3]:
                if line.strip():
                    print(f"    {line.strip()}")

    return result.returncode == 0


def run_migration_verbose(name, uuid, script_dir):
    """Run migrate_group.py as single subprocess (verbose)."""
    cmd = [
        sys.executable,
        os.path.join(script_dir, "migrate_group.py"),
        "--verbose",
        "--group-id", uuid,
        f"{PARENT_PATH}/{name}",
    ]
    return run_step(f"Migrate {name}", cmd, verbose=True)


def run_migration_quiet(name, uuid, script_dir):
    """Run migration steps individually with compact output."""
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
        ("Remove group from project", [
            sys.executable,
            os.path.join(
                script_dir, "remove_old_group.py",
            ),
            json_path, PBXPROJ_PATH,
        ]),
        ("Add folder to project", [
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
        if not run_step(desc, cmd):
            return False
    return True


def validate_project(script_dir, verbose=False):
    """Run validate_project.py to check project integrity."""
    cmd = [
        sys.executable,
        os.path.join(script_dir, "validate_project.py"),
        WORKSPACE_PATH,
    ]
    return run_step("Validate project", cmd, verbose)


def commit_changes(group_name, verbose=False):
    """Stage project file + Classes/ and commit."""
    subprocess.run(
        [
            "git", "add",
            PBXPROJ_PATH,
            f"{PARENT_PATH}/",
        ],
        capture_output=True,
    )
    msg = f"{COMMIT_PREFIX}{group_name}"
    result = subprocess.run(
        ["git", "commit", "-m", msg],
        capture_output=True, text=True,
    )
    if result.returncode == 0:
        if verbose:
            print(f"  Committed: {msg}")
        else:
            print(f"  Commit... OK")
        return True
    else:
        if verbose:
            print(f"  Commit failed:")
            if result.stderr:
                print(f"    {result.stderr.strip()}")
            if result.stdout:
                print(f"    {result.stdout.strip()}")
        else:
            print(f"  Commit... FAILED")
        return False


def discard_changes(verbose=False):
    """Discard all changes to project file and Classes/."""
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
    if verbose:
        print(f"  Changes discarded")
    else:
        print(f"  Rollback... OK")


def write_results(result_path, results, total):
    """Rewrite the results file with current progress."""
    migrated = sum(1 for r in results if r[2] == "migrated")
    failed = sum(1 for r in results if r[2] == "failed")
    pending = total - len(results)
    with open(result_path, 'w', encoding='utf-8') as f:
        f.write(
            f"# Migration: {migrated} migrated, "
            f"{failed} failed, {pending} pending\n"
        )
        f.write(f"#\n")
        for name, uuid, status, detail in results:
            f.write(
                f"{status}\t{uuid}\t{name}\t{detail}\n"
            )


def print_status(results, total):
    """Print a one-line progress summary."""
    migrated = sum(1 for r in results if r[2] == "migrated")
    failed = sum(1 for r in results if r[2] == "failed")
    pending = total - len(results)
    print(
        f"  Status: {migrated} migrated, "
        f"{failed} failed, {pending} pending"
    )


def main():
    args = sys.argv[1:]
    verbose = '--verbose' in args
    if verbose:
        args.remove('--verbose')

    if len(args) != 1:
        print(
            "Usage: python migrate_all.py "
            "[--verbose] <groups_file>"
        )
        print()
        print("Input file format (one per line):")
        print("  UUID  GroupName")
        print()
        print("Options:")
        print(
            "  --verbose  Show full output from each step"
        )
        print()
        print("Generate with:")
        print(
            "  python list_groups.py | "
            "grep -E '^  [A-F0-9]' > groups.txt"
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
    result_path = f"{groups_file}.result.txt"
    results = []

    print(f"\nBatch Migration: {len(groups)} groups\n")

    for i, (uuid, name) in enumerate(groups, 1):
        if verbose:
            print("-" * 60)
            print(f"[{i}/{len(groups)}] {name} ({uuid})")
            print("-" * 60)
        else:
            print(f"[{i}/{len(groups)}] {name}")

        start = time.time()

        if verbose:
            ok = run_migration_verbose(name, uuid, script_dir)
        else:
            ok = run_migration_quiet(name, uuid, script_dir)

        if not ok:
            if verbose:
                elapsed = time.time() - start
                print(
                    f"  Migration failed ({elapsed:.1f}s)"
                )
            discard_changes(verbose)
            results.append(
                (name, uuid, "failed", "migration error")
            )
            write_results(result_path, results, len(groups))
            if not verbose:
                print_status(results, len(groups))
            print()
            continue

        valid = validate_project(script_dir, verbose)
        elapsed = time.time() - start

        if valid:
            commit_changes(name, verbose)
            results.append(
                (name, uuid, "migrated", f"{elapsed:.1f}s")
            )
        else:
            if verbose:
                print(
                    f"  Project corrupted, rolling back..."
                )
            discard_changes(verbose)
            results.append(
                (name, uuid, "failed", "project corrupted")
            )

        write_results(result_path, results, len(groups))
        if not verbose:
            print_status(results, len(groups))
        print()

    # Summary
    migrated = sum(1 for r in results if r[2] == "migrated")
    failed = sum(1 for r in results if r[2] == "failed")
    print("=" * 60)
    print(
        f"  Done: {migrated} migrated, {failed} failed"
    )
    print(f"  Results: {result_path}")
    print("=" * 60)
    print()

    if verbose:
        for name, uuid, status, detail in results:
            marker = (
                "OK" if status == "migrated" else "FAIL"
            )
            print(f"  [{marker}] {name} ({detail})")
        print()


if __name__ == '__main__':
    main()
