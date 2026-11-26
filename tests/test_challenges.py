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


def _wipe_records(table, me, friend):
    """Clears the stored challenge counters but keeps the friendship itself."""
    item = table.get_item(Key={"user_id": me, "friend_id": friend})["Item"]
    table.put_item(Item={k: v for k, v in item.items() if not k.startswith("ch_")})


def _best(me, friend, game="routes"):
    summary = {g["game"]: g for g in challenge_service.get_friend_challenge_summary(me, friend)}
    return summary[game]["record_best_win_streak"]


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
        _wipe_records(friendships_table, me, friend)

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


@pytest.fixture
def pushes(monkeypatch):
    sent = []
    monkeypatch.setattr(
        challenge_service, "send_push",
        lambda user_id, title, body, data=None: sent.append((user_id, title)),
    )
    return sent


def test_friend_is_notified_when_the_challenge_is_created(players, pushes):
    tom, alex = players
    c = challenge_service.create_challenge(tom, alex, "routes", "S1", {"grid_size": 5})
    assert pushes == [(alex, "New challenge")]

    challenge_service.submit_challenge_play(c["challenge_id"], tom, 30)
    assert pushes == [(alex, "New challenge")]  # nothing more until it's finished

    challenge_service.submit_challenge_play(c["challenge_id"], alex, 40)
    assert pushes == [(alex, "New challenge"), (tom, "Challenge complete")]


def test_only_one_challenge_per_pair_and_game_even_when_both_start_at_once(players, monkeypatch):
    """Simulate both players' "new challenge" requests passing the open-challenge
    check at the same moment: the second must still be refused."""
    tom, alex = players
    challenge_service.create_challenge(tom, alex, "routes", "S1", {"grid_size": 5})

    real_query = challenge_service.challenges_table.query
    monkeypatch.setattr(challenge_service.challenges_table, "query", lambda **kw: {"Items": []})
    with pytest.raises(challenge_service.ChallengeAlreadyExistsError):
        challenge_service.create_challenge(alex, tom, "routes", "S2", {"grid_size": 5})
    monkeypatch.setattr(challenge_service.challenges_table, "query", real_query)

    open_routes = [c for c in challenge_service.get_challenges_for_pair(tom, alex)
                   if c["game"] == "routes" and c["status"] == "open"]
    assert len(open_routes) == 1
    # A different game is unaffected
    challenge_service.create_challenge(alex, tom, "numbers", "S3", {"numbers": [1], "target": 1})


def test_a_new_challenge_can_start_once_the_last_one_finishes(players):
    tom, alex = players
    _play_routes(tom, alex, 30, 60)
    challenge_service.create_challenge(alex, tom, "routes", "S9", {"grid_size": 5})


def test_an_expired_open_challenge_lock_does_not_block_a_new_one(players):
    from app.db import challenges_table

    tom, alex = players
    challenges_table.put_item(Item={
        "challenge_id": challenge_service._open_lock_key(challenge_service._make_pair_key(tom, alex), "routes"),
        "lock_for": "ch_gone", "expires_at_epoch": 1,
    })
    challenge_service.create_challenge(tom, alex, "routes", "S1", {"grid_size": 5})


def test_best_win_streak_is_kept_after_the_streak_resets(players):
    tom, alex = players
    for _ in range(3):
        _play_routes(tom, alex, 30, 60)
    _play_routes(tom, alex, 90, 60)   # loss resets current
    _play_routes(tom, alex, 30, 60)
    assert _record(tom, alex)[3] == 1
    assert _best(tom, alex) == 3
    assert _best(alex, tom) == 1


def test_backfill_rebuilds_best_win_streak(players):
    from app.db import friendships_table

    tom, alex = players
    for _ in range(2):
        _play_routes(tom, alex, 30, 60)
    _play_routes(tom, alex, 90, 60)
    for me, friend in ((tom, alex), (alex, tom)):
        _wipe_records(friendships_table, me, friend)
    challenge_service.backfill_challenge_records()
    assert _best(tom, alex) == 2
    assert _record(tom, alex)[3] == 0


def test_challenge_result_includes_win_streaks(players):
    tom, alex = players
    _play_routes(tom, alex, 30, 60)
    challenge_id = _play_routes(tom, alex, 30, 60)
    mine = challenge_service.get_challenge_result(challenge_id, tom, tom)
    assert (mine["win_streak"], mine["best_win_streak"]) == (2, 2)
    theirs = challenge_service.get_challenge_result(challenge_id, alex, tom)
    assert (theirs["win_streak"], theirs["best_win_streak"]) == (0, 0)


def _numbers_challenge(tom, alex, numbers, target):
    c = challenge_service.create_challenge(tom, alex, "numbers", "N1", {"numbers": numbers, "target": target})
    challenge_service.submit_challenge_play(c["challenge_id"], tom, 30, result_value=numbers[0], steps=[])
    challenge_service.submit_challenge_play(c["challenge_id"], alex, 30, result_value=numbers[1], steps=[])
    return c["challenge_id"]


def test_numbers_challenge_result_has_a_solution_for_both_players(players):
    tom, alex = players
    challenge_id = _numbers_challenge(tom, alex, [100, 75, 6, 3, 2, 1], 513)
    for user in (tom, alex):
        detail = challenge_service.get_challenge_result(challenge_id, user, tom)
        assert detail["solution_value"] == 513
        assert detail["solution_steps"][-1]["result"] == 513


def test_unsolvable_numbers_challenge_shows_the_closest_possible(players):
    tom, alex = players
    challenge_id = _numbers_challenge(tom, alex, [1, 1, 1, 1, 1, 1], 999)
    detail = challenge_service.get_challenge_result(challenge_id, tom, tom)
    assert detail["solution_value"] == 9  # (1+1+1) * (1+1+1)
    assert detail["solution_steps"][-1]["result"] == 9


def test_target_that_is_a_starting_number_needs_no_steps(players):
    tom, alex = players
    challenge_id = _numbers_challenge(tom, alex, [100, 75, 6, 3, 2, 1], 100)
    detail = challenge_service.get_challenge_result(challenge_id, tom, tom)
    assert detail["solution_value"] == 100
    assert detail["solution_steps"] == []


def test_cannot_see_opponents_result_before_playing(players):
    tom, alex = players
    c = challenge_service.create_challenge(tom, alex, "routes", "S1", {"grid_size": 5})
    challenge_service.submit_challenge_play(c["challenge_id"], tom, 30)
    with pytest.raises(challenge_service.NotYetPlayedError):
        challenge_service.get_challenge_result(c["challenge_id"], tom, alex)
    # Tom can still look at his own result while waiting.
    assert challenge_service.get_challenge_result(c["challenge_id"], tom, tom)["user_id"] == tom


def test_summary_says_who_started_the_open_challenge(players):
    tom, alex = players
    challenge_service.create_challenge(tom, alex, "routes", "S1", {"grid_size": 5})
    mine = {g["game"]: g for g in challenge_service.get_friend_challenge_summary(tom, alex)}["routes"]
    theirs = {g["game"]: g for g in challenge_service.get_friend_challenge_summary(alex, tom)}["routes"]
    # Tom backed out before playing: it's still his turn, but he wasn't "challenged".
    assert (mine["status"], mine["created_by_me"]) == ("open", True)
    assert (theirs["status"], theirs["created_by_me"]) == ("open", False)


def test_backfill_does_not_re_friend_people_who_unfriended(players):
    from app.db import friendships_table

    tom, alex = players
    _play_routes(tom, alex, 30, 60)
    for me, friend in ((tom, alex), (alex, tom)):
        friendships_table.delete_item(Key={"user_id": me, "friend_id": friend})

    result = challenge_service.backfill_challenge_records()

    assert result["friendship_records_updated"] == 0
    assert result["skipped_no_longer_friends"] == 2
    assert friendships_table.get_item(Key={"user_id": tom, "friend_id": alex}).get("Item") is None
