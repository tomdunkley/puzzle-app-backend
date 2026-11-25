from pydantic import BaseModel

from app.models.puzzles import NumbersStep


class ScoreSubmission(BaseModel):
    puzzle_id: str
    duration_seconds: int
    words: list[str] = []  # boggle
    result_value: int | None = None  # numbers
    steps: list[NumbersStep] = []  # numbers
    all_computed_values: list[int] = []  # numbers: every intermediate result, including abandoned branches


class ScoreSubmissionResult(BaseModel):
    score_id: str
    rank_today: int
    rank_today_is_tied: bool = False
    current_streak: int
    score: int | None = None  # boggle
    valid_words: list[str] | None = None  # boggle
    result_value: int | None = None  # numbers
    distance: int | None = None  # numbers
    steps: list[NumbersStep] | None = None  # numbers
    newly_unlocked: list[str] = []  # achievement IDs unlocked by this submission
    daily_best_score: int | None = None  # boggle: best score across all daily puzzles
    daily_best_word_count: int | None = None  # boggle
    daily_best_distance: int | None = None  # numbers: best (lowest) distance across all daily puzzles
    daily_best_result_value: int | None = None  # numbers
    daily_best_duration_seconds: int | None = None  # numbers: time taken for best score (relevant when distance==0)
    is_new_daily_best: bool = False
    streak_freeze_applied: bool = False
    streak_freeze_available: bool = False
    plays_until_freeze: int | None = None  # null when a freeze is already available
    solution: list[NumbersStep] | None = None  # numbers dailies: revealed once you've played


class LeaderboardEntry(BaseModel):
    rank: int
    is_tied: bool = False
    user_id: str
    display_name: str
    avatar_id: str | None = None
    avatar_color_id: str | None = None
    avatar_icon_color: str | None = None
    game: str = "boggle"
    score: int | None = None  # boggle
    word_count: int | None = None  # boggle
    result_value: int | None = None  # numbers
    distance: int | None = None  # numbers
    duration_seconds: int | None = None  # numbers


class Leaderboard(BaseModel):
    puzzle_id: str
    entries: list[LeaderboardEntry]


class ScoreDetail(BaseModel):
    puzzle_id: str
    user_id: str
    display_name: str
    avatar_id: str | None = None
    avatar_color_id: str | None = None
    avatar_icon_color: str | None = None
    game: str = "boggle"
    rank_today: int
    rank_today_is_tied: bool = False
    # True if the requester hasn't completed this puzzle themselves yet -- the board/
    # numbers/target/words/steps fields below are withheld (null) to avoid spoiling it,
    # while score/result_value/distance stay visible (already shown on the leaderboard).
    locked: bool = False
    # boggle
    score: int | None = None
    valid_words: list[str] | None = None
    board: list[str] | None = None
    # numbers
    numbers: list[int] | None = None
    target: int | None = None
    result_value: int | None = None
    distance: int | None = None
    duration_seconds: int | None = None
    steps: list[NumbersStep] | None = None
    solution_steps: list[NumbersStep] | None = None  # optimal solution for the numbers puzzle
    # What solution_steps reach: the target, or the closest possible value if the target
    # can't be made exactly (only older challenge rounds).
    solution_value: int | None = None
    # challenge results only
    seed: str | None = None
    grid_size: int | None = None  # routes
    opponent_user_id: str | None = None
    opponent_name: str | None = None
    opponent_avatar_id: str | None = None
    opponent_avatar_color_id: str | None = None
    opponent_avatar_icon_color: str | None = None
    # Challenges only, once both have played: "win" | "loss" | "draw" for this user.
    # Computed server-side so the app never has its own (possibly different) tie rules.
    outcome: str | None = None
    # Challenges only: this user's current/best win streak against the opponent in this game.
    win_streak: int | None = None
    best_win_streak: int | None = None
