import hmac
import os
import re
import secrets
from datetime import date, timedelta
from urllib.parse import urlsplit

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import (
    LoginManager,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from database import User, db
from models.task import Task

PRIORITIES = ("Low", "Medium", "High")
STATUSES = ("Pending", "In Progress", "Completed")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

login_manager = LoginManager()
login_manager.login_view = "login"
login_manager.login_message_category = "warning"


@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


def _safe_redirect_target(target):
    if not target:
        return False
    parts = urlsplit(target)
    return (
        not parts.scheme
        and not parts.netloc
        and target.startswith("/")
        and not target.startswith("//")
        and not target.startswith("/\\")
    )


def create_app(test_config=None):
    app = Flask(__name__)
    base_dir = os.path.abspath(os.path.dirname(__file__))
    database_dir = os.path.join(base_dir, "database")
    os.makedirs(database_dir, exist_ok=True)
    database_path = os.path.join(database_dir, "tasks.db")

    app.config.from_mapping(
        SECRET_KEY=os.environ.get("TASK_MANAGEMENT_SECRET_KEY")
        or secrets.token_hex(32),
        SQLALCHEMY_DATABASE_URI="sqlite:///" + database_path.replace("\\", "/"),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config:
        app.config.update(test_config)

    db.init_app(app)
    login_manager.init_app(app)

    @app.context_processor
    def inject_template_helpers():
        def csrf_token():
            token = session.get("_csrf_token")
            if token is None:
                token = secrets.token_urlsafe(32)
                session["_csrf_token"] = token
            return token

        return {"csrf_token": csrf_token}

    @app.before_request
    def protect_post_requests():
        if request.method == "POST":
            expected_token = session.get("_csrf_token", "")
            submitted_token = request.form.get("_csrf_token", "")
            if not expected_token or not submitted_token or not hmac.compare_digest(
                expected_token, submitted_token
            ):
                abort(400, description="Invalid form submission. Please try again.")

    @app.route("/")
    def home():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        return render_template("index.html")

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")

            if not username or len(username) > 100:
                flash("Enter a name between 1 and 100 characters.", "danger")
            elif len(email) > 120 or not EMAIL_PATTERN.fullmatch(email):
                flash("Enter a valid email address.", "danger")
            elif len(password) < 6 or len(password) > 128:
                flash("Password must contain between 6 and 128 characters.", "danger")
            elif User.query.filter_by(email=email).first():
                flash("That email address is already registered.", "danger")
            else:
                user = User(
                    username=username,
                    email=email,
                    password=generate_password_hash(password),
                )
                db.session.add(user)
                try:
                    db.session.commit()
                except IntegrityError:
                    db.session.rollback()
                    flash("That email address is already registered.", "danger")
                else:
                    flash("Your account is ready. Please sign in.", "success")
                    return redirect(url_for("login"))

        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))

        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = User.query.filter_by(email=email).first()

            if user and check_password_hash(user.password, password):
                session.clear()
                login_user(user)
                target = request.args.get("next", "")
                if _safe_redirect_target(target):
                    return redirect(target)
                return redirect(url_for("dashboard"))

            flash("Email or password is incorrect.", "danger")

        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    @login_required
    def logout():
        logout_user()
        session.clear()
        flash("You have been signed out.", "success")
        return redirect(url_for("login"))

    @app.route("/dashboard")
    @login_required
    def dashboard():
        today = date.today()
        upcoming_limit = today + timedelta(days=7)
        search = request.args.get("q", "").strip()[:100]
        status_filter = request.args.get("status", "")
        priority_filter = request.args.get("priority", "")
        when_filter = request.args.get("when", "")
        sort_by = request.args.get("sort", "created")

        if status_filter not in STATUSES:
            status_filter = ""
        if priority_filter not in PRIORITIES:
            priority_filter = ""
        if when_filter not in ("today", "upcoming", "overdue"):
            when_filter = ""
        if sort_by not in ("created", "due_date"):
            sort_by = "created"

        user_tasks = Task.query.filter_by(user_id=current_user.id)
        query = user_tasks
        if search:
            query = query.filter(Task.title.ilike(f"%{search}%"))
        if status_filter:
            query = query.filter_by(status=status_filter)
        if priority_filter:
            query = query.filter_by(priority=priority_filter)
        if when_filter == "today":
            query = query.filter(
                Task.due_date == today, Task.status != "Completed"
            )
        elif when_filter == "upcoming":
            query = query.filter(
                Task.due_date > today,
                Task.due_date <= upcoming_limit,
                Task.status != "Completed",
            )
        elif when_filter == "overdue":
            query = query.filter(
                Task.due_date < today, Task.status != "Completed"
            )

        if sort_by == "due_date":
            query = query.order_by(
                Task.due_date.is_(None), Task.due_date.asc(), Task.created_at.desc()
            )
        else:
            query = query.order_by(Task.created_at.desc(), Task.id.desc())

        total = user_tasks.count()
        pending = user_tasks.filter_by(status="Pending").count()
        in_progress = user_tasks.filter_by(status="In Progress").count()
        completed = user_tasks.filter_by(status="Completed").count()
        progress = round((completed / total) * 100) if total else 0
        overdue_tasks = (
            user_tasks.filter(
                Task.due_date < today,
                Task.status != "Completed",
            )
            .order_by(Task.due_date.asc())
            .all()
        )
        today_count = user_tasks.filter(
            Task.due_date == today, Task.status != "Completed"
        ).count()
        upcoming_count = user_tasks.filter(
            Task.due_date > today,
            Task.due_date <= upcoming_limit,
            Task.status != "Completed",
        ).count()

        return render_template(
            "dashboard.html",
            tasks=query.all(),
            total=total,
            pending=pending,
            in_progress=in_progress,
            completed=completed,
            progress=progress,
            today=today,
            overdue_tasks=overdue_tasks,
            today_count=today_count,
            upcoming_count=upcoming_count,
            search=search,
            status_filter=status_filter,
            priority_filter=priority_filter,
            when_filter=when_filter,
            sort_by=sort_by,
        )

    @app.route("/add_task", methods=["GET", "POST"])
    @login_required
    def add_task():
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            priority = request.form.get("priority", "Medium")
            due_date_value = request.form.get("due_date", "").strip()

            if not title or len(title) > 200:
                flash("Enter a task title between 1 and 200 characters.", "danger")
            elif len(description) > 5000:
                flash("The description must be 5,000 characters or fewer.", "danger")
            elif priority not in PRIORITIES:
                flash("Choose a valid task priority.", "danger")
            else:
                try:
                    due_date = date.fromisoformat(due_date_value) if due_date_value else None
                except ValueError:
                    flash("Enter a valid due date.", "danger")
                else:
                    task = Task(
                        title=title,
                        description=description,
                        priority=priority,
                        due_date=due_date,
                        user_id=current_user.id,
                    )
                    db.session.add(task)
                    db.session.commit()
                    flash("Task created successfully.", "success")
                    return redirect(url_for("dashboard"))

        return render_template("add_task.html")

    @app.route("/edit_task/<int:task_id>", methods=["GET", "POST"])
    @login_required
    def edit_task(task_id):
        task = Task.query.filter_by(
            id=task_id, user_id=current_user.id
        ).first_or_404()

        if request.method == "POST":
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            priority = request.form.get("priority", "")
            status = request.form.get("status", "")
            due_date_value = request.form.get("due_date", "").strip()

            if not title or len(title) > 200:
                flash("Enter a task title between 1 and 200 characters.", "danger")
            elif len(description) > 5000:
                flash("The description must be 5,000 characters or fewer.", "danger")
            elif priority not in PRIORITIES or status not in STATUSES:
                flash("Choose a valid task priority and status.", "danger")
            else:
                try:
                    due_date = date.fromisoformat(due_date_value) if due_date_value else None
                except ValueError:
                    flash("Enter a valid due date.", "danger")
                else:
                    task.title = title
                    task.description = description
                    task.priority = priority
                    task.status = status
                    task.due_date = due_date
                    db.session.commit()
                    flash("Task updated successfully.", "success")
                    return redirect(url_for("dashboard"))

        return render_template("edit_task.html", task=task)

    @app.route("/delete_task/<int:task_id>", methods=["POST"])
    @login_required
    def delete_task(task_id):
        task = Task.query.filter_by(
            id=task_id, user_id=current_user.id
        ).first_or_404()
        db.session.delete(task)
        db.session.commit()
        flash("Task deleted successfully.", "success")
        return redirect(url_for("dashboard"))

    with app.app_context():
        db.create_all()

    return app


app = create_app()


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
