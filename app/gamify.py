"""Writing goals, streaks, XP, levels, achievements and sprints.

All of it is worked out from the day-by-day word history Scriptorium keeps in
meta/scriptorium.json, so nothing here touches the novelWriter files.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

LEVELS = ["Scribbler", "Doodler", "Note-taker", "Apprentice", "Journeyman", "Wordsmith",
          "Storyteller", "Chronicler", "Novelist", "Master Scribe", "Laureate", "Legend"]

XP_PER_WORD = 1
XP_DAILY = 100
XP_WEEKLY = 300
XP_MONTHLY = 1000
XP_SPRINT = 50


def level_for(xp: int) -> dict:
    # level n starts at 1,000 * (n - 1)^2 XP: 0, 1k, 4k, 9k, 16k, 25k, 36k, 49k, 64k, 81k, 100k, 121k...
    # so a finished 100,000-word novel lands around level 11-12.
    n = int(math.sqrt(max(0, xp) / 1000)) + 1
    start, nxt = 1000 * (n - 1) ** 2, 1000 * n ** 2
    title = LEVELS[min(n - 1, len(LEVELS) - 1)]
    return {"level": n, "title": title, "xp": xp, "levelStart": start, "nextLevel": nxt,
            "progress": round((xp - start) / (nxt - start) * 100)}


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def daily_words(history: dict) -> dict[date, int]:
    return {date.fromisoformat(k): max(0, v["end"] - v["start"] - v.get("excluded", 0)) for k, v in history.items()}


ACHIEVEMENTS = [
    # id, name, description, icon
    ("first", "First Words", "Write on your first day", "✒️"),
    ("day500", "Warming Up", "Write 500 words in a day", "🔥"),
    ("day1000", "Thousand Club", "Write 1,000 words in a day", "📜"),
    ("day2500", "On a Roll", "Write 2,500 words in a day", "🚀"),
    ("day5000", "Marathon Day", "Write 5,000 words in a day", "🏃"),
    ("streak3", "Hat-trick", "Write 3 days in a row", "3️⃣"),
    ("streak7", "Week Warrior", "Write 7 days in a row", "📅"),
    ("streak30", "Habit Formed", "Write 30 days in a row", "🧱"),
    ("streak100", "Unstoppable", "Write 100 days in a row", "💯"),
    ("dailygoal", "Goal Getter", "Hit your daily goal", "🎯"),
    ("dailygoal10", "Reliable", "Hit your daily goal 10 times", "🎖️"),
    ("weekgoal", "Strong Week", "Hit your weekly goal", "🗓️"),
    ("monthgoal", "Big Month", "Hit your monthly goal", "🌕"),
    ("total10k", "10k", "Reach 10,000 words in the novel", "🥉"),
    ("total25k", "Quarter Way", "Reach 25,000 words", "🥈"),
    ("total50k", "Halfway House", "Reach 50,000 words", "🥇"),
    ("total75k", "Home Straight", "Reach 75,000 words", "🏁"),
    ("total100k", "The Whole Book", "Reach 100,000 words", "🏆"),
    ("sprint1", "Sprinter", "Finish a writing sprint", "⏱️"),
    ("sprint10", "Interval Training", "Finish 10 sprints", "⚡"),
    ("sprintwin", "Beat the Clock", "Hit your word goal in a sprint", "🏅"),
    ("chapter", "Chapter Done", "Reach the word target for a chapter", "📗"),
    ("chapters5", "Five Down", "Reach the target for 5 chapters", "📚"),
]


def compute(side: dict, total_words: int, targets: dict, chapters_done: int) -> dict:
    hist = side.get("history", {})
    sprints = side.get("sprints", [])
    words = daily_words(hist)
    today = date.today()
    dg, wg, mg = targets.get("daily") or 0, targets.get("weekly") or 0, targets.get("monthly") or 0

    # ---- current periods
    week_start, month_start = _week_start(today), today.replace(day=1)
    wk = sum(w for d, w in words.items() if week_start <= d <= today)
    mo = sum(w for d, w in words.items() if month_start <= d <= today)
    td = words.get(today, 0)

    # ---- streaks: a day counts if you met the daily goal (or wrote anything, with no goal set)
    def counts(d):
        w = words.get(d, 0)
        return w >= dg if dg else w > 0
    streak, d = 0, today
    if not counts(today):
        d = today - timedelta(days=1)  # today isn't over yet
    while counts(d):
        streak += 1
        d -= timedelta(days=1)
    best_streak = run = 0
    if words:
        d, end = min(words), today
        while d <= end:
            run = run + 1 if counts(d) else 0
            best_streak = max(best_streak, run)
            d += timedelta(days=1)

    # ---- XP and achievements, replayed day by day so each has a date
    xp = 0
    earned: dict[str, str] = {}

    def earn(aid, when):
        earned.setdefault(aid, when.isoformat() if isinstance(when, date) else when)

    run = goal_days = 0
    weeks_hit, months_hit = set(), set()
    if words:
        d = min(words)
        while d <= today:
            w = words.get(d, 0)
            xp += w * XP_PER_WORD
            if w > 0:
                earn("first", d)
            for n, aid in ((500, "day500"), (1000, "day1000"), (2500, "day2500"), (5000, "day5000")):
                if w >= n:
                    earn(aid, d)
            if dg and w >= dg:
                xp += XP_DAILY
                goal_days += 1
                earn("dailygoal", d)
                if goal_days >= 10:
                    earn("dailygoal10", d)
            run = run + 1 if counts(d) else 0
            for n in (3, 7, 30, 100):
                if run >= n:
                    earn(f"streak{n}", d)
            ws = _week_start(d)
            if wg and ws not in weeks_hit and sum(v for k, v in words.items() if ws <= k <= d) >= wg:
                weeks_hit.add(ws); xp += XP_WEEKLY; earn("weekgoal", d)
            ms = d.replace(day=1)
            if mg and ms not in months_hit and sum(v for k, v in words.items() if ms <= k <= d) >= mg:
                months_hit.add(ms); xp += XP_MONTHLY; earn("monthgoal", d)
            if d.isoformat() in hist:
                # the book's size, counted from the last reset (pasted words before it don't count)
                end_total = hist[d.isoformat()]["end"] - side.get("baseline", {}).get("words", 0)
                for n, aid in ((10000, "total10k"), (25000, "total25k"), (50000, "total50k"),
                               (75000, "total75k"), (100000, "total100k")):
                    if end_total >= n:
                        earn(aid, d)
            d += timedelta(days=1)

    done = [s for s in sprints if s.get("finished")]
    xp += XP_SPRINT * len(done)
    if done:
        earn("sprint1", done[0]["finished"][:10])
    if len(done) >= 10:
        earn("sprint10", done[9]["finished"][:10])
    wins = [s for s in done if s.get("goal") and s.get("words", 0) >= s["goal"]]
    if wins:
        earn("sprintwin", wins[0]["finished"][:10])
    if chapters_done >= 1:
        earn("chapter", side.get("chapterDates", {}).get("1", today.isoformat()))
    if chapters_done >= 5:
        earn("chapters5", side.get("chapterDates", {}).get("5", today.isoformat()))

    ach = [{"id": a, "name": n, "description": desc, "icon": ic, "earned": earned.get(a)}
           for a, n, desc, ic in ACHIEVEMENTS]

    # ---- heatmap: last 26 weeks, Monday-first
    start = _week_start(today) - timedelta(weeks=25)
    heat = [{"date": (start + timedelta(days=i)).isoformat(),
             "words": words.get(start + timedelta(days=i), 0)}
            for i in range((today - start).days + 1)]
    best_day = max(words.items(), key=lambda kv: kv[1], default=(None, 0))

    # ---- nudge: one line that pushes you on
    nudge = ""
    if dg and td < dg:
        nudge = f"{dg - td:,} more words to hit today's goal" + (f" and keep your {streak}-day streak" if streak else "") + "."
    elif dg and td >= dg:
        nudge = "Daily goal done. Anything else is a bonus."
    elif not td:
        nudge = "Nothing yet today. Even 100 words keeps the habit going."
    if wg and wk < wg:
        left_days = 7 - today.weekday()
        nudge += f" Week: {wg - wk:,} to go, about {math.ceil((wg - wk) / left_days):,} a day."

    return {
        "today": td, "week": wk, "month": mo, "total": total_words,
        "targets": {"daily": dg, "weekly": wg, "monthly": mg},
        "streak": streak, "bestStreak": best_streak,
        "bestDay": {"date": best_day[0].isoformat() if best_day[0] else None, "words": best_day[1]},
        "level": level_for(xp), "achievements": ach,
        "earnedCount": len(earned), "heatmap": heat,
        "sprints": list(reversed(done[-10:])), "activeSprint": side.get("activeSprint"),
        "nudge": nudge.strip(),
    }
