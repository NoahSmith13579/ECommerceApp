import pytest

from support_agent.router import quick_confirmation


@pytest.mark.parametrize(
    "text",
    [
        "yes",
        "Yes please",
        "yes go ahead",
        "Yes, go ahead!",
        "ok, do it",
        "sure thanks",
        "confirm.",
    ],
)
def test_a_plain_yes_confirms_without_a_model_call(text: str):
    assert quick_confirmation(text) == "confirm"


@pytest.mark.parametrize(
    "text", ["no", "No thanks", "no, don't", "nope.", "never mind"]
)
def test_a_plain_no_declines_without_a_model_call(text: str):
    assert quick_confirmation(text) == "decline"


@pytest.mark.parametrize(
    "text",
    [
        "yes but only the mug",
        "no, go ahead",
        "yes no",
        "what would the refund be?",
        "ok what about my other order",
        "cancel it",
    ],
)
def test_anything_less_clear_is_left_to_the_router(text: str):
    assert quick_confirmation(text) is None
