"""Persist immutable, secret-redacted execution receipts."""

from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from isycofeedback.runner import CommandResult
from isycofeedback.operations.canonical import sha256
from isycofeedback.documents.ledger import Ledger, verify_ledger


def seal_receipt(receipt: dict[str, object]) -> dict[str, object]:
    body = dict(receipt)
    body.pop('receipt_sha256', None)
    body['schema'] = 'isycofeedback.receipt/2'
    return {**body, 'receipt_sha256': sha256(body)}


def verify_receipt(receipt: dict[str, object]) -> tuple[bool, str]:
    if not isinstance(receipt, dict) or receipt.get('schema') != 'isycofeedback.receipt/2':
        return False, 'unsupported receipt schema'
    body = dict(receipt)
    claimed = body.pop('receipt_sha256', None)
    return (True, 'VALID') if claimed == sha256(body) else (False, 'receipt hash mismatch')


def redact(value: str, secrets: list[str]) -> str:
    """Replace configured secret values before evidence is persisted."""
    redacted = value
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def create_receipt(action: str, result: CommandResult, secrets: list[str] | None = None) -> dict[str, object]:
    """Build a JSON-safe receipt for one command execution."""
    secret_values = secrets or []
    result_data = {
        key: redact(value, secret_values) if isinstance(value, str) else value
        for key, value in result.to_dict().items()
    }
    return seal_receipt({
        "run_id": uuid4().hex,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "result": result_data,
    })


def save_receipt(repository: Path, receipt: dict[str, object]) -> Path:
    """Write one receipt without overwriting any earlier run."""
    valid, reason = verify_receipt(receipt)
    if not valid:
        raise ValueError(reason)
    identity = receipt.get('run_id')
    if not isinstance(identity, str) or len(identity) != 32 or any(c not in '0123456789abcdef' for c in identity):
        raise ValueError('invalid receipt identity')
    evidence_dir = repository / ".isycofeedback"
    path = evidence_dir / "receipts" / f"{receipt['run_id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    ignore = evidence_dir / ".gitignore"
    if not ignore.exists():
        # receipts hold raw command output; never let them ride along in a commit
        ignore.write_text("*\n", encoding="utf-8")
    lock = evidence_dir / '.ledger-lock'
    try:
        lock.mkdir()
    except FileExistsError as error:
        raise RuntimeError('evidence writer busy or interrupted; inspect ledger before clearing its lock') from error
    try:
        ledger_path = evidence_dir / 'ledger.jsonl'
        if ledger_path.exists() and not verify_ledger(ledger_path)[0]:
            raise ValueError('existing evidence ledger is invalid')
        with path.open('x', encoding='utf-8') as output:
            output.write(json.dumps(receipt, indent=2, ensure_ascii=False) + '\n')
        Ledger(ledger_path).append(
            execution_id=identity, record_sha256=receipt['receipt_sha256'],
            document_sha256=sha256(receipt['result']['command']),
            decision=receipt.get('workflow', {}).get('verdict', receipt['result']['verdict']),
        )
    finally:
        lock.rmdir()
    return path
