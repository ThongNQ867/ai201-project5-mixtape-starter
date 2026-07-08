"""
tests/test_notifications.py — Mixtape

Regression tests for notification creation.

test_rating_a_song_notifies_the_sharer would have caught Issue #4: rating a
shared song must notify the song's original sharer, exactly like adding it to
a playlist does.
"""

import pytest
from app import create_app, db
from models import User, Song, Notification
from services.notification_service import rate_song, get_notifications


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def sharer_and_rater(app):
    with app.app_context():
        sharer = User(username="aaliya", email="aaliya@example.com")
        rater = User(username="kenji", email="kenji@example.com")
        db.session.add_all([sharer, rater])
        db.session.flush()

        song = Song(title="Neon City", artist="Static Era", shared_by=sharer.id)
        db.session.add(song)
        db.session.commit()
        yield {"sharer": sharer, "rater": rater, "song": song}


def test_rating_a_song_notifies_the_sharer(app, sharer_and_rater):
    """Rating a shared song creates a 'song_rated' notification for the sharer."""
    with app.app_context():
        sharer = sharer_and_rater["sharer"]
        rater = sharer_and_rater["rater"]
        song = sharer_and_rater["song"]

        rate_song(rater.id, song.id, 5)

        notifs = get_notifications(sharer.id)
        rating_notifs = [n for n in notifs if n["type"] == "song_rated"]
        assert len(rating_notifs) == 1  # Bug #4 caused this to be 0
        assert "kenji" in rating_notifs[0]["body"]
        assert "Neon City" in rating_notifs[0]["body"]


def test_rating_your_own_song_creates_no_notification(app, sharer_and_rater):
    """A user rating their own shared song should not notify themselves."""
    with app.app_context():
        sharer = sharer_and_rater["sharer"]
        song = sharer_and_rater["song"]

        rate_song(sharer.id, song.id, 4)

        notifs = get_notifications(sharer.id)
        assert notifs == []
