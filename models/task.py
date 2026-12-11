from datetime import datetime, timezone

from database import db


def utcnow_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Task(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    priority = db.Column(db.String(20), default="Medium")
    status = db.Column(db.String(30), default="Pending")
    due_date = db.Column(db.Date)
    created_at = db.Column(db.DateTime, default=utcnow_naive)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)

    user = db.relationship("User", back_populates="tasks")
