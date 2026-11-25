"""Answers must not be readable before playing: numbers solutions, every word on a
Words board, and the pre-generated puzzles for upcoming days."""
from datetime import date, timedelta


def test_numbers_solution_only_after_playing(client, auth_headers):
    h = auth_headers("Tom")
    puzzle = client.get("/v1/puzzles/today", params={"game": "numbers"}, headers=h).json()
    assert puzzle["solution"] is None

    result = client.post("/v1/scores", json={
        "puzzle_id": puzzle["puzzle_id"], "duration_seconds": 30,
        "result_value": puzzle["numbers"][0], "steps": [],
    }, headers=h).json()
    assert result["solution"]
    again = client.get("/v1/puzzles/today", params={"game": "numbers"}, headers=h).json()
    assert again["solution"] == result["solution"]


def test_all_words_only_after_playing_todays_board(client, auth_headers):
    h = auth_headers("Tom")
    puzzle = client.get("/v1/puzzles/today", params={"game": "boggle"}, headers=h).json()
    url = f"/v1/puzzles/{puzzle['puzzle_id']}/all-words"
    assert client.get(url, headers=h).status_code == 403

    client.post("/v1/scores", json={"puzzle_id": puzzle["puzzle_id"], "words": [], "duration_seconds": 60}, headers=h)
    assert client.get(url, headers=h).status_code == 200


def test_all_words_open_for_past_puzzles(client, auth_headers, seed_puzzle):
    puzzle_id = seed_puzzle("boggle_2020-01-01", word="CATS", date="2020-01-01")
    assert client.get(f"/v1/puzzles/{puzzle_id}/all-words", headers=auth_headers("Tom")).status_code == 200


def test_future_puzzles_cannot_be_read_or_played(client, auth_headers):
    h = auth_headers("Tom")
    today = client.get("/v1/puzzles/today", params={"game": "boggle"}, headers=h).json()
    tomorrow = f"boggle_{(date.fromisoformat(today['date']) + timedelta(days=1)).isoformat()}"
    assert client.get(f"/v1/puzzles/{tomorrow}", headers=h).status_code == 404
    played = client.post("/v1/scores", json={"puzzle_id": tomorrow, "words": [], "duration_seconds": 60}, headers=h)
    assert played.status_code == 404
