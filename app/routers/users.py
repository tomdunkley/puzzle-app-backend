from fastapi import APIRouter, Body, Depends, HTTPException

from app.auth.dependency import get_current_user_id
from app.data.achievements import ACHIEVEMENTS
from app.models.users import (
    DailyBestScore,
    PublicUserProfile,
    TodayGameScore,
    UpdateProfileRequest,
    UserProfile,
)
from app.services.achievement_service import get_unlocked
from app.services.friend_service import get_friendship_status
from app.services.score_service import get_daily_best, get_today_score_for_user
from app.services.push_service import save_fcm_token
from app.services.stats_service import UserNotFoundError as StatsUserNotFoundError
from app.services.stats_service import get_user_stats
from app.services.user_service import DisplayNameTakenError
from app.services.user_service import (
    InvalidAvatarColorIdError,
    InvalidAvatarIdError,
    ProfanityError,
    delete_account,
    find_user_by_display_name_lower,
    get_user,
    is_developer,
    list_identity_providers,
    update_profile,
)

router = APIRouter()


def _to_profile(user: dict) -> UserProfile:
    providers = list_identity_providers(user["user_id"])
    return UserProfile(
        user_id=user["user_id"],
        display_name=user["display_name"],
        email=user.get("email"),
        avatar_id=user.get("avatar_id"),
        avatar_color_id=user.get("avatar_color_id"),
        avatar_icon_color=user.get("avatar_icon_color"),
        streaks=user.get("streaks", {}),
        email_verified=user.get("email_verified", False),
        has_password="password" in providers,
        has_google="google" in providers,
        visible_on_global_leaderboard=user.get("visible_on_global_leaderboard", True),
        is_developer=is_developer(user["user_id"]),
    )


@router.get("/users/me", response_model=UserProfile)
def get_my_profile(user_id: str = Depends(get_current_user_id)):
    user = get_user(user_id)
    if user is None:
        # 401, not 404: the app's token refresh then fails too (see /auth/refresh) and it
        # signs out, instead of stranding a deleted account on a "user not found" screen.
        raise HTTPException(status_code=401, detail="this account no longer exists")
    return _to_profile(user)


@router.get("/users/me/stats")
def get_my_stats(user_id: str = Depends(get_current_user_id)):
    return _stats_or_404(user_id)


@router.get("/users/{target_user_id}/stats")
def get_user_stats_endpoint(target_user_id: str, user_id: str = Depends(get_current_user_id)):
    return _stats_or_404(target_user_id)


def _stats_or_404(user_id: str) -> dict:
    try:
        return get_user_stats(user_id)
    except StatsUserNotFoundError:
        raise HTTPException(status_code=404, detail="user not found")


@router.patch("/users/me", response_model=UserProfile)
def update_my_profile(body: UpdateProfileRequest, user_id: str = Depends(get_current_user_id)):
    try:
        user = update_profile(
            user_id,
            display_name=body.display_name,
            avatar_id=body.avatar_id,
            avatar_color_id=body.avatar_color_id,
            avatar_icon_color=body.avatar_icon_color,
            visible_on_global_leaderboard=body.visible_on_global_leaderboard,
        )
    except ProfanityError as exc:
        raise HTTPException(status_code=400, detail="display name contains inappropriate language") from exc
    except DisplayNameTakenError as exc:
        raise HTTPException(status_code=409, detail="display name already taken") from exc
    except InvalidAvatarIdError as exc:
        raise HTTPException(status_code=400, detail="invalid avatar id") from exc
    except InvalidAvatarColorIdError as exc:
        raise HTTPException(status_code=400, detail="invalid avatar color id") from exc
    return _to_profile(user)


# Neither of these is a bare 204: Retrofit reports a 204 as a null body, which throws
# in the Android client's Unit-returning suspend calls (see unfriend in friends.py).
# For account deletion that left the user signed in to an account that was gone.
@router.post("/users/me/fcm-token")
def register_fcm_token(
    token: str = Body(..., embed=True),
    user_id: str = Depends(get_current_user_id),
):
    save_fcm_token(user_id, token)
    return {"status": "ok"}


@router.delete("/users/me")
def delete_my_account(user_id: str = Depends(get_current_user_id)):
    delete_account(user_id)
    return {"status": "ok"}


def _today_score(user_id: str, game: str) -> TodayGameScore | None:
    item = get_today_score_for_user(user_id, game)
    if item is None:
        return None
    # Use the score's own puzzle id: the puzzle "day" rolls over at 8am UK time, so
    # rebuilding it from the UTC date pointed at tomorrow's puzzle before 8am.
    puzzle_id = item["puzzle_id"]
    if game == "numbers":
        return TodayGameScore(
            game=game,
            result_value=item.get("result_value"),
            distance=item.get("distance"),
            duration_seconds=item.get("duration_seconds"),
            puzzle_id=puzzle_id,
        )
    if game == "routes":
        return TodayGameScore(
            game=game,
            duration_seconds=item.get("duration_seconds"),
            puzzle_id=puzzle_id,
        )
    return TodayGameScore(
        game=game,
        score=item.get("score"),
        word_count=len(item.get("valid_words") or []),
        puzzle_id=puzzle_id,
    )


def _daily_best_score(user_id: str, game: str) -> DailyBestScore | None:
    item = get_daily_best(user_id, game)
    if item is None:
        return None
    if game == "numbers":
        return DailyBestScore(
            game=game,
            result_value=item.get("result_value"),
            distance=item.get("distance"),
            duration_seconds=item.get("duration_seconds"),
            puzzle_id=item["puzzle_id"],
        )
    if game == "routes":
        return DailyBestScore(
            game=game,
            duration_seconds=item.get("duration_seconds"),
            puzzle_id=item["puzzle_id"],
        )
    return DailyBestScore(
        game=game,
        score=item.get("score"),
        word_count=len(item.get("valid_words") or []),
        puzzle_id=item["puzzle_id"],
    )


@router.get("/users/by-name/{name_slug}", response_model=PublicUserProfile)
def get_user_profile_by_name(name_slug: str, requesting_user_id: str = Depends(get_current_user_id)):
    user = find_user_by_display_name_lower(name_slug.lower())
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    user_id = user["user_id"]
    unlocked = get_unlocked(user_id)
    return PublicUserProfile(
        user_id=user_id,
        display_name=user["display_name"],
        avatar_id=user.get("avatar_id"),
        avatar_color_id=user.get("avatar_color_id"),
        avatar_icon_color=user.get("avatar_icon_color"),
        friendship_status=get_friendship_status(requesting_user_id, user_id),
        today_boggle=_today_score(user_id, "boggle"),
        today_numbers=_today_score(user_id, "numbers"),
        today_routes=_today_score(user_id, "routes"),
        boggle_daily_best=_daily_best_score(user_id, "boggle"),
        numbers_daily_best=_daily_best_score(user_id, "numbers"),
        routes_daily_best=_daily_best_score(user_id, "routes"),
        trophy_count=len(unlocked),
        total_trophies=len(ACHIEVEMENTS),
    )


@router.get("/users/{user_id}/profile", response_model=PublicUserProfile)
def get_user_profile(user_id: str, requesting_user_id: str = Depends(get_current_user_id)):
    user = get_user(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    unlocked = get_unlocked(user_id)
    return PublicUserProfile(
        user_id=user_id,
        display_name=user["display_name"],
        avatar_id=user.get("avatar_id"),
        avatar_color_id=user.get("avatar_color_id"),
        avatar_icon_color=user.get("avatar_icon_color"),
        friendship_status=get_friendship_status(requesting_user_id, user_id),
        today_boggle=_today_score(user_id, "boggle"),
        today_numbers=_today_score(user_id, "numbers"),
        today_routes=_today_score(user_id, "routes"),
        boggle_daily_best=_daily_best_score(user_id, "boggle"),
        numbers_daily_best=_daily_best_score(user_id, "numbers"),
        routes_daily_best=_daily_best_score(user_id, "routes"),
        trophy_count=len(unlocked),
        total_trophies=len(ACHIEVEMENTS),
    )
