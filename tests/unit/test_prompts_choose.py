"""prompts.choose: Enter picks the default, end of input is None, junk asks again."""

from __future__ import annotations

from aap_demo.core import prompts


def _reader(*answers):
    queue = list(answers)

    def read(_question: str) -> str:
        if not queue:
            raise EOFError
        return queue.pop(0)

    return read


def test_enter_picks_the_default() -> None:
    assert prompts.choose("? ", ("1", "2"), default="1", read=_reader("")) == "1"


def test_a_word_is_matched_by_its_first_letter() -> None:
    assert prompts.choose("? ", ("r", "q"), default="r", read=_reader("Quit")) == "q"


def test_an_unknown_answer_asks_again() -> None:
    assert prompts.choose("? ", ("1", "2"), default="1", read=_reader("7", "2")) == "2"


def test_end_of_input_is_none() -> None:
    assert prompts.choose("? ", ("1", "2"), default="1", read=_reader()) is None
