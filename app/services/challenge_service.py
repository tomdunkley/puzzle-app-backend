import logging
import uuid
from datetime import datetime, timedelta, timezone

from botocore.exceptions import ClientError

from app.db import challenges_table, friendships_table
from app.services.boggle import score_words
from app.services.numbers_game import validate_numbers_attempt
from app.services.push_service import send_push
from app.services.ranking import outcome as challenge_outcome
from app.services.user_service import get_user

logger = logging.getLogger(__name__)


class ChallengeNotFoundError(Exception):
    pass


class ChallengeAlreadyExistsError(Exception):
    pass


class ChallengeNotOpenError(Exception):
    pass


class AlreadyPlayedError(Exception):
    pass


class NotAParticipantError(Exception):
    pass


class NotYetPlayedError(Exception):
    """The requester tried to see their opponent's result before playing themselves."""


class PlayNotFoundError(Exception):
    pass


def _make_pair_key(a: str, b: str) -> str:
    return f"{min(a, b)}#{max(a, b)}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_result_summary(game: str, result: dict) -> str:
    if game == "boggle":
        score = result.get("score", 0)
        return "1 pt" if score == 1 else f"{score} pts"
    elif game == "numbers":
        distance = result.get("distance", 0)
        secs = result.get("duration_seconds", 0)
        return f"Exact ({secs}s)" if distance == 0 else f"{distance} away"
    else:
        secs = result.get("duration_seconds", 0)
        m, s = divmod(secs, 60)
        return f"{m}m {s}s" if m > 0 else f"{s}s"


def _open_lock_key(pair_key: str, game: str) -> str:
    """Key of the item that marks "this pair has an open challenge in this game".

    Lives in the challenges table but carries none of the GSI attributes, so it never
    shows up in byPair/byChallenger/byChallengee queries, and has no status, so scans
    for completed challenges skip it. It's what makes creation race-free: two people
    starting the same challenge at the same moment can't both take it.
    """
    return f"lock#{pair_key}#{game}"


def _release_open_lock(challenge: dict) -> None:
    try:
        challenges_table.delete_item(
            Key={"challenge_id": _open_lock_key(challenge["pair_key"], challenge["game"])},
            ConditionExpression="lock_for = :cid",
            ExpressionAttributeValues={":cid": challenge["challenge_id"]},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def create_challenge(challenger_id: str, friend_id: str, game: str, seed: str, puzzle_data: dict) -> dict:
    """Create a new challenge and notify the friend straight away.

    Raises ChallengeAlreadyExistsError if this pair already has an open challenge in
    this game -- including one the friend created a moment ago.
    """
    pair_key = _make_pair_key(challenger_id, friend_id)

    existing = challenges_table.query(
        IndexName="byPair",
        KeyConditionExpression="pair_key = :pk",
        FilterExpression="#s = :open AND game = :game",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":pk": pair_key, ":open": "open", ":game": game},
    )
    if existing.get("Items"):
        raise ChallengeAlreadyExistsError(f"Open {game} challenge already exists for this pair")

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=7)
    challenge_id = f"ch_{uuid.uuid4().hex[:12]}"

    # The query above is only a fast path (and covers challenges created before the
    # lock existed); this conditional write is what actually stops two at once. A lock
    # past its expiry is stale (TTL deletion can lag) and may be taken over.
    try:
        challenges_table.put_item(
            Item={
                "challenge_id": _open_lock_key(pair_key, game),
                "lock_for": challenge_id,
                "expires_at_epoch": int(expires_at.timestamp()),
            },
            ConditionExpression="attribute_not_exists(challenge_id) OR expires_at_epoch < :now",
            ExpressionAttributeValues={":now": int(now.timestamp())},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ChallengeAlreadyExistsError(f"Open {game} challenge already exists for this pair")
        raise

    item = {
        "challenge_id": challenge_id,
        "pair_key": pair_key,
        "game": game,
        "challenger_id": challenger_id,
        "challengee_id": friend_id,
        "status": "open",
        "created_at": now.isoformat(),
        "expires_at_epoch": int(expires_at.timestamp()),
        "seed": seed,
        "puzzle_data": puzzle_data,
    }
    try:
        challenges_table.put_item(Item=item)
    except Exception:
        _release_open_lock(item)
        raise

    challenger = get_user(challenger_id)
    name = challenger.get("display_name", "A friend") if challenger else "A friend"
    send_push(
        friend_id,
        "New challenge",
        f"{name} has created a {_game_display(game)} challenge, time to respond!",
        data={"navigate_to": "challenges", "game": game},
    )
    return item


def _game_display(game: str) -> str:
    return {"boggle": "Words", "numbers": "Numbers", "routes": "Routes"}.get(game, "puzzle")


def get_challenge(challenge_id: str) -> dict | None:
    return challenges_table.get_item(
        Key={"challenge_id": challenge_id},
        ConsistentRead=True,
    ).get("Item")


def _update_challenge_record(
    challenger_id: str, challengee_id: str, game: str,
    challenger_result: dict, challengee_result: dict,
    challenge_id: str,
) -> None:
    """Atomically update per-game W/D/L counters and win streaks, and store the last
    challenge id, on both friendship items.

    Win streak (ch_<game>_ws): +1 on a win, back to 0 on a loss, unchanged on a draw.
    Best win streak (ch_<game>_wsb): the highest the win streak has ever been.
    """
    challenger_outcome = challenge_outcome(game, challenger_result, challengee_result)
    challengee_outcome = {"win": "loss", "loss": "win", "draw": "draw"}[challenger_outcome]
    last_id_attr = f"last_ch_{game}_id"
    for user_id, friend_id, result in [
        (challenger_id, challengee_id, challenger_outcome),
        (challengee_id, challenger_id, challengee_outcome),
    ]:
        values = {":one": 1, ":cid": challenge_id}
        if result == "win":
            update = f"ADD ch_{game}_w :one, ch_{game}_ws :one SET {last_id_attr} = :cid"
        elif result == "loss":
            update = f"ADD ch_{game}_l :one SET ch_{game}_ws = :zero, {last_id_attr} = :cid"
            values[":zero"] = 0
        else:
            update = f"ADD ch_{game}_d :one SET {last_id_attr} = :cid"
        response = friendships_table.update_item(
            Key={"user_id": user_id, "friend_id": friend_id},
            UpdateExpression=update,
            ExpressionAttributeValues=values,
            ReturnValues="UPDATED_NEW",
        )
        if result == "win":
            _raise_best_win_streak(user_id, friend_id, game, int(response["Attributes"][f"ch_{game}_ws"]))


def _raise_best_win_streak(user_id: str, friend_id: str, game: str, streak: int) -> None:
    """Sets the best win streak to `streak` if that beats it (atomic, never lowers it)."""
    best = f"ch_{game}_wsb"
    try:
        friendships_table.update_item(
            Key={"user_id": user_id, "friend_id": friend_id},
            UpdateExpression=f"SET {best} = :s",
            ConditionExpression=f"attribute_not_exists({best}) OR {best} < :s",
            ExpressionAttributeValues={":s": streak},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def _win_streaks(user_id: str, friend_id: str, game: str) -> tuple[int, int]:
    """(current, best) win streak of user_id against friend_id in game."""
    item = friendships_table.get_item(Key={"user_id": user_id, "friend_id": friend_id}).get("Item") or {}
    return int(item.get(f"ch_{game}_ws", 0)), int(item.get(f"ch_{game}_wsb", 0))


def get_challenges_for_pair(user_id: str, friend_id: str) -> list[dict]:
    """All challenges between two users, newest first."""
    pair_key = _make_pair_key(user_id, friend_id)
    response = challenges_table.query(
        IndexName="byPair",
        KeyConditionExpression="pair_key = :pk",
        ScanIndexForward=False,
        ExpressionAttributeValues={":pk": pair_key},
    )
    return response.get("Items", [])


def submit_challenge_play(
    challenge_id: str,
    user_id: str,
    duration_seconds: int,
    words: list[str] | None = None,
    result_value: int | None = None,
    steps: list[dict] | None = None,
) -> dict:
    """Submit a play result for a challenge. Returns the updated challenge."""
    challenge = get_challenge(challenge_id)
    if challenge is None:
        raise ChallengeNotFoundError(challenge_id)
    if challenge["status"] != "open":
        raise ChallengeNotOpenError(challenge_id)

    challenger_id = challenge["challenger_id"]
    challengee_id = challenge["challengee_id"]

    if user_id == challenger_id:
        result_field = "challenger_result"
        other_result_field = "challengee_result"
    elif user_id == challengee_id:
        result_field = "challengee_result"
        other_result_field = "challenger_result"
    else:
        raise NotAParticipantError(user_id)

    game = challenge["game"]
    puzzle_data = challenge["puzzle_data"]
    play_result = {"submitted_at": _now_iso(), "duration_seconds": duration_seconds}

    if game == "boggle":
        board = puzzle_data.get("board", [])
        valid_words, score = score_words(board, words or [])
        play_result["score"] = score
        play_result["valid_words"] = valid_words
    elif game == "numbers":
        validated = validate_numbers_attempt(
            puzzle_data.get("numbers", []),
            puzzle_data.get("target", 0),
            result_value,
            steps or [],
        )
        play_result["result_value"] = validated["result_value"]
        play_result["distance"] = validated["distance"]
        play_result["steps"] = validated["steps"]
    # routes: just duration, no additional validation needed

    # Write result atomically — condition prevents double-submission even under concurrent requests
    try:
        challenges_table.update_item(
            Key={"challenge_id": challenge_id},
            UpdateExpression="SET #rf = :result",
            ConditionExpression="attribute_not_exists(#rf)",
            ExpressionAttributeNames={"#rf": result_field},
            ExpressionAttributeValues={":result": play_result},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise AlreadyPlayedError(user_id)
        raise

    # Re-read (strongly consistent) to see if the other player has also submitted.
    # The conditional update ensures only one of two simultaneous completions fires,
    # and only that request updates the W/D/L counters.
    updated = get_challenge(challenge_id)
    completed_by_this_request = False
    if updated.get("challenger_result") is not None and updated.get("challengee_result") is not None:
        try:
            challenges_table.update_item(
                Key={"challenge_id": challenge_id},
                UpdateExpression="SET #s = :completed REMOVE expires_at_epoch",
                ConditionExpression="#s = :open",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":completed": "completed", ":open": "open"},
            )
            completed_by_this_request = True
            _release_open_lock(challenge)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    both_played = updated.get("challenger_result") is not None and updated.get("challengee_result") is not None

    if completed_by_this_request:
        try:
            _update_challenge_record(
                challenger_id, challengee_id, challenge["game"],
                updated["challenger_result"], updated["challengee_result"],
                challenge_id,
            )
        except Exception:
            logger.exception("failed to update challenge record for %s", challenge_id)
    new_status = "completed" if both_played else "open"

    # The "new challenge" notification went out when the challenge was created. The
    # only one left is "complete", sent once, by whichever submission finished it.
    if completed_by_this_request:
        other_id = challengee_id if user_id == challenger_id else challenger_id
        me = get_user(user_id)
        my_name = me.get("display_name", "Your opponent") if me else "Your opponent"
        send_push(
            other_id,
            "Challenge complete",
            f"See how you did against {my_name} in {_game_display(game)}.",
            data={"navigate_to": "challenges", "game": game},
        )

    return {**challenge, result_field: play_result, "status": new_status}


def get_friend_challenge_summary(user_id: str, friend_id: str) -> list[dict]:
    """Per-game summary of challenges between two users."""
    challenges = get_challenges_for_pair(user_id, friend_id)
    friendship_item = friendships_table.get_item(
        Key={"user_id": user_id, "friend_id": friend_id}
    ).get("Item") or {}
    result = []

    for game in ("boggle", "numbers", "routes"):
        game_challenges = [c for c in challenges if c["game"] == game]
        active = next((c for c in game_challenges if c["status"] == "open"), None)
        last_completed = next((c for c in game_challenges if c["status"] == "completed"), None)

        wins = int(friendship_item.get(f"ch_{game}_w", 0))
        losses = int(friendship_item.get(f"ch_{game}_l", 0))
        draws = int(friendship_item.get(f"ch_{game}_d", 0))
        win_streak = int(friendship_item.get(f"ch_{game}_ws", 0))
        best_win_streak = int(friendship_item.get(f"ch_{game}_wsb", 0))

        active_status = None
        if active is not None:
            if active["challenger_id"] == user_id:
                active_status = "waiting" if active.get("challenger_result") is not None else "open"
            else:
                active_status = "waiting" if active.get("challengee_result") is not None else "open"

        pd = active.get("puzzle_data") if active else None
        # Inject seed into puzzle_data for all games so clients can display it in the title.
        if active and pd is not None:
            pd = {**pd, "seed": active.get("seed", "")}

        last_result = None
        if last_completed is not None:
            cr = last_completed.get("challenger_result")
            cgr = last_completed.get("challengee_result")
            if cr is not None and cgr is not None:
                my_r = cr if last_completed["challenger_id"] == user_id else cgr
                their_r = cgr if last_completed["challenger_id"] == user_id else cr
                outcome = challenge_outcome(game, my_r, their_r)
                last_result = {
                    "outcome": outcome,
                    "my_summary": _format_result_summary(game, my_r),
                    "their_summary": _format_result_summary(game, their_r),
                }

        result.append({
            "game": game,
            "challenge_id": active["challenge_id"] if active else None,
            "status": active_status,
            "puzzle_data": pd,
            "record_wins": wins,
            "record_losses": losses,
            "record_draws": draws,
            "record_win_streak": win_streak,
            "record_best_win_streak": best_win_streak,
            "last_challenge_id": last_completed["challenge_id"] if last_completed else None,
            "last_result": last_result,
            "expires_at_epoch": active.get("expires_at_epoch") if active else None,
            # Lets the client say "you started this" rather than "X has challenged you"
            # when the challenger backed out before playing their own turn.
            "created_by_me": bool(active and active["challenger_id"] == user_id),
        })

    return result


def get_pending_challenges(user_id: str) -> dict:
    """Count and by-friend breakdown of challenges waiting on the user to play.
    Also returns completed_ids for the home-screen badge."""
    challengee_resp = challenges_table.query(
        IndexName="byChallengee",
        KeyConditionExpression="challengee_id = :uid",
        FilterExpression="#s = :open",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":uid": user_id, ":open": "open"},
    )

    by_friend: dict[str, int] = {}
    for item in challengee_resp.get("Items", []):
        if item.get("challengee_result") is None:
            fid = item["challenger_id"]
            by_friend[fid] = by_friend.get(fid, 0) + 1

    # Collect completed challenge IDs from FriendshipsTable last_ch_{game}_id fields
    completed_ids: list[str] = []
    friends_resp = friendships_table.query(
        KeyConditionExpression="user_id = :uid",
        ExpressionAttributeValues={":uid": user_id},
        ProjectionExpression="last_ch_boggle_id, last_ch_numbers_id, last_ch_routes_id",
    )
    for item in friends_resp.get("Items", []):
        for attr in ("last_ch_boggle_id", "last_ch_numbers_id", "last_ch_routes_id"):
            val = item.get(attr)
            if val:
                completed_ids.append(val)

    return {"count": sum(by_friend.values()), "by_friend": by_friend, "completed_ids": completed_ids}


def get_challenge_result(challenge_id: str, target_user_id: str, requesting_user_id: str) -> dict:
    """Return ScoreDetail-compatible dict for a user's challenge result."""
    challenge = get_challenge(challenge_id)
    if challenge is None:
        raise ChallengeNotFoundError(challenge_id)

    participants = {challenge["challenger_id"], challenge["challengee_id"]}
    if requesting_user_id not in participants:
        raise NotAParticipantError(requesting_user_id)
    if target_user_id not in participants:
        raise NotAParticipantError(target_user_id)

    result = (
        challenge.get("challenger_result")
        if target_user_id == challenge["challenger_id"]
        else challenge.get("challengee_result")
    )
    if result is None:
        raise PlayNotFoundError(target_user_id)
    if target_user_id != requesting_user_id:
        # No peeking at your opponent's words/answer before you've played yourself.
        own = (
            challenge.get("challenger_result")
            if requesting_user_id == challenge["challenger_id"]
            else challenge.get("challengee_result")
        )
        if own is None:
            raise NotYetPlayedError(requesting_user_id)

    game = challenge["game"]
    puzzle_data = challenge["puzzle_data"]
    user = get_user(target_user_id)
    other_id = challenge["challengee_id"] if target_user_id == challenge["challenger_id"] else challenge["challenger_id"]
    other_user = get_user(other_id)

    detail = {
        "puzzle_id": challenge_id,
        "user_id": target_user_id,
        "display_name": user["display_name"] if user else "Unknown",
        "avatar_id": user.get("avatar_id") if user else None,
        "avatar_color_id": user.get("avatar_color_id") if user else None,
        "avatar_icon_color": user.get("avatar_icon_color") if user else None,
        "game": game,
        "rank_today": 0,
        "rank_today_is_tied": False,
        "locked": False,
        "seed": challenge.get("seed"),
        "opponent_user_id": other_id,
        "opponent_name": other_user["display_name"] if other_user else None,
        "opponent_avatar_id": other_user.get("avatar_id") if other_user else None,
        "opponent_avatar_color_id": other_user.get("avatar_color_id") if other_user else None,
        "opponent_avatar_icon_color": other_user.get("avatar_icon_color") if other_user else None,
    }
    other_result = (
        challenge.get("challengee_result")
        if target_user_id == challenge["challenger_id"]
        else challenge.get("challenger_result")
    )
    if other_result is not None:
        detail["outcome"] = challenge_outcome(game, result, other_result)
        detail["win_streak"], detail["best_win_streak"] = _win_streaks(target_user_id, other_id, game)

    if game == "boggle":
        detail.update({
            "score": result.get("score"),
            "valid_words": result.get("valid_words"),
            "board": puzzle_data.get("board"),
        })
    elif game == "numbers":
        nums = puzzle_data.get("numbers")
        tgt = puzzle_data.get("target")
        sol = None
        sol_value = None
        if nums and tgt is not None:
            from app.services.numbers_game import best_possible_solution
            sol_value, sol = best_possible_solution(nums, tgt)
        detail.update({
            "numbers": nums,
            "target": tgt,
            "result_value": result.get("result_value"),
            "distance": result.get("distance"),
            "duration_seconds": result.get("duration_seconds"),
            "steps": result.get("steps"),
            "solution_steps": sol,
            "solution_value": sol_value,
        })
    elif game == "routes":
        detail.update({
            "duration_seconds": result.get("duration_seconds"),
            "grid_size": puzzle_data.get("grid_size"),
        })

    return detail


def backfill_challenge_records() -> dict:
    """Scan all completed challenges and write correct W/D/L and win streaks to FriendshipsTable.
    Idempotent — overwrites existing counters. Run once after deploy."""
    items: list[dict] = []
    scan_kwargs: dict = {
        "FilterExpression": "#s = :completed",
        "ExpressionAttributeNames": {"#s": "status"},
        "ExpressionAttributeValues": {":completed": "completed"},
    }
    while True:
        resp = challenges_table.scan(**scan_kwargs)
        items.extend(resp.get("Items", []))
        last = resp.get("LastEvaluatedKey")
        if not last:
            break
        scan_kwargs["ExclusiveStartKey"] = last

    # Replay in the order challenges finished (the later of the two submissions), so
    # win streaks come out as they would have live. Accumulate per (user, friend, game)
    # as [wins, losses, draws, win_streak, best_win_streak].
    def _completed_at(c: dict) -> str:
        return max(c["challenger_result"].get("submitted_at", ""), c["challengee_result"].get("submitted_at", ""))

    complete = [c for c in items if c.get("challenger_result") is not None and c.get("challengee_result") is not None]
    records: dict[tuple, list[int]] = {}
    for c in sorted(complete, key=_completed_at):
        chid = c["challenger_id"]
        cgid = c["challengee_id"]
        game = c["game"]
        for user_id, friend_id, mine, theirs in [
            (chid, cgid, c["challenger_result"], c["challengee_result"]),
            (cgid, chid, c["challengee_result"], c["challenger_result"]),
        ]:
            rec = records.setdefault((user_id, friend_id, game), [0, 0, 0, 0, 0])
            result = challenge_outcome(game, mine, theirs)
            if result == "win":
                rec[0] += 1
                rec[3] += 1
                rec[4] = max(rec[4], rec[3])
            elif result == "loss":
                rec[1] += 1
                rec[3] = 0
            else:
                rec[2] += 1

    # Group by (user_id, friend_id) and write with SET (overwrites)
    from collections import defaultdict
    friendship_updates: dict[tuple, dict] = defaultdict(dict)
    for (user_id, friend_id, game), counts in records.items():
        friendship_updates[(user_id, friend_id)][game] = counts

    updated = 0
    skipped = 0
    for (user_id, friend_id), games in friendship_updates.items():
        set_parts = []
        values: dict = {}
        for game, (w, l, d, ws, wsb) in games.items():
            set_parts += [
                f"ch_{game}_w = :w_{game}", f"ch_{game}_l = :l_{game}",
                f"ch_{game}_d = :d_{game}", f"ch_{game}_ws = :ws_{game}",
                f"ch_{game}_wsb = :wsb_{game}",
            ]
            values[f":wsb_{game}"] = wsb
            values[f":w_{game}"] = w
            values[f":l_{game}"] = l
            values[f":d_{game}"] = d
            values[f":ws_{game}"] = ws
        try:
            friendships_table.update_item(
                Key={"user_id": user_id, "friend_id": friend_id},
                UpdateExpression="SET " + ", ".join(set_parts),
                ExpressionAttributeValues=values,
                # Only update existing friendships: an upsert would quietly re-friend a
                # pair who have since unfriended (or one whose account is gone).
                ConditionExpression="attribute_exists(user_id)",
            )
            updated += 1
        except friendships_table.meta.client.exceptions.ConditionalCheckFailedException:
            skipped += 1
        except Exception:
            logger.exception("backfill failed for (%s, %s)", user_id, friend_id)

    return {
        "challenges_scanned": len(items),
        "friendship_records_updated": updated,
        "skipped_no_longer_friends": skipped,
    }
