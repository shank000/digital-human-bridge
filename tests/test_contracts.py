import pytest

from dhbridge.contracts import (
    BrainAction, ContractError, Receipt, clean_detail, parse_action_message,
)


def test_action_frame_accepts_the_documented_shape_and_sorts():
    actions = parse_action_message({"now": 10.0, "actions": [
        {"id": 7, "at": 1.0, "kind": "speak", "args": {"text": "hi"}, "status": "pending"},
        {"id": 2, "at": 0.5, "kind": "expression", "args": {"name": "欣喜"}, "status": "pending"},
    ]})
    assert [action.id for action in actions] == [2, 7]
    assert isinstance(actions[0], BrainAction)


@pytest.mark.parametrize("bad", [
    None, [], {}, {"actions": "no"},
    {"actions": [{"id": 0, "kind": "speak", "args": {}}]},
    {"actions": [{"id": True, "kind": "speak", "args": {}}]},
    {"actions": [{"id": 1, "kind": "", "args": {}}]},
    {"actions": [{"id": 1, "kind": "speak", "args": []}]},
    {"actions": [{"id": 1, "kind": "speak", "args": {}, "status": "done"}]},
    {"actions": [{"id": 1, "kind": "speak", "args": {}}, {"id": 1, "kind": "gesture", "args": {}}]},
    {"actions": [{"id": 1, "kind": "speak", "args": {}, "at": float("nan")}]},
    {"actions": [{"id": i, "kind": "breath", "args": {}} for i in range(1, 122)]},
])
def test_malformed_or_nonpending_frames_are_refused(bad):
    with pytest.raises(ContractError):
        parse_action_message(bad)


def test_receipt_shape_and_detail_bound():
    receipt = Receipt(12, "done", "audio-ended")
    assert receipt.to_json() == {"action_id": 12, "status": "done", "detail": "audio-ended"}
    with pytest.raises(ContractError):
        Receipt(0, "done")
    with pytest.raises(ContractError):
        Receipt(1, "finished")
    with pytest.raises(ContractError):
        Receipt(1, "done", "x" * 121)
    assert len(clean_detail("x" * 500)) == 120
    assert "\n" not in clean_detail("a\nb")
