import pytest

from device_agent.state_machine import (
    ACTIVE_STATUSES,
    ALLOWED_TRANSITIONS,
    DOWNLOAD_SLOT_STATUSES,
    STAGE_TO_STATUS,
    Stage,
    InvalidTransition,
    TaskStatus as S,
    can_transition,
    is_duplicate,
    validate_transition,
)

HAPPY_PATH = [S.PENDING, S.DOWNLOADING, S.INSTALLING, S.VERIFYING, S.SUCCESS]


def test_every_status_has_transition_entry():
    assert set(ALLOWED_TRANSITIONS) == set(S)


@pytest.mark.parametrize("current,new", list(zip(HAPPY_PATH, HAPPY_PATH[1:])))
def test_happy_path_is_allowed(current, new):
    validate_transition(current, new)


@pytest.mark.parametrize("current,new", [
    (S.VERIFYING, S.DOWNLOADING),
    (S.INSTALLING, S.DOWNLOADING),
    (S.VERIFYING, S.INSTALLING),
    (S.PENDING, S.INSTALLING),
    (S.VERIFYING, S.FAILED),
    (S.FAILED, S.SUCCESS),
])
def test_backward_or_illegal_transitions_rejected(current, new):
    with pytest.raises(InvalidTransition):
        validate_transition(current, new)


@pytest.mark.parametrize("terminal", [S.SUCCESS, S.ROLLED_BACK])
def test_success_and_rollback_are_final(terminal):
    assert all(not can_transition(terminal, s) for s in S)


def test_retry_edges():
    assert can_transition(S.FAILED, S.PENDING)
    assert can_transition(S.TIMEOUT, S.PENDING)


def test_reconcile_pending_task_when_device_already_on_target():
    assert can_transition(S.PENDING, S.SUCCESS)


def test_late_report_after_timeout():
    assert can_transition(S.TIMEOUT, S.SUCCESS)
    assert can_transition(S.TIMEOUT, S.ROLLED_BACK)


def test_forward_skip_allowed_when_intermediate_reports_lost():
    assert can_transition(S.DOWNLOADING, S.VERIFYING)
    assert can_transition(S.DOWNLOADING, S.SUCCESS)


def test_duplicate_detection():
    assert is_duplicate(S.INSTALLING, S.INSTALLING)
    assert not is_duplicate(S.INSTALLING, S.VERIFYING)


def test_device_cannot_report_server_only_statuses():
    reportable = set(STAGE_TO_STATUS.values())
    assert S.PENDING not in reportable
    assert S.DOWNLOADING not in reportable
    assert S.TIMEOUT not in reportable
    assert S.SUCCESS not in ACTIVE_STATUSES


def test_stage_mapping_q5():
    assert STAGE_TO_STATUS[Stage.DOWNLOADED] == S.INSTALLING
    assert STAGE_TO_STATUS[Stage.INSTALLING] == S.INSTALLING
    assert set(STAGE_TO_STATUS) == set(Stage)


def test_only_downloading_holds_download_slot():
    assert DOWNLOAD_SLOT_STATUSES == {S.DOWNLOADING}


def test_pending_can_expire_by_wave_deadline():
    assert can_transition(S.PENDING, S.TIMEOUT)
