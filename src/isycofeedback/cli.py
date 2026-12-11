"""Command-line entry point for ISyCoFeedback."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from isycofeedback.diagnostics import diagnose
from isycofeedback.collaboration.github import build_issue_payload, build_pr_payload
from isycofeedback.manifest import MANIFEST_NAME, ManifestError, load_manifest
from isycofeedback.workflow import Workflow


CAPABILITY_ORDER = (
    ("run", "RUN"),
    ("test", "TEST"),
    ("verify", "VERIFY"),
    ("reproduce", "REPRODUCE"),
    ("retry", "RETRY"),
    ("repair", "REPAIR"),
    ("issue", "ISSUE"),
    ("pr", "PR"),
)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:
        _print_menu()
        return 0
    if args.command == "init":
        return _init(args.path, args.name)
    if args.command == "doctor":
        return _doctor(args.path, args.manifest)
    if args.command == "capabilities":
        return _capabilities(args.path, args.manifest)
    if args.command in {"run", "test", "verify", "reproduce"}:
        return _execute(args.command, args.path, args.manifest, args.evidence_path, args.run_id)
    if args.command == "retry":
        return _retry(args.path, args.manifest, args.evidence_path, args.run_id)
    if args.command == 'repair':
        return _repair(args)
    if args.command in {'history', 'recover'}:
        workflow = Workflow(args.path, args.evidence_path)
        print(json.dumps(workflow.history() if args.command == 'history' else workflow.recover(), indent=2))
        return 0
    if args.command == 'audit':
        from .audit import audit_evidence
        valid, errors, head = audit_evidence(args.evidence_path or args.path, args.expected_head)
        print('VALID' if valid else 'INVALID')
        for error in errors:
            print(error)
        if head:
            print(f'HEAD {head}')
        return 0 if valid else 1
    if args.command == 'demo':
        from .demo import run_demo
        return run_demo(args.output)
    if args.command == 'document-demo':
        from .documents.cli import demo
        return demo()
    if args.command in {"issue", "pr"}:
        return _collaboration(args.command, args.path, args.dry_run, args.manifest, args.evidence_path)
    parser.error(f"unsupported command: {args.command}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="isycofeedback")
    subparsers = parser.add_subparsers(dest="command")
    for name in ("doctor", "capabilities", "run", "test", "verify", "retry", "reproduce"):
        command = subparsers.add_parser(name)
        command.add_argument("--path", type=Path, default=Path.cwd())
        command.add_argument("--manifest", type=Path)
        if name in {"run", "test", "verify", "retry", "reproduce"}:
            command.add_argument("--evidence-path", type=Path)
            command.add_argument('--run-id')
    repair = subparsers.add_parser('repair', help='verify and apply an explicitly supplied bounded patch proposal')
    repair.add_argument('--path', type=Path, default=Path.cwd())
    repair.add_argument('--manifest', type=Path)
    repair.add_argument('--evidence-path', type=Path)
    repair.add_argument('--run-id')
    repair.add_argument('--patch-file', type=Path, required=True)
    repair.add_argument('--allow', action='append', default=[])
    for name in ('history', 'recover', 'audit'):
        command = subparsers.add_parser(name)
        command.add_argument('--path', type=Path, default=Path.cwd())
        command.add_argument('--evidence-path', type=Path)
        if name == 'audit':
            command.add_argument('--expected-head')
    demo = subparsers.add_parser('demo')
    demo.add_argument('--output', type=Path)
    subparsers.add_parser('document-demo')
    for name in ("issue", "pr"):
        command = subparsers.add_parser(name)
        command.add_argument("--path", type=Path, default=Path.cwd())
        command.add_argument("--manifest", type=Path)
        command.add_argument("--dry-run", action="store_true")
        command.add_argument("--evidence-path", type=Path)
    init = subparsers.add_parser("init")
    init.add_argument("--path", type=Path, default=Path.cwd())
    init.add_argument("--name")
    return parser


def _init(repository: Path, name: str | None) -> int:
    path = repository / MANIFEST_NAME
    if path.exists():
        print(f"Exists: {path}")
        return 0
    project_name = name or repository.name
    path.write_text(
        f"version: 1\nproject:\n  name: {project_name}\ncommands: {{}}\nretry:\n  max_attempts: 3\n",
        encoding="utf-8",
    )
    print(f"Created: {path}")
    return 0


def _doctor(repository: Path, manifest_path: Path | None = None) -> int:
    for key, value in diagnose(repository, manifest_path).items():
        if key == "manifest_error":
            print(f"MANIFEST_ERROR  {value}")
        elif isinstance(value, list):
            print(f"{key.upper()}  {', '.join(value) or 'NONE'}")
        else:
            print(f"{key.upper()}  {value}")
    return 0


def _capabilities(repository: Path, manifest_path: Path | None = None) -> int:
    try:
        manifest = load_manifest(repository, manifest_path)
    except ManifestError as error:
        print(f"CONFIGURATION_FAILURE  {error}")
        return 1
    github = manifest.github or {}
    for key, label in CAPABILITY_ORDER:
        if key == "retry":
            print(f"{label:<12} YES ({manifest.max_attempts})")
            continue
        if key == 'repair':
            print(f"{label:<12} {'YES (proposal + allowlist)' if 'test' in manifest.commands else 'NO'}")
            continue
        enabled = key in manifest.commands or github.get({"issue": "issues", "pr": "pull_requests"}.get(key, key), False)
        print(f"{label:<12} {'YES' if enabled else 'NO'}")
    return 0


def _execute(action: str, repository: Path, manifest_path: Path | None = None, evidence_path: Path | None = None, run_id: str | None = None) -> int:
    try:
        manifest = load_manifest(repository, manifest_path)
    except ManifestError as error:
        print(f"CONFIGURATION_FAILURE  {error}")
        return 1
    command = manifest.commands.get(action)
    if command is None:
        print(f"UNSUPPORTED_CAPABILITY  {action}")
        return 1
    secrets = _secret_values(manifest)
    workflow = Workflow(repository, evidence_path)
    result = workflow.run(command, run_id=run_id, max_attempts=1, secrets=secrets, action=action)
    print(f"{action.upper()}  {'FAIL' if result.verdict == 'REPAIR_EXHAUSTED' else result.verdict}")
    print(f"Run: {result.run_id}\nReceipt: {result.receipt_path}")
    attempts = workflow.attempts(result.run_id)
    if attempts and attempts[-1]['result'] and attempts[-1]['result']['stderr']:
        print(attempts[-1]['result']['stderr'], file=sys.stderr, end='')
    return 0 if result.verdict == 'PASS' else 1


def _secret_values(manifest) -> list[str]:
    """Current values of the environment variables the manifest names as secrets."""
    return [os.environ[name] for name in manifest.secret_env if os.environ.get(name)]


def _retry(repository: Path, manifest_path: Path | None = None, evidence_path: Path | None = None, run_id: str | None = None) -> int:
    try:
        manifest = load_manifest(repository, manifest_path)
    except ManifestError as error:
        print(f"CONFIGURATION_FAILURE  {error}")
        return 1
    command = manifest.commands.get("test")
    if command is None:
        print("UNSUPPORTED_CAPABILITY  test")
        return 1
    secrets = _secret_values(manifest)
    workflow = Workflow(repository, evidence_path)
    result = workflow.run(command, run_id=run_id, max_attempts=manifest.max_attempts, secrets=secrets, action='retry')
    for attempt in workflow.attempts(result.run_id):
        verdict = attempt['result']['verdict'] if attempt['result'] else 'UNKNOWN'
        print(f"ATTEMPT {attempt['number']}/{manifest.max_attempts}  {verdict}")
    print(f'{result.verdict}\nRun: {result.run_id}')
    return 0 if result.verdict == 'PASS' else 1


def _repair(args) -> int:
    try:
        manifest = load_manifest(args.path, args.manifest)
        if 'test' not in manifest.commands:
            print('UNSUPPORTED_CAPABILITY  test')
            return 1
        patches = json.loads(args.patch_file.read_text(encoding='utf-8'))
        result = Workflow(args.path, args.evidence_path).run(
            manifest.commands['test'], run_id=args.run_id, max_attempts=manifest.max_attempts,
            allowed_paths=tuple(args.allow), provider=lambda attempt, failure: patches,
            secrets=_secret_values(manifest), action='repair')
    except (ManifestError, ValueError, OSError) as error:
        print(f'REPAIR_ERROR  {error}')
        return 1
    print(f'REPAIR {result.verdict}\nRun: {result.run_id}\nAttempts: {result.attempts}\nReceipt: {result.receipt_path}')
    return 0 if result.verdict == 'PASS' else 1


def _collaboration(
    action: str,
    repository: Path,
    dry_run: bool,
    manifest_path: Path | None = None,
    evidence_path: Path | None = None,
) -> int:
    if not dry_run:
        print("REMOTE_MUTATION_REQUIRES_DRY_RUN")
        return 1
    receipts = list(((evidence_path or repository) / ".isycofeedback" / "receipts").glob("*.json"))
    if not receipts:
        print("NO_EVIDENCE")
        return 1
    receipt_path = max(
        receipts,
        key=lambda path: json.loads(path.read_text(encoding="utf-8")).get("created_at", ""),
    )
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    project = load_manifest(repository, manifest_path).project_name
    head_result = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    git_head = head_result.stdout.strip() if head_result.returncode == 0 else "unknown"
    payload = build_issue_payload(project, git_head, receipt) if action == "issue" else build_pr_payload(project, git_head, receipt, verified=False)
    print("DRY-RUN")
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _print_menu() -> None:
    print("ISyCoFeedback")
    print("─────────────────────────")
    print('run · test · verify · retry · reproduce · repair\nhistory · recover · audit · demo · document-demo\nissue --dry-run · pr --dry-run\nUse --help for arguments.')


if __name__ == "__main__":
    sys.exit(main())
