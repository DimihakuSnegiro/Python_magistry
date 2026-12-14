import copy
import json
import os
import subprocess
import sys
from dataclasses import asdict, replace

import pytest

from school.application import build_application
from school.errors import SubmissionError
from school.hash import submission_hash
from school.parser import parse_submission


def test_accepted_duplicate_conflict_and_new_version(app, raw_submission):
    before = copy.deepcopy(raw_submission)
    first = app.submission_service.accept(raw_submission)
    assert first.status == "accepted"
    original = app.repository.get("sub-001")
    repeated = app.submission_service.accept(copy.deepcopy(raw_submission))
    assert repeated.status == "duplicate"
    assert repeated.content_hash == first.content_hash
    assert len(app.repository) == 1
    changed = copy.deepcopy(raw_submission)
    changed["code"] += "\n"
    with pytest.raises(SubmissionError) as caught:
        app.submission_service.accept(changed)
    assert caught.value.code == "conflict"
    assert app.repository.get("sub-001") == original
    assert len(app.repository) == 1
    changed["submission_id"] = "sub-002"
    assert app.submission_service.accept(changed).status == "accepted"
    assert len(app.repository) == 2
    assert raw_submission == before


def test_invalid_submission_has_no_repository_effect(app, raw_submission):
    raw_submission["student_id"] = " "
    with pytest.raises(SubmissionError):
        app.submission_service.accept(raw_submission)
    assert len(app.repository) == 0
    assert app.repository.get("sub-001") is None


def test_repository_rejects_overwrite(app, submission):
    app.repository.add(submission)
    with pytest.raises(SubmissionError):
        app.repository.add(replace(submission, text="changed"))
    assert app.repository.get(submission.submission_id) == submission
    assert app.repository.get("missing") is None


def test_application_instances_do_not_share_state(raw_submission):
    first, second = build_application(), build_application()
    first.submission_service.accept(raw_submission)
    assert len(first.repository) == 1
    assert len(second.repository) == 0


def test_hash_ignores_key_order_and_tracks_original_content(raw_submission):
    value = parse_submission(raw_submission)
    reordered = dict(reversed(list(raw_submission.items())))
    assert submission_hash(value) == submission_hash(parse_submission(reordered))
    for changed in [
        replace(value, code=value.code + "\n"),
        replace(value, student_id="other"),
    ]:
        assert submission_hash(value) != submission_hash(changed)


def test_hash_is_stable_in_another_process(raw_submission, tmp_path):
    path = tmp_path / "submission.json"
    path.write_text(json.dumps(raw_submission), encoding="utf-8")
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    script = (
        "import sys; from pathlib import Path; from school.parser import parse_submission_json; "
        "from school.hash import submission_hash; "
        "print(submission_hash(parse_submission_json(Path(sys.argv[1]).read_text(encoding='utf-8'))))"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert result.stdout.strip() == submission_hash(parse_submission(raw_submission))


def test_nested_copy_does_not_change_stored_version(app, raw_submission):
    app.submission_service.accept(raw_submission)
    original = asdict(app.repository.get("sub-001"))
    raw_submission["ai_declaration"]["verified_by_student"] = True
    assert asdict(app.repository.get("sub-001")) == original
