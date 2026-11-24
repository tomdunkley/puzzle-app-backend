"""Challenge W/D/L records and per-friend, per-game win streaks."""
import pytest

from app.services import challenge_service


@pytest.fixture
def players(client, auth_headers):
    ids = {}
    for name in ("Tom", "Alex"):
        headers = auth_headers(name)
        ids[name] = client.get("/v1/users/me", headers=headers).json()["user_id"]
    return ids["Tom"], ids["Alex"]


def _play_routes(tom, alex, tom_secs, alex_secs, n=[0]):
    """One completed Routes challenge (faster time wins)."""
    n[0] += 1
    c = challenge_service.create_challenge(tom, alex, "routes", f"S{n[0]:04d}", {"grid_size": 5})
    challenge_service.submit_challenge_play(c["challenge_id"], tom, tom_secs)
    challenge_service.submit_challenge_play(c["challenge_id"], alex, alex_secs)
    return c["challenge_id"]


def _record(me, friend, game="routes"):
    summary = {g["game"]: g for g in challenge_service.get_friend_challenge_summary(me, friend)}
    g = summary[game]
    return g["record_wins"], g["record_draws"], g["record_losses"], g["record_win_streak"]


def test_win_streak_grows_with_wins_and_resets_on_a_loss(players):
    tom, alex = players
    _play_routes(tom, alex, 30, 60)
    _play_routes(tom, alex, 30, 60)
    assert _record(tom, alex) == (2, 0, 0, 2)
    assert _record(alex, tom) == (0, 0, 2, 0)

    _play_routes(tom, alex, 90, 60)  # Tom loses
    assert _record(tom, alex) == (2, 0, 1, 0)
    assert _record(alex, tom) == (1, 0, 2, 1)


def test_a_draw_neither_adds_to_nor_breaks_a_win_streak(players):
    tom, alex = players
    _play_routes(tom, alex, 30, 60)
    _play_routes(tom, alex, 45, 45)  # draw
    assert _record(tom, alex) == (1, 1, 0, 1)
    _play_routes(tom, alex, 30, 60)
    assert _record(tom, alex) == (2, 1, 0, 2)


def test_win_streaks_are_separate_per_game(players):
    tom, alex = players
    _play_routes(tom, alex, 30, 60)
    assert _record(tom, alex, "routes")[3] == 1
    assert _record(tom, alex, "boggle")[3] == 0


def test_backfill_rebuilds_win_streaks_in_completion_order(players):
    from app.db import friendships_table

    tom, alex = players
    _play_routes(tom, alex, 30, 60)   # Tom win
    _play_routes(tom, alex, 90, 60)   # Tom loss
    _play_routes(tom, alex, 30, 60)   # Tom win
    _play_routes(tom, alex, 45, 45)   # draw
    _play_routes(tom, alex, 30, 60)   # Tom win -> streak 2
    for me, friend in ((tom, alex), (alex, tom)):
        friendships_table.delete_item(Key={"user_id": me, "friend_id": friend})

    challenge_service.backfill_challenge_records()

    assert _record(tom, alex) == (3, 1, 1, 2)
    assert _record(alex, tom) == (1, 1, 3, 0)


def test_challenge_result_reports_the_servers_outcome(players):
    tom, alex = players
    challenge_id = _play_routes(tom, alex, 45, 45)
    assert challenge_service.get_challenge_result(challenge_id, tom, tom)["outcome"] == "draw"
    challenge_id = _play_routes(tom, alex, 30, 60)
    assert challenge_service.get_challenge_result(challenge_id, tom, tom)["outcome"] == "win"
    assert challenge_service.get_challenge_result(challenge_id, alex, tom)["outcome"] == "loss"
