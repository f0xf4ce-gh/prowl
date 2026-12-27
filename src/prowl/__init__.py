import re

__version__ = "0.1.1"  # pyproject.toml reads this.
NAME = "prowl"  # The command's name. pyproject.toml has it too.


class ReviewError(Exception):
    """The review couldn't be carried out. Never the same thing as finding nothing."""


def clean(text):
    """Text from an AI or a pull request mustn't be able to control the terminal."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", "", text)
