# Project 5 — Mixtape Bug Hunt — Submission

Branch: `bugfix/mixtape` · Bugs fixed: **5 of 5** (+ regression tests)

---

## AI Usage

I used an AI coding assistant (Claude) primarily for **codebase navigation and code
explanation**, and verified every diagnosis by reading the code and running it myself.

- **Orientation.** I asked the AI to summarize each `services/` file's responsibility and
  to trace the route → service call chains (e.g. "how does rating a song flow from the HTTP
  endpoint to the database"). This produced the codebase map below faster than reading cold.
- **Targeted questions during investigation.** For Issue #1 I confirmed the difference
  between `datetime.weekday()` (Mon=0 … Sun=6) and `isoweekday()` (Mon=1 … Sun=7) rather than
  trusting memory. For Issue #4 I asked it to diff the two similar code paths (`add_to_playlist`
  vs `rate_song`) so I could see exactly which step was missing.
- **Where I had to verify / override the AI.** Issue #3 is the clearest example. The AI
  (and the issue report) said the `outerjoin(song_tags)` would make a 3-tag song appear 3
  times. When I ran the actual service code, the test **passed** — SQLAlchemy's legacy
  `Query.all()` de-duplicates entity rows by primary-key identity, masking the duplication.
  I confirmed this by running the raw `select()` (3 rows) vs the legacy `Query` (1 row). So
  the AI's *root cause* (the pointless join) was correct, but its claim that the bug always
  reproduces through this code path was wrong for this SQLAlchemy version. I documented the
  real behavior instead of the AI's assumption.

The workflow throughout was: **read the code → form a hypothesis → run it with controlled
inputs (pytest + one-off scripts) → fix → re-run.**

---

## Codebase Map

Mixtape is a Flask app using the **application-factory** pattern (`create_app` in
[app.py](app.py)) with Flask-SQLAlchemy. Every HTTP route is a thin wrapper that parses
input, delegates to a service function, and formats the JSON response — **all business logic
lives in `services/`**. This is the single most important pattern: if an endpoint misbehaves,
the bug is almost always in the service it calls, not the route.

### Main files and their roles

| File | Responsibility |
|------|----------------|
| [app.py](app.py) | App factory + `db` object. Registers 4 blueprints under `/songs`, `/playlists`, `/users`, `/feed`. Must be started via `FLASK_APP=app:create_app flask run` (running `app.py` directly double-imports SQLAlchemy). |
| [models.py](models.py) | 7 SQLAlchemy models + 3 association tables. Entities: `User`, `Tag`, `Song`, `ListeningEvent`, `Rating`, `Playlist`, `Notification`. Association tables: `friendships` (symmetric self-join on User), `song_tags` (Song↔Tag many-to-many), `playlist_entries` (Playlist↔Song, **with `position`, `added_by`, `added_at` columns** — songs have an explicit order, not just insertion order). Ratings live in their own `Rating` table with a `UniqueConstraint(user_id, song_id)`, so one user has at most one rating per song. |
| [routes/songs.py](routes/songs.py) | `GET /songs/search`, `GET /songs/<id>`, `POST /songs/<id>/rate`, `POST /songs/<id>/listen`. |
| [routes/playlists.py](routes/playlists.py) | Create playlist, get metadata, `GET /playlists/<id>/songs`, `POST /playlists/<id>/songs`. |
| [routes/users.py](routes/users.py) | User profile, `GET /users/<id>/streak`, `GET /users/<id>/notifications`, mark-as-read. |
| [routes/feed.py](routes/feed.py) | `GET /feed/<id>/listening-now`, `GET /feed/<id>/activity`. |
| [services/streak_service.py](services/streak_service.py) | Records listening events and updates each user's consecutive-day streak. |
| [services/feed_service.py](services/feed_service.py) | "Friends Listening Now" (recency-filtered) and the general activity feed (last N, unfiltered). |
| [services/search_service.py](services/search_service.py) | Case-insensitive title/artist search. |
| [services/notification_service.py](services/notification_service.py) | Creates notifications when friends interact with a user's shared songs; adding to playlist, rating; plus notification retrieval / mark-read. |
| [services/playlist_service.py](services/playlist_service.py) | Playlist creation and ordered song retrieval. |
| [seed_data.py](seed_data.py) | Drops + recreates the DB with 5 users, friendships, 13 songs (0 / 1 / 3-tag), 3 playlists, and listening events (recent + old). |

### Data flow trace — "a user rates a shared song and the sharer gets notified"

1. Client sends `POST /songs/<song_id>/rate` with JSON `{user_id, score}`.
2. [routes/songs.py](routes/songs.py) `rate()` parses the body and calls
   `notification_service.rate_song(user_id, song_id, int(score))`.
3. [services/notification_service.py](services/notification_service.py) `rate_song()`
   validates the score (1–5), loads the `Song` and rater, then **upserts** a `Rating`
   (updates the existing row if the `(user_id, song_id)` pair already exists, otherwise
   inserts). It commits.
4. It then calls `create_notification(...)` targeting `song.shared_by` (the original sharer),
   which inserts a `Notification` row and commits.
5. The sharer later reads it via `GET /users/<id>/notifications` →
   `notification_service.get_notifications()`.

The parallel path for **adding a song to a playlist** (`add_to_playlist`) follows the exact
same shape — mutate data, then `create_notification(song.shared_by, ...)` — which is the key
comparison for Issue #4.

### Patterns I noticed

- **Route → service delegation** everywhere; routes never touch the DB directly except the
  trivial `get_user` lookup.
- **UTC-aware datetimes** are stored via `datetime.now(timezone.utc)`, but old rows may be
  naive; `streak_service` defensively re-attaches `tzinfo`.
- **Notifications are always addressed to `song.shared_by`** and suppressed when the actor is
  the sharer themselves — this suppression pattern is worth matching in any new notification.

---

## Root Cause Analysis

### Issue #1 — My listening streak keeps resetting (Sunday only)

- **How I reproduced it.** The existing `test_streak_increments_on_sunday` in
  [tests/test_streaks.py](tests/test_streaks.py) failed (`assert 1 == 2`): a Saturday listen
  then a Sunday listen reset the streak to 1 instead of incrementing to 2. I also confirmed by
  reading `update_listening_streak`: consecutive days on any other weekday incremented fine.
- **How I found the root cause.** Route `GET /users/<id>/streak` → `get_streak`, but streaks
  are *written* in `record_listening_event` → `update_listening_streak`. Reading that function,
  the increment branch stood out: `elif days_since_last == 1 and today.weekday() != 6:`. The
  extra `and today.weekday() != 6` clause had no business being in a "did they listen yesterday"
  check. That was the moment it clicked.
- **The root cause.** `datetime.weekday()` returns **6 for Sunday**. The increment branch
  required `today.weekday() != 6`, so any streak update whose *current* day was a Sunday failed
  the condition and fell through to the `else: user.listening_streak = 1` reset — even though the
  user had listened the day before. The streak was thrown away every Sunday.
- **My fix and side-effect check.** Removed the spurious weekday clause so the branch is just
  `elif days_since_last == 1:` — the streak increments whenever the previous listen was exactly
  one calendar day ago, regardless of weekday. I re-ran all of `test_streaks.py`: the new-user,
  same-day (no double count), consecutive-day, and skipped-day-reset tests all still pass, so the
  same-day and >1-day branches are unaffected.

### Issue #2 — Friends Listening Now shows people from yesterday

- **How I reproduced it.** Wrote a small script seeding a friend whose only listen was
  yesterday at 23:00, then called `get_friends_listening_now` "this morning": the friend still
  appeared. (Verification script confirms count 0 after the fix, and 1 once a same-day listen is
  added.)
- **How I found the root cause.** `GET /feed/<id>/listening-now` → `get_friends_listening_now`.
  The filter used `cutoff = datetime.now(utc) - RECENT_THRESHOLD` with `RECENT_THRESHOLD = 24h`.
- **The root cause.** The feed used a **rolling 24-hour window** instead of the **current
  calendar day**. At 9am, a 24-hour cutoff reaches back to 9am *yesterday*, so a listen from
  11pm last night is still inside the window and shows as "listening now." The behavior the users
  expect is "listened today," which is a day boundary, not a fixed duration.
- **My fix and side-effect check.** Replaced the rolling window with a cutoff at the start of the
  current UTC day: `cutoff = now.replace(hour=0, minute=0, second=0, microsecond=0)`, and removed
  the now-unused `RECENT_THRESHOLD`/`timedelta` import. Verified both sides of the boundary
  (yesterday-23:00 excluded, today-01:00 included). `get_activity_feed` in the same file is
  deliberately unfiltered by recency and does not use the cutoff, so it's unaffected.

### Issue #3 — The same song shows up two or three times in search

- **How I reproduced it.** The intended repro is a 3-tag song (e.g. "Crown Heights Anthem")
  appearing 3×. Running the seed data through the raw SQL the service builds returns **3 rows**
  for that song. (See the AI-usage note: the legacy `Query.all()` masks this to 1 in the current
  code, but the join is unambiguously the cause.)
- **How I found the root cause.** `GET /songs/search` → `search_songs`. The query did
  `.outerjoin(song_tags, Song.id == song_tags.c.song_id)` and then selected `Song`. I confirmed
  the duplication level directly: raw `select(Song.id).outerjoin(song_tags)...` → 3 rows; the
  legacy `db.session.query(Song)...all()` → 1 row (SQLAlchemy uniquing).
- **The root cause.** The `outerjoin(song_tags)` produces **one result row per (song, tag)
  pair**. A song with 3 tags matches on 3 joined rows; a song with 1 tag on 1; a song with 0 tags
  on 1 (outer join). The join is completely unnecessary — the search filters only on `title`/
  `artist`, and tags are loaded separately by the `Song.tags` relationship inside `to_dict()`.
  The number of duplicates exactly equals the tag count, which matches the report ("some songs
  once, others two or three times").
- **My fix and side-effect check.** Removed the `outerjoin(song_tags)` entirely (and the now-
  unused `Tag`/`song_tags` imports). Search now selects distinct songs. All of
  [tests/test_search.py](tests/test_search.py) pass, including the 0-, 1-, and 3-tag no-duplicate
  cases and the empty-result case; `to_dict()` still emits the correct `tags` list because tags
  are fetched via the relationship, not the removed join.

### Issue #4 — Rating a song creates no notification

- **How I reproduced it.** Wrote `tests/test_notifications.py`: have a friend rate a song shared
  by another user, then read the sharer's notifications. Before the fix, zero `song_rated`
  notifications exist even though the `Rating` row is saved.
- **How I found the root cause.** `POST /songs/<id>/rate` → `rate_song`. Comparing it line-by-
  line with the *working* `add_to_playlist` in the same file: `add_to_playlist` mutates data and
  then calls `create_notification(user_id=song.shared_by, ...)`. `rate_song` performed the rating
  upsert and committed but **never called `create_notification` at all**.
- **The root cause.** This is an architectural omission, not a typo: the rating path was simply
  missing the notification step that every other "friend interacted with your song" path has. The
  rating persisted, so the song showed the new score, but no `Notification` row was ever inserted.
- **My fix and side-effect check.** After the commit that saves the rating, added a
  `create_notification(user_id=song.shared_by, notification_type="song_rated", body=...)` call,
  guarded by `if song.shared_by != user_id` so users rating their own shared song aren't notified
  — matching the suppression used by `add_to_playlist`. Added two regression tests (sharer gets
  exactly one `song_rated` notification; self-rating produces none). Existing playlist-add
  notifications and the rating upsert/uniqueness behavior are untouched.

### Issue #5 — The last song in a playlist never shows up

- **How I reproduced it.** The existing `test_playlist_returns_all_songs` failed: a 5-song
  playlist returned 4, and `test_playlist_returns_songs_in_order` failed because "Track 5" was
  missing from the end.
- **How I found the root cause.** `GET /playlists/<id>/songs` → `get_playlist_songs`. The query
  correctly orders songs by `playlist_entries.position`, but the return statement was
  `return [song.to_dict() for song in songs[:-1]]`.
- **The root cause.** The `[:-1]` slice drops the **last element** of the ordered list — i.e. the
  song with the highest `position`, which is always the most recently added one. This exactly
  explains the report: the newest song is hidden, and adding another song pushes the previous
  "missing" song into a non-last position (so it reappears) while the brand-new one becomes the
  last and is hidden instead.
- **My fix and side-effect check.** Changed the slice to `for song in songs`, returning the full
  ordered list. All of [tests/test_playlists.py](tests/test_playlists.py) pass, including
  all-songs, correct order, and the empty-playlist case (`[]` with no error — the old `[:-1]` on
  an empty list happened to also return `[]`, so that edge case is preserved).

---

## Test Results

`pytest tests/` — **15 passed** (was 3 failed / 10 passed before fixes; +2 new notification
regression tests).

## Git Log

Run on the `bugfix/mixtape` branch — one commit per fix:

```
$ git log --oneline
<see screenshot: git-log.png>
```
