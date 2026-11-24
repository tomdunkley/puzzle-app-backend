"""Leaderboards and challenges must agree on what counts as a tie."""
from app.services.ranking import outcome, ranking_key
from app.services.score_service import _assign_ranks


def _numbers(distance, secs):
    return {"game": "numbers", "distance": distance, "duration_seconds": secs}


def _words(score, n_words):
    return {"game": "boggle", "score": score, "valid_words": [f"w{i}" for i in range(n_words)]}


def _routes(secs):
    return {"game": "routes", "duration_seconds": secs}


def _ranks(items):
    items = sorted(items, key=lambda i: ranking_key(i["game"], i), reverse=True)
    return [rank for rank, _ in _assign_ranks(items)]


# Each case: (a, b, expected challenge outcome for a). The leaderboard must tie
# exactly when the challenge is a draw.
CASES = [
    (_numbers(5, 30), _numbers(5, 90), "draw"),   # same non-zero distance: time ignored
    (_numbers(0, 30), _numbers(0, 90), "win"),    # both exact: faster wins
    (_numbers(0, 90), _numbers(3, 10), "win"),    # exact beats close, however slow
    (_numbers(0, 45), _numbers(0, 45), "draw"),
    (_words(10, 3), _words(10, 5), "loss"),       # same score: more words wins
    (_words(10, 4), _words(10, 4), "draw"),
    (_words(0, 0), _words(0, 0), "draw"),
    (_routes(40), _routes(55), "win"),
    (_routes(40), _routes(40), "draw"),
]


def test_challenge_outcomes():
    for a, b, expected in CASES:
        assert outcome(a["game"], a, b) == expected, (a, b)
        flipped = {"win": "loss", "loss": "win", "draw": "draw"}[expected]
        assert outcome(b["game"], b, a) == flipped, (b, a)


def test_leaderboard_ties_exactly_when_challenge_draws():
    for a, b, expected in CASES:
        ranks = _ranks([a, b])
        assert (ranks == [1, 1]) == (expected == "draw"), (a, b, ranks)
