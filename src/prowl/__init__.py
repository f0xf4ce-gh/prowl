__version__ = "0.1.1"  # pyproject.toml reads this.
NAME = "prowl"  # The command's name. pyproject.toml has it too.


class ReviewError(Exception):
    """The review couldn't be carried out. Never the same thing as finding nothing."""
