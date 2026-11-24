"""The one definition of "better result" -- shared by daily leaderboards, daily bests,
first places, and challenge win/draw/loss, so a tie means the same thing everywhere.

ranking_key() returns a tuple where higher is always better:
- Words: score, then number of valid words.
- Numbers: closeness to the target. Time only breaks ties between exact answers;
  two answers the same non-zero distance away are a tie whatever the time.
- Routes: fastest time.
Equal keys are a tie (shared rank on a leaderboard, a draw in a challenge).
"""


def ranking_key(game: str | None, result: dict) -> tuple[int, int]:
    if game == "numbers":
        distance = result.get("distance", 10**9)
        if distance == 0:
            return (0, -result.get("duration_seconds", 10**9))
        return (-distance, 0)
    if game == "routes":
        return (-result.get("duration_seconds", 10**9), 0)
    return (result.get("score", 0), len(result.get("valid_words") or []))


def outcome(game: str, mine: dict, theirs: dict) -> str:
    """"win", "loss" or "draw" for `mine` against `theirs`."""
    my_key, their_key = ranking_key(game, mine), ranking_key(game, theirs)
    if my_key > their_key:
        return "win"
    if my_key < their_key:
        return "loss"
    return "draw"
