def _user_id(client, headers):
    return client.get("/v1/users/me", headers=headers).json()["user_id"]


def test_update_display_name_succeeds(client, auth_headers):
    tom = auth_headers("Tom")
    response = client.patch("/v1/users/me", json={"display_name": "Thomas"}, headers=tom)
    assert response.status_code == 200
    assert response.json()["display_name"] == "Thomas"


def test_update_display_name_rejects_duplicate(client, auth_headers):
    auth_headers("Alex")
    tom = auth_headers("Tom")
    response = client.patch("/v1/users/me", json={"display_name": "Alex"}, headers=tom)
    assert response.status_code == 409


def test_update_display_name_allows_keeping_own_name(client, auth_headers):
    tom = auth_headers("Tom")
    response = client.patch("/v1/users/me", json={"display_name": "Tom"}, headers=tom)
    assert response.status_code == 200


def test_update_display_name_rejects_at_sign(client, auth_headers):
    tom = auth_headers("Tom")
    response = client.patch("/v1/users/me", json={"display_name": "Tom@Puzzles"}, headers=tom)
    assert response.status_code == 422


def test_update_avatar_succeeds(client, auth_headers):
    tom = auth_headers("Tom")
    response = client.patch("/v1/users/me", json={"avatar_id": "words"}, headers=tom)
    assert response.status_code == 200
    assert response.json()["avatar_id"] == "words"


def test_update_avatar_rejects_invalid_id(client, auth_headers):
    tom = auth_headers("Tom")
    response = client.patch("/v1/users/me", json={"avatar_id": "not-a-real-avatar"}, headers=tom)
    assert response.status_code == 400


def test_update_avatar_color_succeeds(client, auth_headers):
    tom = auth_headers("Tom")
    response = client.patch("/v1/users/me", json={"avatar_color_id": "green"}, headers=tom)
    assert response.status_code == 200
    assert response.json()["avatar_color_id"] == "green"


def test_update_avatar_color_rejects_invalid_id(client, auth_headers):
    tom = auth_headers("Tom")
    response = client.patch("/v1/users/me", json={"avatar_color_id": "not-a-real-color"}, headers=tom)
    assert response.status_code == 400


def test_visible_on_global_leaderboard_defaults_true(client, auth_headers):
    tom = auth_headers("Tom")
    assert client.get("/v1/users/me", headers=tom).json()["visible_on_global_leaderboard"] is True


def test_update_visible_on_global_leaderboard(client, auth_headers):
    tom = auth_headers("Tom")
    response = client.patch("/v1/users/me", json={"visible_on_global_leaderboard": False}, headers=tom)
    assert response.status_code == 200
    assert response.json()["visible_on_global_leaderboard"] is False


def test_users_me_requires_auth(client):
    assert client.get("/v1/users/me").status_code == 401
    assert client.patch("/v1/users/me", json={"avatar_id": "dice"}).status_code == 401


def test_update_streak_for_play_is_idempotent_per_date(client, auth_headers):
    from app.services.user_service import update_streak_for_play

    tom_id = _user_id(client, auth_headers("Tom"))
    update_streak_for_play(tom_id, "boggle", "2026-02-01")
    streak = update_streak_for_play(tom_id, "boggle", "2026-02-01")
    assert streak["current"] == 1


def test_delete_account_removes_scores_and_challenges(client, auth_headers, seed_puzzle):
    from app.db import challenges_table, scores_table
    from app.services import challenge_service

    puzzle_id = seed_puzzle("boggle_2026-05-01", word="CATS")
    tom = auth_headers("Tom")
    alex = auth_headers("Alex")
    tom_id = _user_id(client, tom)
    alex_id = _user_id(client, alex)
    for headers in (tom, alex):
        client.post(
            "/v1/scores", json={"puzzle_id": puzzle_id, "words": ["cats"], "duration_seconds": 60}, headers=headers
        )
    sent = challenge_service.create_challenge(tom_id, alex_id, "numbers", "seed-1", {"numbers": [1], "target": 1})
    received = challenge_service.create_challenge(alex_id, tom_id, "boggle", "seed-2", {"board": ["A"] * 25})

    deleted = client.delete("/v1/users/me", headers=tom)
    assert deleted.status_code == 200
    assert deleted.json() == {"status": "ok"}  # the Android client throws on an empty 204

    assert scores_table.get_item(Key={"puzzle_id": puzzle_id, "user_id": tom_id}).get("Item") is None
    assert scores_table.get_item(Key={"puzzle_id": puzzle_id, "user_id": alex_id}).get("Item") is not None
    for challenge in (sent, received):
        assert challenges_table.get_item(Key={"challenge_id": challenge["challenge_id"]}).get("Item") is None
    names = {e["display_name"] for e in client.get(f"/v1/leaderboards/{puzzle_id}/global", headers=alex).json()["entries"]}
    assert names == {"Alex"}


def test_profile_today_score_uses_the_puzzle_day_not_the_utc_date(client, auth_headers, seed_puzzle, monkeypatch):
    """Before 8am UK time the puzzle day is still "yesterday"; the today-score link
    must point at the puzzle actually played, not one built from the UTC date."""
    from app.services import score_service

    monkeypatch.setattr(score_service, "today_iso", lambda: "2026-03-14")
    puzzle_id = seed_puzzle("boggle_2026-03-14", word="CATS", date="2026-03-14")
    tom = auth_headers("Tom")
    client.post("/v1/scores", json={"puzzle_id": puzzle_id, "words": ["cats"], "duration_seconds": 60}, headers=tom)

    profile = client.get(f"/v1/users/{_user_id(client, tom)}/profile", headers=tom).json()
    assert profile["today_boggle"]["puzzle_id"] == "boggle_2026-03-14"


def test_endpoints_without_a_result_still_send_a_body(client, auth_headers):
    # Retrofit turns an empty 204 into a null body, which the app's Unit-returning
    # calls throw on -- so these answer 200 with a small JSON body instead.
    tom = auth_headers("Tom")
    saved = client.post("/v1/users/me/fcm-token", json={"token": "abc"}, headers=tom)
    assert saved.status_code == 200 and saved.json() == {"status": "ok"}


def test_a_deleted_account_can_no_longer_refresh_or_load_its_profile(client):
    # The app signs out when both of these 401 -- with a 404 it was left on a
    # "user not found" screen with no way to sign out.
    login = client.post("/v1/auth/dev-login", json={"display_name": "Tom"}).json()
    headers = {"Authorization": f"Bearer {login['access_token']}"}
    assert client.delete("/v1/users/me", headers=headers).status_code == 200

    assert client.get("/v1/users/me", headers=headers).status_code == 401
    refreshed = client.post("/v1/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert refreshed.status_code == 401


def test_generated_names_never_trip_the_profanity_filter(monkeypatch):
    # "Starlit" + "Waterfall" spells "twat" across the join; sign-up used to fail with it.
    import random

    from app.services import user_service

    picks = iter(["Starlit", "Waterfall", "Calm", "River"])
    monkeypatch.setattr(random, "choice", lambda seq: next(picks))
    monkeypatch.setattr(random, "randint", lambda lo, hi: 42)
    monkeypatch.setattr(user_service, "find_user_by_display_name_lower", lambda name: None)
    assert user_service.generate_display_name() == "CalmRiver42"
