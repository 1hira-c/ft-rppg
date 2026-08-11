import pytest

from pt_bpm.pulsoid import parse_pulsoid_message


def test_parse_pulsoid_message() -> None:
    sample = parse_pulsoid_message(
        '{"measured_at": 1720000000123, "data": {"heart_rate": 73}}',
        received_at_unix_ms=1720000000200,
    )
    assert sample.measured_at_ms == 1720000000123
    assert sample.received_at_unix_ms == 1720000000200
    assert sample.heart_rate == 73


@pytest.mark.parametrize(
    "message",
    [
        "[]",
        "{}",
        '{"measured_at": 1, "data": {}}',
        '{"measured_at": 1, "data": {"heart_rate": 500}}',
    ],
)
def test_parse_pulsoid_message_rejects_invalid_payload(message: str) -> None:
    with pytest.raises(ValueError):
        parse_pulsoid_message(message, received_at_unix_ms=2)
