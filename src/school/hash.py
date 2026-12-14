import hashlib
import json
from dataclasses import asdict

from .models import Submission


def canonical_json(value: object) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def stable_hash(value: object) -> str:
    data = canonical_json(value)
    result = hashlib.sha256(data.encode("utf-8")).hexdigest()
    return result


def submission_hash(value: Submission) -> str:
    data = asdict(value)
    result = stable_hash(data)
    return result
