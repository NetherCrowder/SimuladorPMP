import json
import html
import math
import os
import random
import re
import secrets
import tempfile
import threading
import time
import xml.etree.ElementTree as ElementTree
import zipfile
from datetime import date, datetime, time as datetime_time, timedelta
from functools import wraps
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import click
import psycopg2
from flask import (
    Flask,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFProtect
from markupsafe import Markup
from conexion import connect_database, database_config_from_env
from werkzeug.security import check_password_hash, generate_password_hash


APP_TIMEZONE = ZoneInfo("America/Bogota")
TIMEZONE_COOKIE = "simulador_timezone"

PERFORMANCE_DOMAINS = {
    "governance": "Gobernanza (Governance)",
    "scope": "Alcance (Scope)",
    "schedule": "Cronograma (Schedule)",
    "finance": "Finanzas (Finance)",
    "stakeholders": "Interesados (Stakeholders)",
    "resources": "Recursos (Resources)",
    "risk": "Riesgos (Risk)",
}
METHODOLOGIES = {
    "predictive": "Predictivo",
    "agile_hybrid": "Ágil/Híbrido",
}
ECO_DOMAINS = {
    "processes": "Procesos",
    "people": "Personas",
    "business_environment": "Entorno de Negocio",
}
PRACTICE_ROUTES = {
    "performance": {
        "label": "Ruta 1 · Dominios de desempeño",
        "table": "question_performance_domains",
        "column": "domain_id",
        "categories": PERFORMANCE_DOMAINS,
    },
    "eco": {
        "label": "Ruta 2 · Dominios ECO",
        "table": "question_eco_domains",
        "column": "eco_domain_id",
        "categories": ECO_DOMAINS,
    },
    "methodology": {
        "label": "Ruta 3 · Enfoques de desarrollo",
        "table": "question_methodologies",
        "column": "methodology_id",
        "categories": METHODOLOGIES,
    },
}
VALID_COMBINATIONS = tuple(
    (methodology, eco_domain)
    for methodology in METHODOLOGIES
    for eco_domain in ECO_DOMAINS
)
PRACTICE_LENGTHS = (15, 30)
OFFICIAL_EXAM_LENGTHS = (60, 180)
SECONDS_PER_QUESTION = 69
OFFICIAL_EXAM_DISTRIBUTIONS = {
    60: {
        ("people", "agile_hybrid"): 12,
        ("people", "predictive"): 8,
        ("processes", "agile_hybrid"): 15,
        ("processes", "predictive"): 10,
        ("business_environment", "agile_hybrid"): 9,
        ("business_environment", "predictive"): 6,
    },
    180: {
        ("people", "agile_hybrid"): 36,
        ("people", "predictive"): 23,
        ("processes", "agile_hybrid"): 44,
        ("processes", "predictive"): 30,
        ("business_environment", "agile_hybrid"): 28,
        ("business_environment", "predictive"): 19,
    },
}
QUESTION_TYPES = {
    "case_set": (
        "Case/Scenario Set",
        "Estudio de caso extenso seguido de 3 a 5 preguntas encadenadas.",
    ),
    "visual_based": (
        "Visual-Based (Nuevo 2026)",
        "Reactivo basado en un artefacto gráfico, como un tablero o dashboard.",
    ),
    "multiple_choice": (
        "Multiple Choice (Tradicional)",
        "Selección única de la mejor alternativa entre cuatro opciones.",
    ),
    "multiple_responses": (
        "Multiple Responses",
        "Reactivo con más de una opción correcta.",
    ),
    "drag_drop": (
        "Drag and Drop",
        "Emparejamiento de conceptos o acciones en dos columnas.",
    ),
    "hotspot": (
        "Hotspot",
        "Identificación directa de una zona en un diagrama o gráfico.",
    ),
    "pull_down": (
        "Pull-Down List (Fill in the blank)",
        "Párrafo con uno o varios espacios en blanco interactivos.",
    ),
}
MOBILE_USER_AGENT_PATTERN = re.compile(
    r"android|iphone|ipad|ipod|mobile|tablet|windows phone|iemobile|opera mini|blackberry|bb10",
    re.IGNORECASE,
)


def persistent_secret(instance_path):
    environment_secret = os.environ.get("SIMULADOR_SECRET_KEY")
    if environment_secret:
        return environment_secret
    if os.environ.get("VERCEL"):
        # No aborta la importación de Flask: /healthz informa que falta la clave.
        # Las sesiones pueden rotar entre instancias mientras no se configure.
        return secrets.token_hex(32)
    secret_path = os.path.join(instance_path, ".secret_key")
    try:
        with open(secret_path, encoding="ascii") as secret_file:
            return secret_file.read().strip()
    except FileNotFoundError:
        secret = secrets.token_hex(32)
        with open(secret_path, "x", encoding="ascii") as secret_file:
            secret_file.write(secret)
        return secret


def render_rich_option(value):
    escaped = html.escape(str(value), quote=True)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"\*(.+?)\*", r"<em>\1</em>", escaped)
    escaped = re.sub(r"`(.+?)`", r"<code>\1</code>", escaped)
    return Markup(escaped)


def request_timezone():
    timezone_name = request.cookies.get(TIMEZONE_COOKIE)
    if not timezone_name:
        return APP_TIMEZONE
    try:
        return ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError):
        current_app.logger.warning(
            "Ignoring invalid timezone cookie value: %r", timezone_name
        )
        return APP_TIMEZONE


def format_local_datetime(timestamp, tzinfo=APP_TIMEZONE):
    return datetime.fromtimestamp(timestamp, tzinfo).strftime("%Y-%m-%d %H:%M")


def local_date_range(value, description, tzinfo=APP_TIMEZONE):
    if not value:
        return None
    try:
        selected_date = date.fromisoformat(value)
    except ValueError:
        abort(400, f"Fecha {description} no válida.")
    if selected_date.isoformat() != value:
        abort(400, f"Fecha {description} no válida.")
    start = datetime.combine(
        selected_date, datetime_time.min, tzinfo
    ).timestamp()
    end = datetime.combine(
        selected_date + timedelta(days=1), datetime_time.min, tzinfo
    ).timestamp()
    return start, end


def create_app(test_config=None, initialize_database=True):
    instance_path = None
    if os.environ.get("VERCEL"):
        instance_path = os.path.join(tempfile.gettempdir(), "simulador-pmp")
    app = Flask(
        __name__,
        instance_relative_config=True,
        instance_path=instance_path,
    )
    os.makedirs(app.instance_path, exist_ok=True)
    app.config.from_mapping(
        SECRET_KEY=persistent_secret(app.instance_path),
        DATABASE_CONFIG=database_config_from_env(),
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config:
        app.config.update(test_config)
    csrf = CSRFProtect()

    csrf.init_app(app)

    @app.teardown_appcontext
    def close_db(_error=None):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.before_request
    def block_mobile_devices():
        if MOBILE_USER_AGENT_PATTERN.search(request.user_agent.string):
            abort(403, description="El acceso desde dispositivos móviles no está permitido.")

    @app.context_processor
    def inject_taxonomies():
        return {
            "performance_domains": PERFORMANCE_DOMAINS,
            "methodologies": METHODOLOGIES,
            "eco_domains": ECO_DOMAINS,
            "question_types": QUESTION_TYPES,
        }

    @app.template_filter("datetime")
    def format_datetime(timestamp):
        return format_local_datetime(timestamp, request_timezone())

    @app.template_filter("rich_option")
    def rich_option_filter(value):
        return render_rich_option(value)

    @app.get("/healthz")
    def healthcheck():
        # Comprueba secretos y PostgreSQL sin inicializar el esquema ni mostrar credenciales.
        has_database_url = bool(
            os.environ.get("DATABASE_URL")
            or os.environ.get("POSTGRES_URL")
            or os.environ.get("POSTGRES_URL_NON_POOLING")
        )
        has_secret = bool(os.environ.get("SIMULADOR_SECRET_KEY"))
        if not has_database_url and not os.environ.get("VERCEL"):
            has_database_url = all(
                os.environ.get(name)
                for name in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_PORT")
            )
        if not has_secret:
            return jsonify(
                status="error",
                database="not_checked",
                secret="missing",
                message="Configura SIMULADOR_SECRET_KEY en el despliegue.",
            ), 503
        if not has_database_url:
            return jsonify(
                status="error",
                database="missing",
                secret="configured",
                message="Configura DATABASE_URL o POSTGRES_URL.",
            ), 503
        db = None
        try:
            db = connect_database(current_app.config["DATABASE_CONFIG"])
            db.execute("SELECT 1").fetchone()
            return jsonify(
                status="ok",
                database="connected",
                secret="configured",
            )
        except (psycopg2.Error, RuntimeError, ValueError) as error:
            current_app.logger.exception("Healthcheck PostgreSQL failed")
            return jsonify(
                status="error",
                database="unreachable",
                secret="configured",
                message=f"PostgreSQL no respondió: {type(error).__name__}",
            ), 503
        finally:
            if db is not None:
                db.close()

    if initialize_database:
        with app.app_context():
            init_db()
    else:
        database_initialization_lock = threading.Lock()

        @app.before_request
        def initialize_database_on_first_request():
            if request.path in {"/healthz", "/healthz/"}:
                return
            if app.extensions.get("simulator_database_initialized"):
                return
            with database_initialization_lock:
                if not app.extensions.get("simulator_database_initialized"):
                    init_db()
                    app.extensions["simulator_database_initialized"] = True

    @app.cli.command("init-db")
    def init_db_command():
        init_db()
        print("Base de datos inicializada.")

    @app.cli.command("create-owner")
    def create_owner_command():
        """Crea la cuenta inicial Owner mediante preguntas interactivas."""
        init_db()
        db = get_db()
        existing_owner = db.execute(
            "SELECT 1 FROM super_users WHERE role = 'Owner'"
        ).fetchone()
        if existing_owner:
            raise click.ClickException("Ya existe una cuenta Owner.")

        username = click.prompt("Nombre de usuario")
        first_name = click.prompt("Primer nombre")
        second_name = click.prompt("Segundo nombre", default="")
        first_surname = click.prompt("Primer apellido")
        second_surname = click.prompt("Segundo apellido", default="")
        document_id = click.prompt("Documento de ID", default="")
        primary_phone = click.prompt("Teléfono principal (+código de país)")
        secondary_phone = click.prompt("Teléfono secundario (+código de país)", default="")
        email = click.prompt("Correo electrónico").strip().lower()
        password = click.prompt(
            "Contraseña (mínimo 10 caracteres)",
            hide_input=True,
            confirmation_prompt=True,
        )
        if len(password) < 10:
            raise click.ClickException("La contraseña debe tener al menos 10 caracteres.")
        if not 3 <= len(username) <= 40 or not re.fullmatch(
            r"[^@\s]+@[^@\s]+\.[^@\s]+", email
        ):
            raise click.ClickException("El usuario o correo electrónico no es válido.")
        try:
            primary_phone = normalize_phone_number(primary_phone, required=True)
            secondary_phone = normalize_phone_number(secondary_phone)
        except ValueError as error:
            raise click.ClickException(str(error)) from error
        try:
            create_superuser_account(
                db,
                username=username,
                first_name=first_name,
                second_name=second_name,
                first_surname=first_surname,
                second_surname=second_surname,
                document_id=document_id,
                primary_phone=primary_phone,
                secondary_phone=secondary_phone,
                email=email,
                password=password,
                role="Owner",
            )
            db.commit()
        except psycopg2.IntegrityError as error:
            db.rollback()
            raise click.ClickException(
                "No se pudo crear el Owner: revisa que el usuario y correo no existan."
            ) from error
        click.echo("Cuenta Owner creada.")

    @app.get("/")
    def index():
        if g_user_id():
            return redirect(url_for("dashboard"))
        return render_template("index.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = get_db().execute(
                "SELECT u.id, u.password_hash, u.account_role, "
                "CASE WHEN u.account_role IN ('owner', 'admin') "
                "THEN COALESCE(s.status, 'inactive') "
                "ELSE COALESCE(p.status, 'inactive') END AS status "
                "FROM users u "
                "LEFT JOIN user_profiles p ON p.user_id = u.id "
                "LEFT JOIN super_users s ON s.user_id = u.id "
                "WHERE lower(u.email) = lower(%s)",
                (email,),
            ).fetchone()
            if (
                user is None
                or user["status"] != "active"
                or not check_password_hash(user["password_hash"], password)
            ):
                flash("Correo o contraseña incorrectos.", "error")
                return render_template("login.html"), 401
            get_db().execute(
                "UPDATE user_profiles SET last_login_at = %s WHERE user_id = %s",
                (time.time(), user["id"]),
            )
            get_db().commit()
            session.clear()
            session["user_id"] = str(user["id"])
            if user["account_role"] in {"owner", "admin"}:
                return redirect(url_for("admin_dashboard"))
            return redirect(url_for("dashboard"))
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("index"))

    @app.get("/dashboard")
    @login_required
    def dashboard():
        if g.user["account_role"] in {"owner", "admin"}:
            return redirect(url_for("admin_dashboard"))
        db = get_db()
        user_id = g.user["id"]
        try:
            page = int(request.args.get("page", "1"))
        except ValueError:
            abort(400, "Número de página no válido.")
        if page < 1:
            abort(400, "Número de página no válido.")
        stats = db.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN pending = 1 THEN 1 ELSE 0 END) AS pending, "
            "SUM(CASE WHEN favorite = 1 THEN 1 ELSE 0 END) AS favorites "
            "FROM user_question_states WHERE user_id = %s",
            (user_id,),
        ).fetchone()
        performance_averages = practice_performance_averages(db, user_id)
        recent_exam_count = db.execute(
            "SELECT COUNT(*) AS total FROM exams WHERE user_id = %s",
            (user_id,),
        ).fetchone()["total"]
        recent_page_size = 10
        recent_total_pages = max(
            1, (recent_exam_count + recent_page_size - 1) // recent_page_size
        )
        page = min(page, recent_total_pages)
        recent_exams = db.execute(
            "SELECT id, requested_count, status, started_at, ended_at "
            "FROM exams WHERE user_id = %s "
            "ORDER BY started_at DESC, id DESC LIMIT %s OFFSET %s",
            (user_id, recent_page_size, (page - 1) * recent_page_size),
        ).fetchall()
        return render_template(
            "dashboard.html",
            stats=stats,
            recent_exams=recent_exams,
            recent_page=page,
            recent_total_pages=recent_total_pages,
            performance_averages=performance_averages,
            practice_routes=PRACTICE_ROUTES,
        )

    @app.get("/practice/history/<route_id>/<category_id>")
    @login_required
    def practice_history(route_id, category_id):
        route = PRACTICE_ROUTES.get(route_id)
        if route is None or category_id not in route["categories"]:
            abort(404)
        selected_date = request.args.get("date", "").strip()
        date_range = local_date_range(
            selected_date, "de búsqueda", request_timezone()
        )
        sort = request.args.get("sort", "newest")
        if sort not in {"newest", "oldest", "best", "worst"}:
            abort(400, "Orden de pruebas no válido.")
        try:
            page = int(request.args.get("page", "1"))
        except ValueError:
            abort(400, "Número de página no válido.")
        if page < 1:
            abort(400, "Número de página no válido.")
        rows = get_db().execute(
            "SELECT e.id, e.requested_count, e.status, e.started_at, e.ended_at, "
            "q.question_type, q.options_json, q.correct_answer_json, "
            "q.correct_option, a.response_json, a.selected_option, "
            "COUNT(*) OVER (PARTITION BY e.id) AS category_question_count "
            "FROM exams e JOIN exam_questions eq ON eq.exam_id = e.id "
            "JOIN questions q ON q.id = eq.question_id "
            "LEFT JOIN exam_answers a ON a.exam_id = e.id "
            "AND a.question_id = eq.question_id "
            f"JOIN {route['table']} category ON category.question_id = eq.question_id "
            "WHERE e.user_id = %s AND e.status IN ('completed', 'expired') "
            "AND e.requested_count IN (15, 30) "
            "AND e.filters_json::jsonb ->> 'axis' = %s "
            "AND COALESCE(e.filters_json::jsonb ->> 'mode', 'practice') = 'practice' "
            "AND jsonb_exists(e.filters_json::jsonb -> 'values', %s) "
            f"AND category.{route['column']} = %s "
            "ORDER BY e.started_at DESC, e.id DESC",
            (g.user["id"], route_id, category_id, category_id),
        ).fetchall()
        grouped_exams = {}
        for row in rows:
            exam = grouped_exams.setdefault(
                row["id"],
                {
                    key: row[key]
                    for key in (
                        "id",
                        "requested_count",
                        "status",
                        "started_at",
                        "ended_at",
                        "category_question_count",
                    )
                },
            )
            correct_answer = json.loads(
                row["correct_answer_json"] or str(row["correct_option"])
            )
            options = json.loads(row["options_json"])
            exam["correct"] = exam.get("correct", 0) + int(
                valid_single_choice_answer(
                    row["question_type"], correct_answer, options
                )
                and exam_response_is_correct(row)
            )
        exams = list(grouped_exams.values())
        for exam in exams:
            exam["score"] = round(
                exam["correct"] * 100 / exam["category_question_count"]
            )
        performance_history = sorted(
            exams,
            key=lambda exam: (exam["started_at"], exam["id"]),
            reverse=True,
        )[:3]
        performance_history.reverse()
        if date_range:
            start, end = date_range
            exams = [
                exam
                for exam in exams
                if start <= exam["started_at"] < end
            ]
        sort_keys = {
            "newest": lambda exam: (exam["started_at"], exam["id"]),
            "oldest": lambda exam: (exam["started_at"], exam["id"]),
            "best": lambda exam: (exam["score"], exam["started_at"], exam["id"]),
            "worst": lambda exam: (exam["score"], -exam["started_at"], -exam["id"]),
        }
        exams.sort(key=sort_keys[sort], reverse=sort in {"newest", "best"})
        page_size = 3
        total_pages = max(1, (len(exams) + page_size - 1) // page_size)
        page = min(page, total_pages)
        page_exams = exams[(page - 1) * page_size : page * page_size]
        return render_template(
            "exam_history.html",
            exams=page_exams,
            page=page,
            total_pages=total_pages,
            route=route,
            route_id=route_id,
            category_id=category_id,
            category_label=route["categories"][category_id],
            performance_history=performance_history,
            selected_date=selected_date,
            selected_sort=sort,
        )

    @app.get("/practice")
    @login_required
    def practice_setup():
        db = get_db()
        active_exam = db.execute(
            "SELECT id, user_id, status, expires_at FROM exams "
            "WHERE user_id = %s AND status = 'active' "
            "ORDER BY started_at DESC, id DESC LIMIT 1",
            (g.user["id"],),
        ).fetchone()
        if active_exam is not None:
            finalize_exam(
                db,
                active_exam,
                expired=time.time() >= active_exam["expires_at"],
            )
            return redirect(url_for("exam_results", exam_id=active_exam["id"]))

        selected = {
            "axis": request.args.get("axis", ""),
            "values": request.args.getlist("category"),
            "length": request.args.get("length", ""),
        }
        return render_template(
            "practice_setup.html",
            selected=selected,
            available_count=None,
            practice_lengths=PRACTICE_LENGTHS,
            official_exam_lengths=OFFICIAL_EXAM_LENGTHS,
            seconds_per_question=SECONDS_PER_QUESTION,
        )

    @app.get("/practice/availability")
    @login_required
    def practice_availability():
        mode = request.args.get("mode", "practice")
        try:
            requested_count = int(request.args.get("length", ""))
        except ValueError:
            return jsonify(error="Tamaño de prueba no válido."), 400
        if mode == "official":
            if requested_count not in OFFICIAL_EXAM_LENGTHS:
                return jsonify(error="El simulacro debe tener 60 o 180 preguntas."), 400
            db = get_db()
            available, shortages = count_official_question_availability(
                db, requested_count
            )
            ready = not shortages
            message = (
                f"Preguntas compatibles disponibles: {available}."
                if ready
                else "No hay suficientes preguntas clasificadas para completar la distribución oficial."
            )
            return jsonify(available=available, ready=ready, message=message)
        if mode != "practice" or requested_count not in PRACTICE_LENGTHS:
            return jsonify(error="Selecciona un modo y tamaño de práctica válidos."), 400
        selected = {
            "axis": request.args.get("axis", ""),
            "values": request.args.getlist("category"),
        }
        try:
            filters = validate_filters(get_db(), selected)
        except ValueError as error:
            return jsonify(error=str(error)), 400
        available = count_matching_questions(get_db(), filters)
        return jsonify(
            available=available,
            ready=available >= requested_count,
            message=f"Preguntas compatibles disponibles: {available}.",
        )

    @app.post("/practice/start")
    @login_required
    def start_exam():
        db = get_db()
        try:
            requested_count = int(request.form.get("length", ""))
        except ValueError as error:
            abort(400, "Tamaño de examen no válido.")
        mode = request.form.get("mode") or (
            "official" if requested_count in OFFICIAL_EXAM_LENGTHS else "practice"
        )
        if mode == "practice":
            if requested_count not in PRACTICE_LENGTHS:
                abort(400, "Las prácticas cortas deben tener 15 o 30 preguntas.")
            selected = {
                "axis": request.form.get("axis", ""),
                "values": request.form.getlist("category"),
            }
            try:
                filters = validate_filters(db, selected)
            except ValueError as error:
                flash(str(error), "error")
                return redirect(url_for("practice_setup"))
            filters["mode"] = "practice"
            questions = matching_questions(db, filters, requested_count)
        elif mode == "official":
            if requested_count not in OFFICIAL_EXAM_LENGTHS:
                abort(400, "Los simulacros oficiales deben tener 60 o 180 preguntas.")
            filters = {"mode": "official"}
            questions, shortages = official_exam_questions(db, requested_count)
            if shortages:
                flash(
                    "No hay suficientes preguntas etiquetadas para completar la "
                    "distribución ECO y de enfoque requerida.",
                    "error",
                )
                return redirect(url_for("practice_setup"))
        else:
            abort(400, "Modo de prueba no válido.")

        if len(questions) < requested_count:
            flash(
                f"Hay {len(questions)} preguntas compatibles; se necesitan "
                f"{requested_count}. La prueba no se inició.",
                "error",
            )
            return redirect(url_for("practice_setup"))

        now = time.time()
        filters_json = json.dumps(filters, ensure_ascii=False)
        cursor = db.execute(
            "INSERT INTO exams "
            "(user_id, requested_count, filters_json, started_at, expires_at) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (
                g.user["id"],
                requested_count,
                filters_json,
                now,
                now + requested_count * SECONDS_PER_QUESTION,
            ),
        )
        exam_id = cursor.fetchone()["id"]
        db.executemany(
            "INSERT INTO exam_questions (exam_id, question_id, position) "
            "VALUES (%s, %s, %s)",
            ((exam_id, q["id"], position) for position, q in enumerate(questions, 1)),
        )
        db.execute(
            "INSERT INTO user_question_states (user_id, question_id, updated_at) "
            "SELECT %s, question_id, %s FROM exam_questions WHERE exam_id = %s "
            "ON CONFLICT(user_id, question_id) DO UPDATE SET updated_at = excluded.updated_at",
            (g.user["id"], now, exam_id),
        )
        db.commit()
        return redirect(url_for("take_exam", exam_id=exam_id, question=1))

    @app.get("/exams/<int:exam_id>")
    @login_required
    def take_exam(exam_id):
        db = get_db()
        exam = owned_exam(db, exam_id)
        if exam["status"] != "active":
            return redirect(url_for("exam_results", exam_id=exam_id))
        if time.time() >= exam["expires_at"]:
            finalize_exam(db, exam, expired=True)
            return redirect(url_for("exam_results", exam_id=exam_id))

        question_rows = [
            dict(row)
            for row in db.execute(
                "SELECT q.id, q.prompt, q.options_json, q.question_type, q.content_json, "
                "q.correct_answer_json, eq.position, eq.marked_saved, "
                "a.selected_option, a.response_json "
                "FROM exam_questions eq JOIN questions q ON q.id = eq.question_id "
                "LEFT JOIN exam_answers a ON a.exam_id = eq.exam_id "
                "AND a.question_id = eq.question_id "
                "WHERE eq.exam_id = %s ORDER BY eq.position",
                (exam_id,),
            ).fetchall()
        ]
        try:
            current_position = int(request.args.get("question", "1"))
        except ValueError:
            current_position = 1
        current_position = min(max(current_position, 1), len(question_rows))
        for row in question_rows:
            prepare_exam_question(row)
        current = question_rows[current_position - 1]
        current["active_subquestion"] = 0
        if current["question_type"] == "case_set":
            active_subquestion = request.args.get("subquestion", 1, type=int) - 1
            current["active_subquestion"] = min(
                max(active_subquestion, 0), len(current["content"]["questions"]) - 1
            )
        return render_template(
            "exam.html",
            exam=exam,
            questions=question_rows,
            current=current,
            current_position=current_position,
            remaining_seconds=max(0, math.ceil(exam["expires_at"] - time.time())),
        )

    @app.post("/exams/<int:exam_id>/answer")
    @login_required
    def save_exam_answer(exam_id):
        db = get_db()
        exam = owned_exam(db, exam_id)
        if exam["status"] != "active":
            return redirect(url_for("exam_results", exam_id=exam_id))
        action = request.form.get("action")

        def persist_current_response(question):
            if not has_exam_response(question):
                return False, None
            try:
                response = parse_exam_response(question)
            except ValueError as error:
                return False, error
            store_exam_response(
                db, exam_id, question["id"], g.user["id"], response
            )
            return True, None

        if time.time() >= exam["expires_at"]:
            saved = False
            save_error = None
            if action in {"autosave", "timeout"}:
                question_id = request.form.get("question_id", type=int)
                question = db.execute(
                    "SELECT q.id, q.options_json, q.question_type, q.content_json, "
                    "q.correct_answer_json, eq.position "
                    "FROM exam_questions eq JOIN questions q ON q.id = eq.question_id "
                    "WHERE eq.exam_id = %s AND q.id = %s",
                    (exam_id, question_id),
                ).fetchone()
                if question is None:
                    abort(400, "La pregunta no pertenece a esta prueba.")
                saved, save_error = persist_current_response(question)
                db.commit()
            finalize_exam(db, exam, expired=True)
            if action == "autosave":
                if save_error is not None:
                    return jsonify(
                        saved=False,
                        complete=False,
                        expired=True,
                        error=str(save_error),
                    ), 422
                return jsonify(saved=saved, complete=saved, expired=True)
            if save_error is not None:
                flash(str(save_error), "error")
            return redirect(url_for("exam_results", exam_id=exam_id))

        question_id = request.form.get("question_id", type=int)
        question = db.execute(
            "SELECT q.id, q.options_json, q.question_type, q.content_json, "
            "q.correct_answer_json, eq.position "
            "FROM exam_questions eq JOIN questions q ON q.id = eq.question_id "
            "WHERE eq.exam_id = %s AND q.id = %s",
            (exam_id, question_id),
        ).fetchone()
        if question is None:
            abort(400, "La pregunta no pertenece a esta prueba.")

        if action == "autosave":
            saved, save_error = persist_current_response(question)
            if save_error is not None:
                return jsonify(
                    saved=False, complete=False, error=str(save_error)
                ), 422
            db.commit()
            return jsonify(saved=saved, complete=saved)

        if action in {"answer", "next", "previous"}:
            response = None
            if action == "answer" or has_exam_response(question):
                try:
                    response = parse_exam_response(question)
                except ValueError as error:
                    if action == "answer":
                        flash(str(error), "error")
                        return redirect(
                            url_for(
                                "take_exam",
                                exam_id=exam_id,
                                question=question["position"],
                            )
                        )
                    flash(
                        "La respuesta está incompleta y no se guardó. "
                        "Puedes volver a esta pregunta más tarde.",
                        "error",
                    )
            if response is not None:
                store_exam_response(
                    db, exam_id, question_id, g.user["id"], response
                )
            if action == "answer":
                db.commit()
                next_position = request.form.get("next_position", type=int)
                next_position = next_position or question["position"]
                return redirect(
                    url_for("take_exam", exam_id=exam_id, question=next_position)
                )
            db.commit()
            next_position = question["position"] + (
                1 if action == "next" else -1
            )
            next_position = min(max(next_position, 1), exam["requested_count"])
            return redirect(url_for("take_exam", exam_id=exam_id, question=next_position))
        elif action == "finish":
            if has_exam_response(question):
                try:
                    response = parse_exam_response(question)
                except ValueError:
                    flash(
                        "La respuesta está incompleta y no se guardó antes de "
                        "finalizar la prueba.",
                        "error",
                    )
                else:
                    store_exam_response(
                        db, exam_id, question_id, g.user["id"], response
                    )
            db.commit()
            finalize_exam(db, exam)
            return redirect(url_for("exam_results", exam_id=exam_id))
        elif action == "save":
            if has_exam_response(question):
                try:
                    response = parse_exam_response(question)
                except ValueError:
                    flash(
                        "La respuesta está incompleta y no se guardó. "
                        "Se conservará la última respuesta válida.",
                        "error",
                    )
                else:
                    store_exam_response(
                        db, exam_id, question_id, g.user["id"], response
                    )
            db.execute(
                "UPDATE exam_questions SET marked_saved = 1 "
                "WHERE exam_id = %s AND question_id = %s",
                (exam_id, question_id),
            )
            db.execute(
                "UPDATE user_question_states SET pending = 1, updated_at = %s "
                "WHERE user_id = %s AND question_id = %s",
                (time.time(), g.user["id"], question_id),
            )
            db.commit()
            if question["position"] == exam["requested_count"]:
                finalize_exam(db, exam)
                return redirect(url_for("exam_results", exam_id=exam_id))
            return redirect(
                url_for(
                    "take_exam",
                    exam_id=exam_id,
                    question=question["position"] + 1,
                )
            )
        else:
            abort(400, "Acción no válida.")

        db.commit()
        return redirect(
            url_for(
                "take_exam",
                exam_id=exam_id,
                question=question["position"],
            )
        )

    @app.get("/exams/<int:exam_id>/results")
    @login_required
    def exam_results(exam_id):
        db = get_db()
        exam = owned_exam(db, exam_id)
        if exam["status"] == "active":
            if time.time() >= exam["expires_at"]:
                finalize_exam(db, exam, expired=True)
                exam = owned_exam(db, exam_id)
            else:
                return redirect(url_for("take_exam", exam_id=exam_id))
        rows = db.execute(
            "SELECT q.question_type, q.options_json, q.content_json, "
            "q.correct_answer_json, q.correct_option, eq.marked_saved, "
            "a.selected_option, a.response_json, "
            "(SELECT eco_domain_id FROM question_eco_domains "
            "WHERE question_id = q.id LIMIT 1) AS eco_domain_id, "
            "(SELECT methodology_id FROM question_methodologies "
            "WHERE question_id = q.id LIMIT 1) AS methodology_id "
            "FROM exam_questions eq JOIN questions q ON q.id = eq.question_id "
            "LEFT JOIN exam_answers a ON a.exam_id = eq.exam_id "
            "AND a.question_id = eq.question_id WHERE eq.exam_id = %s",
            (exam_id,),
        ).fetchall()
        counts = {
            "total": len(rows),
            "correct": 0,
            "incorrect": 0,
            "pending": 0,
            "unanswered": 0,
        }
        for row in rows:
            response = (
                json.loads(row["response_json"])
                if row["response_json"] is not None
                else row["selected_option"]
            )
            if response is None:
                counts["incorrect"] += 1
                counts["unanswered"] += 1
            elif valid_single_choice_answer(
                row["question_type"],
                json.loads(
                    row["correct_answer_json"] or str(row["correct_option"])
                ),
                json.loads(row["options_json"]),
            ) and exam_response_is_correct(row):
                counts["correct"] += 1
            else:
                counts["incorrect"] += 1
            if row["marked_saved"] and response is not None:
                counts["pending"] += 1
        counts["score"] = (
            round(counts["correct"] * 100 / counts["total"])
            if counts["total"]
            else 0
        )
        exam_filters = json.loads(exam["filters_json"])
        official_exam = exam_filters.get("mode") == "official"
        breakdown = {}
        if official_exam:
            for axis, labels in (
                ("eco", ECO_DOMAINS),
                ("methodology", METHODOLOGIES),
            ):
                row_key = "eco_domain_id" if axis == "eco" else "methodology_id"
                axis_breakdown = []
                for category_id, label in labels.items():
                    relevant = [
                        row for row in rows
                        if row[row_key] == category_id
                        or (
                            axis == "methodology"
                            and category_id == "agile_hybrid"
                            and row[row_key] in {"agile", "hybrid"}
                        )
                    ]
                    correct = sum(
                        valid_single_choice_answer(
                            row["question_type"],
                            json.loads(
                                row["correct_answer_json"]
                                or str(row["correct_option"])
                            ),
                            json.loads(row["options_json"]),
                        )
                        and exam_response_is_correct(row)
                        for row in relevant
                    )
                    axis_breakdown.append(
                        {
                            "label": label,
                            "correct": correct,
                            "total": len(relevant),
                            "score": (
                                round(correct * 100 / len(relevant))
                                if relevant
                                else None
                            ),
                        }
                    )
                breakdown[axis] = axis_breakdown
        return render_template(
            "results.html",
            exam=exam,
            counts=counts,
            official_exam=official_exam,
            breakdown=breakdown,
        )

    @app.get("/exams/<int:exam_id>/review")
    @login_required
    def review_exam(exam_id):
        db = get_db()
        exam = owned_exam(db, exam_id)
        if exam["status"] == "active":
            return redirect(url_for("exam_results", exam_id=exam_id))
        kind = request.args.get("kind", "incorrect")
        if kind not in {
            "all",
            "correct",
            "incorrect",
            "pending",
            "unanswered",
        }:
            abort(400, "Filtro no válido.")
        rows = db.execute(
            "SELECT q.id, q.prompt, q.options_json, q.option_feedback_json, "
            "q.correct_option, q.question_type, q.content_json, "
            "q.correct_answer_json, q.explanation, a.selected_option, "
            "a.response_json, eq.marked_saved, eq.position "
            "FROM exam_questions eq JOIN questions q ON q.id = eq.question_id "
            "LEFT JOIN exam_answers a ON a.exam_id = eq.exam_id "
            "AND a.question_id = eq.question_id WHERE eq.exam_id = %s "
            "ORDER BY eq.position",
            (exam_id,),
        ).fetchall()
        reviewed = []
        for row in rows:
            item = dict(row)
            item["options"] = json.loads(item.pop("options_json"))
            item["option_feedback"] = json.loads(item.pop("option_feedback_json"))
            item["content"] = json.loads(item.pop("content_json") or "{}")
            item["correct_answer"] = json.loads(
                item.pop("correct_answer_json") or str(item["correct_option"])
            )
            response = (
                json.loads(item["response_json"])
                if item["response_json"] is not None
                else item["selected_option"]
            )
            item["review_prompt"] = item["prompt"]
            if item["question_type"] == "pull_down":
                item["review_prompt"] = format_pull_down_review_prompt(
                    item["content"]["prompt_parts"], item["options"], response
                )
            invalid_correct_answer = not valid_single_choice_answer(
                item["question_type"], item["correct_answer"], item["options"]
            )
            if invalid_correct_answer:
                current_app.logger.error(
                    "Invalid correct answer index for question %s: %r",
                    item["id"],
                    item["correct_answer"],
                )
            if response is None:
                item["result"] = "unanswered"
            elif invalid_correct_answer:
                item["result"] = "invalid"
            elif exam_response_is_correct(
                {**item, "response_json": json.dumps(response)}
            ):
                item["result"] = "correct"
            else:
                item["result"] = "incorrect"
            item["user_answer_display"] = format_exam_answer(
                item["question_type"], item["options"], item["content"], response
            )
            item["correct_answer_display"] = (
                "Clave inválida: el índice no corresponde con las opciones."
                if invalid_correct_answer
                else format_exam_answer(
                    item["question_type"],
                    item["options"],
                    item["content"],
                    item["correct_answer"],
                    correct=True,
                )
            )
            if item["question_type"] in {
                "multiple_choice",
                "visual_based",
                "multiple_responses",
            }:
                item["review_options"] = build_review_options(
                    item["options"], item["correct_answer"], response
                )
                set_review_option_status(
                    item["review_options"],
                    unanswered=response is None,
                    pending=False,
                )
            elif item["question_type"] == "case_set":
                item["review_children"] = []
                responses = response if isinstance(response, list) else []
                answers = (
                    item["correct_answer"]
                    if isinstance(item["correct_answer"], list)
                    else []
                )
                for index, child in enumerate(item["content"]["questions"]):
                    child_response = (
                        responses[index] if index < len(responses) else None
                    )
                    child_answer = answers[index] if index < len(answers) else None
                    child_options = build_review_options(
                        child["options"], child_answer, child_response
                    )
                    set_review_option_status(
                        child_options,
                        unanswered=child_response is None,
                        pending=False,
                    )
                    item["review_children"].append(
                        {
                            "prompt": child["prompt"],
                            "options": child_options,
                        }
                    )
            if kind == "all" and item["result"] != "unanswered":
                reviewed.append(item)
            elif kind == "incorrect" and item["result"] in {
                "incorrect",
                "invalid",
                "unanswered",
            }:
                reviewed.append(item)
            elif (
                kind == "pending"
                and item["marked_saved"]
                and item["result"] != "unanswered"
            ):
                reviewed.append(item)
            elif kind == item["result"]:
                reviewed.append(item)
        if kind == "incorrect":
            reviewed.sort(
                key=lambda item: (
                    item["result"] == "unanswered",
                    item["position"],
                )
            )
        return render_template(
            "review.html", exam=exam, questions=reviewed, selected_kind=kind
        )

    @app.get("/bank")
    @login_required
    def personal_bank():
        kind = request.args.get("kind", "all")
        if kind not in {"all", "used", "pending", "unanswered", "favorites"}:
            abort(400, "Filtro de banco no válido.")
        route = "all"
        category = ""
        filter_value = request.args.get("filter", "").strip()
        if filter_value.startswith("route:"):
            route = filter_value.removeprefix("route:")
        elif filter_value.startswith("theme:"):
            parts = filter_value.split(":", 2)
            if len(parts) != 3 or not parts[2]:
                abort(400, "Tema de pregunta no válido.")
            _, route, category = parts
        elif filter_value:
            abort(400, "Filtro de ruta o tema no válido.")
        else:
            route = request.args.get("route", "all")
            category = request.args.get("category", "")
            legacy_theme = request.args.get("theme", "")
            if legacy_theme:
                if route == "all":
                    route = next(
                        (
                            route_id
                            for route_id, config in PRACTICE_ROUTES.items()
                            if legacy_theme in config["categories"]
                        ),
                        "all",
                    )
                category = legacy_theme
        if route != "all" and route not in PRACTICE_ROUTES:
            abort(400, "Ruta de preguntas no válida.")
        date_from = request.args.get("date_from", "").strip()
        date_to = request.args.get("date_to", "").strip()
        timezone_for_request = request_timezone()
        date_from_range = local_date_range(
            date_from, "inicial", timezone_for_request
        )
        date_to_range = local_date_range(date_to, "final", timezone_for_request)
        if (
            date_from_range
            and date_to_range
            and date_from_range[0] > date_to_range[0]
        ):
            abort(400, "La fecha inicial no puede ser posterior a la fecha final.")
        route_config = PRACTICE_ROUTES.get(route)
        if category and (
            route_config is None or category not in route_config["categories"]
        ):
            abort(400, "Categoría de ruta no válida.")
        if category:
            filter_value = f"theme:{route}:{category}"
        elif route != "all":
            filter_value = f"route:{route}"
        selected_filter_label = "Todas las rutas y temas"
        if route_config and category:
            selected_filter_label = (
                f"{route_config['label']} · "
                f"{route_config['categories'][category]}"
            )
        elif route_config:
            selected_filter_label = route_config["label"]
        conditions = [{
            "all": "1 = 1",
            "used": "s.seen_count > 0",
            "pending": (
                "s.pending = 1 AND latest_attempt.marked_saved = 1 "
                "AND (latest_attempt.response_json IS NOT NULL "
                "OR latest_attempt.selected_option IS NOT NULL)"
            ),
            "unanswered": (
                "s.pending = 1 AND latest_attempt.response_json IS NULL "
                "AND latest_attempt.selected_option IS NULL"
            ),
            "favorites": "s.favorite = 1",
        }[kind]]
        params = [g.user["id"]]
        route_join = ""
        route_column = "NULL"
        if route != "all":
            route_join = (
                f"JOIN {route_config['table']} category "
                "ON category.question_id = q.id "
            )
            route_column = f"category.{route_config['column']}"
        if category:
            conditions.append(f"category.{route_config['column']} = %s")
            params.append(category)
        if date_from_range:
            conditions.append("latest_answer.answered_at >= %s")
            params.append(date_from_range[0])
        if date_to_range:
            conditions.append("latest_answer.answered_at < %s")
            params.append(date_to_range[1])
        rows = get_db().execute(
            "SELECT q.id, q.prompt, q.options_json, q.explanation, q.source_type, "
            "q.question_type, q.content_json, q.correct_answer_json, q.correct_option, "
            f"{route_column} AS route_category, "
            "s.favorite, s.pending, s.seen_count, "
            "latest_attempt.marked_saved, latest_attempt.selected_option, "
            "latest_attempt.response_json, latest_answer.selected_option AS "
            "latest_selected_option, latest_answer.response_json AS "
            "latest_response_json, latest_answer.answered_at AS answer_added_at "
            "FROM user_question_states s "
            "JOIN questions q ON q.id = s.question_id "
            "LEFT JOIN LATERAL ("
            "SELECT eq.marked_saved, a.selected_option, a.response_json "
            "FROM exam_questions eq JOIN exams e ON e.id = eq.exam_id "
            "LEFT JOIN exam_answers a ON a.exam_id = eq.exam_id "
            "AND a.question_id = eq.question_id "
            "WHERE e.user_id = s.user_id AND eq.question_id = q.id "
            "AND e.status IN ('completed', 'expired') "
            "ORDER BY e.started_at DESC, e.id DESC LIMIT 1"
            ") latest_attempt ON TRUE "
            "LEFT JOIN LATERAL ("
            "SELECT a.selected_option, a.response_json, a.answered_at "
            "FROM exam_answers a JOIN exams e ON e.id = a.exam_id "
            "WHERE e.user_id = s.user_id AND a.question_id = q.id "
            "AND e.status IN ('completed', 'expired') "
            "AND (a.response_json IS NOT NULL OR a.selected_option IS NOT NULL) "
            "ORDER BY a.answered_at DESC, e.id DESC LIMIT 1"
            ") latest_answer ON TRUE "
            f"{route_join}WHERE s.user_id = %s AND {' AND '.join(conditions)} "
            "ORDER BY COALESCE(latest_answer.answered_at, s.updated_at) DESC",
            params,
        ).fetchall()
        questions = []
        for row in rows:
            item = dict(row)
            item["options"] = json.loads(item.pop("options_json"))
            item["correct_answer"] = json.loads(item.pop("correct_answer_json"))
            item["content"] = json.loads(item.pop("content_json") or "{}")
            item["response"] = (
                json.loads(item["latest_response_json"])
                if item["latest_response_json"] is not None
                else item["latest_selected_option"]
            )
            item["answered"] = item["response"] is not None
            item["answer_correct"] = (
                item["answered"]
                and valid_single_choice_answer(
                    item["question_type"],
                    item["correct_answer"],
                    item["options"],
                )
                and exam_response_is_correct(
                    {
                        "question_type": item["question_type"],
                        "correct_answer_json": json.dumps(item["correct_answer"]),
                        "response_json": json.dumps(item["response"]),
                    }
                )
            )
            item["user_answer_display"] = format_exam_answer(
                item["question_type"],
                item["options"],
                item["content"],
                item["response"],
            )
            item["correct_answer_display"] = format_exam_answer(
                item["question_type"],
                item["options"],
                item["content"],
                item["correct_answer"],
                correct=True,
            )
            if item["question_type"] in {
                "multiple_choice",
                "visual_based",
                "multiple_responses",
            }:
                item["review_options"] = build_review_options(
                    item["options"], item["correct_answer"], item["response"]
                )
                set_review_option_status(
                    item["review_options"],
                    unanswered=not item["answered"],
                    pending=item["marked_saved"],
                )
            elif item["question_type"] == "case_set":
                item["review_children"] = []
                responses = (
                    item["response"] if isinstance(item["response"], list) else []
                )
                answers = (
                    item["correct_answer"]
                    if isinstance(item["correct_answer"], list)
                    else []
                )
                for index, child in enumerate(item["content"]["questions"]):
                    child_response = (
                        responses[index] if index < len(responses) else None
                    )
                    child_answer = answers[index] if index < len(answers) else None
                    child_options = build_review_options(
                        child["options"], child_answer, child_response
                    )
                    set_review_option_status(
                        child_options,
                        unanswered=child_response is None,
                        pending=item["marked_saved"],
                    )
                    item["review_children"].append(
                        {
                            "prompt": child["prompt"],
                            "options": child_options,
                        }
                    )
            questions.append(item)
        return render_template(
            "bank.html",
            questions=questions,
            selected_kind=kind,
            selected_route=route,
            selected_category=category,
            selected_filter=filter_value,
            selected_filter_label=selected_filter_label,
            selected_date_from=date_from,
            selected_date_to=date_to,
            practice_routes=PRACTICE_ROUTES,
        )

    @app.post("/bank/<int:question_id>/favorite")
    @login_required
    def toggle_favorite(question_id):
        db = get_db()
        exists = db.execute(
            "SELECT 1 FROM user_question_states WHERE user_id = %s AND question_id = %s",
            (g.user["id"], question_id),
        ).fetchone()
        if exists is None:
            abort(404)
        db.execute(
            "UPDATE user_question_states SET favorite = 1 - favorite, updated_at = %s "
            "WHERE user_id = %s AND question_id = %s",
            (time.time(), g.user["id"], question_id),
        )
        db.commit()
        return redirect(url_for("personal_bank"))

    @app.get("/admin")
    @admin_required
    def admin_dashboard():
        db = get_db()
        counts = {
            "users": db.execute(
                "SELECT COUNT(*) AS count FROM users WHERE account_role = 'user'"
            ).fetchone()["count"],
            "available_questions": db.execute(
                "SELECT COUNT(*) AS count FROM questions WHERE active = 1"
            ).fetchone()["count"],
        }
        return render_template("admin/dashboard.html", counts=counts)

    @app.get("/admin/users")
    @admin_required
    def admin_users():
        # Consulta todos los estudiantes y añade el número de pruebas.
        users = get_db().execute(
            "SELECT u.id, u.username, u.email, u.first_name, u.second_name, "
            "u.first_surname, u.second_surname, u.document_id, u.primary_phone, "
            "u.secondary_phone, "
            "p.registration_date, p.last_login_at, p.status, "
            "(SELECT COUNT(*) FROM exams e WHERE e.user_id = u.id) AS exam_count "
            "FROM users u JOIN user_profiles p ON p.user_id = u.id "
            "WHERE u.account_role = 'user' ORDER BY p.registration_date DESC"
        ).fetchall()
        # Consulta las respuestas necesarias para calcular el rendimiento.
        performance_rows = get_db().execute(
            "SELECT e.user_id, e.id, e.requested_count, e.status, "
            "e.started_at, e.ended_at, q.id AS question_id, "
            "q.question_type, q.options_json, q.correct_answer_json, "
            "q.correct_option, a.response_json, a.selected_option "
            "FROM exams e JOIN exam_questions eq ON eq.exam_id = e.id "
            "JOIN questions q ON q.id = eq.question_id "
            "LEFT JOIN exam_answers a ON a.exam_id = e.id "
            "AND a.question_id = eq.question_id "
            "JOIN users u ON u.id = e.user_id "
            "WHERE u.account_role = 'user' AND e.status IN ('completed', 'expired')"
        ).fetchall()
        # Calcula el promedio global por estudiante.
        performance_by_user = summarize_user_performance(performance_rows)
        # Añade el rendimiento calculado a cada fila visible.
        student_rows = []
        for user in users:
            item = dict(user)
            item["average_score"] = performance_by_user.get(str(user["id"]))
            student_rows.append(item)
        # Lee los filtros y el orden solicitado desde la URL.
        search = request.args.get("search", "").strip()
        search_field = request.args.get("field", "all")
        sort = request.args.get("sort", "newest")
        # Limita los valores aceptados para evitar órdenes inválidos.
        if search_field not in {"all", "name", "username", "document", "performance"}:
            abort(400, "Campo de búsqueda no válido.")
        if sort not in {
            "newest",
            "oldest",
            "most_tests",
            "least_tests",
            "active",
            "inactive",
        }:
            abort(400, "Orden de estudiantes no válido.")
        # Filtra por el campo seleccionado y por rendimiento.
        if search:
            normalized_search = search.casefold()
            student_rows = [
                student
                for student in student_rows
                if student_matches_search(student, normalized_search, search_field)
            ]
        # Aplica el orden solicitado sin modificar la consulta base.
        sorters = {
            "newest": lambda student: (student["registration_date"], student["id"]),
            "oldest": lambda student: (student["registration_date"], student["id"]),
            "most_tests": lambda student: (
                student["exam_count"],
                student["registration_date"],
            ),
            "least_tests": lambda student: (
                student["exam_count"],
                -student["registration_date"],
            ),
            "active": lambda student: (
                student["status"] == "active",
                student["registration_date"],
            ),
            "inactive": lambda student: (
                student["status"] != "active",
                student["registration_date"],
            ),
        }
        student_rows.sort(
            key=sorters[sort],
            reverse=sort in {"newest", "most_tests", "active", "inactive"},
        )
        return render_template(
            "admin/users.html",
            users=student_rows,
            search=search,
            search_field=search_field,
            sort=sort,
        )

    @app.post("/admin/users")
    @admin_required
    def create_student():
        # Normaliza los datos enviados por el formulario administrativo.
        student = student_form_data(request.form)
        # Rechaza datos incompletos antes de escribir en la base de datos.
        error = validate_student_data(student)
        if error:
            flash(error, "error")
            return redirect(url_for("admin_users"))
        try:
            # Convierte teléfonos al formato internacional requerido por el esquema.
            student["primary_phone"] = normalize_phone_number(
                student["primary_phone"], required=True
            )
            student["secondary_phone"] = normalize_phone_number(
                student["secondary_phone"]
            )
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("admin_users"))
        db = get_db()
        try:
            # Crea el usuario y su perfil sin iniciar sesión como estudiante.
            create_student_account(db, student)
            db.commit()
        except psycopg2.IntegrityError:
            db.rollback()
            flash("Ese nombre de usuario o correo ya está registrado.", "error")
            return redirect(url_for("admin_users"))
        flash("Estudiante creado.", "success")
        return redirect(url_for("admin_users"))

    @app.get("/admin/users/<uuid:user_id>/performance")
    @admin_required
    def admin_user_performance(user_id):
        # Obtiene el estudiante antes de consultar sus pruebas.
        db = get_db()
        student = db.execute(
            "SELECT u.id, u.username, u.email, u.first_name, u.second_name, "
            "u.first_surname, u.second_surname, u.document_id, u.primary_phone, "
            "u.secondary_phone, p.registration_date, p.last_login_at, p.status "
            "FROM users u JOIN user_profiles p ON p.user_id = u.id "
            "WHERE u.id = %s AND u.account_role = 'user'",
            (str(user_id),),
        ).fetchone()
        if student is None:
            abort(404)
        # Valida la página solicitada antes de consultar los registros.
        try:
            page = int(request.args.get("page", "1"))
        except ValueError:
            abort(400, "Número de página no válido.")
        if page < 1:
            abort(400, "Número de página no válido.")
        # Cuenta todas las pruebas para mostrar el total y calcular la paginación.
        total_exams = db.execute(
            "SELECT COUNT(*) AS count FROM exams WHERE user_id = %s",
            (str(user_id),),
        ).fetchone()["count"]
        page_size = 12
        total_pages = max(1, (total_exams + page_size - 1) // page_size)
        page = min(page, total_pages)
        # Obtiene únicamente las pruebas de la página solicitada.
        exam_ids = [
            row["id"]
            for row in db.execute(
                "SELECT id FROM exams WHERE user_id = %s "
                "ORDER BY started_at DESC, id DESC LIMIT %s OFFSET %s",
                (str(user_id), page_size, (page - 1) * page_size),
            ).fetchall()
        ]
        # Consulta las respuestas de esas pruebas para calcular sus puntajes.
        rows = db.execute(
            "SELECT e.id, e.requested_count, e.status, e.started_at, e.ended_at, "
            "q.id AS question_id, q.question_type, q.options_json, "
            "q.correct_answer_json, "
            "q.correct_option, a.response_json, a.selected_option "
            "FROM exams e LEFT JOIN exam_questions eq ON eq.exam_id = e.id "
            "LEFT JOIN questions q ON q.id = eq.question_id "
            "LEFT JOIN exam_answers a ON a.exam_id = e.id "
            "AND a.question_id = eq.question_id "
            "WHERE e.id = ANY(%s) "
            "ORDER BY e.started_at DESC, e.id DESC, eq.position",
            (exam_ids,),
        ).fetchall()
        # Agrupa las respuestas por examen y calcula cada puntaje.
        exams = summarize_student_exams(rows)
        # Consulta todas las respuestas finalizadas para el rendimiento por tema.
        performance_rows = db.execute(
            "SELECT q.question_type, q.options_json, q.correct_answer_json, "
            "q.correct_option, a.response_json, a.selected_option, "
            "(SELECT domain_id FROM question_performance_domains "
            "WHERE question_id = q.id LIMIT 1) AS performance_domain, "
            "(SELECT eco_domain_id FROM question_eco_domains "
            "WHERE question_id = q.id LIMIT 1) AS eco_domain, "
            "(SELECT methodology_id FROM question_methodologies "
            "WHERE question_id = q.id LIMIT 1) AS methodology "
            "FROM exams e JOIN exam_questions eq ON eq.exam_id = e.id "
            "JOIN questions q ON q.id = eq.question_id "
            "LEFT JOIN exam_answers a ON a.exam_id = e.id "
            "AND a.question_id = eq.question_id "
            "WHERE e.user_id = %s AND e.status IN ('completed', 'expired')",
            (str(user_id),),
        ).fetchall()
        # Calcula el rendimiento acumulado por ruta y temática.
        route_performance = summarize_route_performance(performance_rows)
        # Consulta las respuestas de todas las pruebas finalizadas.
        completed_rows = db.execute(
            "SELECT e.id, e.requested_count, e.status, e.started_at, e.ended_at, "
            "q.id AS question_id, q.question_type, q.options_json, "
            "q.correct_answer_json, q.correct_option, a.response_json, "
            "a.selected_option FROM exams e "
            "JOIN exam_questions eq ON eq.exam_id = e.id "
            "JOIN questions q ON q.id = eq.question_id "
            "LEFT JOIN exam_answers a ON a.exam_id = e.id "
            "AND a.question_id = eq.question_id "
            "WHERE e.user_id = %s AND e.status IN ('completed', 'expired')",
            (str(user_id),),
        ).fetchall()
        completed_scores = summarize_student_exams(completed_rows)
        average_score = (
            round(
                sum(exam["score"] for exam in completed_scores)
                / len(completed_scores)
            )
            if completed_scores
            else None
        )
        return render_template(
            "admin/user_performance.html",
            student=student,
            exams=exams,
            average_score=average_score,
            completed_count=len(completed_scores),
            total_exams=total_exams,
            route_performance=route_performance,
            page=page,
            total_pages=total_pages,
        )

    @app.get("/admin/users/<uuid:user_id>/exams/<int:exam_id>/results")
    @admin_required
    def admin_exam_results(user_id, exam_id):
        # Verifica que la prueba pertenezca al estudiante seleccionado.
        db = get_db()
        exam = admin_student_exam(db, user_id, exam_id)
        if exam["status"] == "active":
            return redirect(url_for("admin_user_performance", user_id=user_id))
        # Consulta respuestas y claves para reproducir el resultado del estudiante.
        rows = db.execute(
            "SELECT q.question_type, q.options_json, q.correct_answer_json, "
            "q.correct_option, a.response_json, a.selected_option "
            "FROM exam_questions eq JOIN questions q ON q.id = eq.question_id "
            "LEFT JOIN exam_answers a ON a.exam_id = eq.exam_id "
            "AND a.question_id = eq.question_id WHERE eq.exam_id = %s "
            "ORDER BY eq.position",
            (exam_id,),
        ).fetchall()
        # Cuenta respuestas correctas, incorrectas y sin responder.
        counts = {
            "total": len(rows),
            "correct": 0,
            "incorrect": 0,
            "unanswered": 0,
        }
        for row in rows:
            response = (
                json.loads(row["response_json"])
                if row["response_json"] is not None
                else row["selected_option"]
            )
            if response is None:
                counts["unanswered"] += 1
                counts["incorrect"] += 1
            elif valid_single_choice_answer(
                row["question_type"],
                json.loads(
                    row["correct_answer_json"] or str(row["correct_option"])
                ),
                json.loads(row["options_json"]),
            ) and exam_response_is_correct(row):
                counts["correct"] += 1
            else:
                counts["incorrect"] += 1
        # Calcula el porcentaje global sobre las preguntas de la prueba.
        counts["score"] = (
            round(counts["correct"] * 100 / counts["total"])
            if counts["total"]
            else 0
        )
        # Obtiene datos del estudiante para identificar la vista administrativa.
        student = db.execute(
            "SELECT u.id, u.username, u.first_name, u.second_name, "
            "u.first_surname, u.second_surname FROM users u "
            "WHERE u.id = %s AND u.account_role = 'user'",
            (str(user_id),),
        ).fetchone()
        return render_template(
            "admin/exam_results.html",
            exam=exam,
            counts=counts,
            student=student,
        )

    @app.post("/admin/users/<uuid:user_id>/status")
    @admin_required
    def set_user_status(user_id):
        status = request.form.get("status")
        if status not in {"active", "inactive"}:
            abort(400, "Estado de usuario no válido.")
        result = get_db().execute(
            "UPDATE user_profiles SET status = %s "
            "WHERE user_id = %s AND user_id IN "
            "(SELECT id FROM users WHERE account_role = 'user')",
            (status, str(user_id)),
        )
        if result.rowcount != 1:
            abort(404)
        get_db().commit()
        flash("Estado del usuario actualizado.", "success")
        return redirect(url_for("admin_users"))

    @app.get("/admin/administrators")
    @owner_required
    def admin_administrators():
        administrators = get_db().execute(
            "SELECT u.id, u.first_name, u.second_name, u.first_surname, "
            "u.second_surname, u.document_id, u.primary_phone, u.secondary_phone, "
            "u.email, s.business_id, s.role, s.status, u.username "
            "FROM super_users s JOIN users u ON u.id = s.user_id "
            "WHERE s.role = 'Administrator' "
            "ORDER BY u.first_name, u.first_surname"
        ).fetchall()
        return render_template("admin/administrators.html", administrators=administrators)

    @app.post("/admin/administrators")
    @owner_required
    def create_administrator():
        username = request.form.get("username", "").strip()
        first_name = request.form.get("first_name", "").strip()
        second_name = request.form.get("second_name", "").strip()
        first_surname = request.form.get("first_surname", "").strip()
        second_surname = request.form.get("second_surname", "").strip()
        document_id = request.form.get("document_id", "").strip()
        primary_phone = request.form.get("primary_phone", "")
        secondary_phone = request.form.get("secondary_phone", "")
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirmation = request.form.get("confirmation", "")
        business_id = request.form.get("business_id", "").strip()
        age = request.form.get("age", type=int)
        if (
            not 3 <= len(username) <= 40
            or not first_name
            or not first_surname
            or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
            or len(password) < 10
            or password != confirmation
            or (age is not None and not 1 <= age <= 120)
        ):
            flash("Revisa los datos; la contraseña debe tener al menos 10 caracteres.", "error")
            return redirect(url_for("admin_administrators"))
        try:
            primary_phone = normalize_phone_number(primary_phone, required=True)
            secondary_phone = normalize_phone_number(secondary_phone)
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("admin_administrators"))
        db = get_db()
        try:
            create_superuser_account(
                db,
                username=username,
                first_name=first_name,
                second_name=second_name,
                first_surname=first_surname,
                second_surname=second_surname,
                document_id=document_id,
                primary_phone=primary_phone,
                secondary_phone=secondary_phone,
                email=email,
                password=password,
                role="Administrator",
                age=age,
                business_id=business_id,
            )
            db.commit()
        except psycopg2.IntegrityError:
            db.rollback()
            flash("Ese nombre de usuario o correo ya está registrado.", "error")
            return redirect(url_for("admin_administrators"))
        flash("Administrador creado.", "success")
        return redirect(url_for("admin_administrators"))

    @app.post("/admin/administrators/<uuid:admin_id>/status")
    @owner_required
    def set_administrator_status(admin_id):
        status = request.form.get("status")
        if status not in {"active", "inactive"}:
            abort(400, "Estado de administrador no válido.")
        result = get_db().execute(
            "UPDATE super_users SET status = %s "
            "WHERE user_id = %s AND role = 'Administrator'",
            (status, str(admin_id)),
        )
        if result.rowcount != 1:
            abort(404)
        get_db().commit()
        flash("Estado del administrador actualizado.", "success")
        return redirect(url_for("admin_administrators"))

    @app.post("/admin/administrators/<uuid:admin_id>/delete")
    @owner_required
    def delete_administrator(admin_id):
        result = get_db().execute(
            "DELETE FROM users WHERE id = "
            "(SELECT user_id FROM super_users WHERE user_id = %s "
            "AND role = 'Administrator') RETURNING id",
            (str(admin_id),),
        )
        if result.fetchone() is None:
            abort(404)
        get_db().commit()
        flash("Administrador eliminado.", "success")
        return redirect(url_for("admin_administrators"))

    @app.get("/admin/questions")
    @admin_required
    def admin_questions():
        db = get_db()
        search = request.args.get("search", "").strip()
        question_type = request.args.get("type", "").strip()
        status = request.args.get("status", "").strip()
        route = request.args.get("route", "all").strip()
        category = request.args.get("category", "").strip()
        if route not in {"all", "performance", "eco", "methodology"}:
            abort(400, "Ruta de clasificación no válida.")
        if question_type and question_type not in QUESTION_TYPES:
            abort(400, "Tipo de pregunta no válido.")
        if status not in {
            "",
            "active",
            "inactive",
            "pending",
            "approved",
            "rejected",
        }:
            abort(400, "Estado de banco no válido.")
        if category:
            route_config = PRACTICE_ROUTES.get(route)
            if route_config is None or category not in route_config["categories"]:
                abort(400, "Tema de clasificación no válido.")
        try:
            manual_page = int(request.args.get("manual_page", "1"))
            automated_page = int(request.args.get("automated_page", "1"))
        except ValueError:
            abort(400, "Número de página no válido.")
        if manual_page < 1 or automated_page < 1:
            abort(400, "Número de página no válido.")
        page_size = 10

        def build_filters(table_alias, bank_kind):
            conditions = []
            params = []
            if search:
                conditions.append(
                    f"LOWER({table_alias}.stem) LIKE LOWER(%s)"
                    if bank_kind == "manual"
                    else f"LOWER({table_alias}.question) LIKE LOWER(%s)"
                )
                params.append(f"%{search}%")
            if question_type:
                conditions.append("q.question_type = %s")
                params.append(question_type)
            if route != "all":
                route_config = PRACTICE_ROUTES[route]
                if category:
                    conditions.append(
                        f"EXISTS (SELECT 1 FROM {route_config['table']} category "
                        "WHERE category.question_id = b.question_id "
                        f"AND category.{route_config['column']} = %s)"
                    )
                    params.append(category)
                else:
                    conditions.append(
                        f"EXISTS (SELECT 1 FROM {route_config['table']} category "
                        "WHERE category.question_id = b.question_id)"
                    )
            if category and route == "all":
                abort(400, "Selecciona una ruta antes del tema.")
            return conditions, params

        manual_conditions, manual_params = build_filters("b", "manual")
        manual_conditions_extra = list(manual_conditions)
        manual_params_extra = list(manual_params)
        if status in {"active", "inactive"}:
            manual_conditions_extra.append(
                "(b.status = %s)"
            )
            manual_params_extra.append(status == "active")
        manual_where = (
            " WHERE " + " AND ".join(manual_conditions_extra)
            if manual_conditions_extra
            else ""
        )
        manual_count = db.execute(
            "SELECT COUNT(*) AS count FROM manual_question_bank b "
            "LEFT JOIN questions q ON q.id = b.question_id"
            f"{manual_where}",
            manual_params_extra,
        ).fetchone()["count"]
        manual_total_pages = max(1, (manual_count + page_size - 1) // page_size)
        manual_page = min(manual_page, manual_total_pages)
        manual_conditions_extra = list(manual_conditions)
        manual_params_extra = list(manual_params)
        if status in {"active", "inactive"}:
            manual_conditions_extra.append("b.status = %s")
            manual_params_extra.append(status == "active")
        manual_where = (
            " WHERE " + " AND ".join(manual_conditions_extra)
            if manual_conditions_extra
            else ""
        )
        manual_params_extra.extend(
            [page_size, (manual_page - 1) * page_size]
        )
        manual = db.execute(
            "SELECT b.id, b.question_id, b.stem AS question, b.added_at, "
            "CASE WHEN b.status THEN 'active' ELSE 'inactive' END AS status, "
            "q.question_type, NULL AS validation_status, q.active, "
            "(SELECT domain_id FROM question_performance_domains "
            "WHERE question_id = b.question_id LIMIT 1) AS performance_category, "
            "(SELECT eco_domain_id FROM question_eco_domains "
            "WHERE question_id = b.question_id LIMIT 1) AS eco_category, "
            "(SELECT methodology_id FROM question_methodologies "
            "WHERE question_id = b.question_id LIMIT 1) AS methodology_category "
            "FROM manual_question_bank b LEFT JOIN questions q ON q.id = b.question_id"
            f"{manual_where} "
            "ORDER BY b.added_at DESC, b.id DESC LIMIT %s OFFSET %s",
            manual_params_extra,
        ).fetchall()

        automated_conditions, automated_params = build_filters("b", "automated")
        automated_conditions_extra = list(automated_conditions)
        automated_params_extra = list(automated_params)
        if status in {"active", "inactive"}:
            automated_conditions_extra.append("b.status = %s")
            automated_params_extra.append("active" if status == "active" else "inactive")
        elif status in {"pending", "approved", "rejected"}:
            automated_conditions_extra.append("b.validation_status = %s")
            automated_params_extra.append(status)
        automated_where = (
            " WHERE " + " AND ".join(automated_conditions_extra)
            if automated_conditions_extra
            else ""
        )
        automated_count = db.execute(
            "SELECT COUNT(*) AS count FROM automated_question_bank b "
            "LEFT JOIN questions q ON q.id = b.question_id"
            f"{automated_where}",
            automated_params_extra,
        ).fetchone()["count"]
        automated_total_pages = max(
            1,
            (automated_count + page_size - 1) // page_size,
        )
        automated_page = min(automated_page, automated_total_pages)
        automated_params_extra.extend(
            [page_size, (automated_page - 1) * page_size]
        )
        automated = db.execute(
            "SELECT b.id, b.question_id, b.question, b.added_at, b.status, "
            "b.validation_status, q.question_type, q.active, "
            "(SELECT domain_id FROM question_performance_domains "
            "WHERE question_id = b.question_id LIMIT 1) AS performance_category, "
            "(SELECT eco_domain_id FROM question_eco_domains "
            "WHERE question_id = b.question_id LIMIT 1) AS eco_category, "
            "(SELECT methodology_id FROM question_methodologies "
            "WHERE question_id = b.question_id LIMIT 1) AS methodology_category "
            "FROM automated_question_bank b "
            "LEFT JOIN questions q ON q.id = b.question_id"
            f"{automated_where} "
            "ORDER BY b.added_at DESC, b.id DESC LIMIT %s OFFSET %s",
            automated_params_extra,
        ).fetchall()
        return render_template(
            "admin/questions.html",
            manual=manual,
            automated=automated,
            manual_count=manual_count,
            automated_count=automated_count,
            manual_page=manual_page,
            automated_page=automated_page,
            manual_total_pages=manual_total_pages,
            automated_total_pages=automated_total_pages,
            search=search,
            selected_type=question_type,
            selected_status=status,
            selected_route=route,
            selected_category=category,
            practice_routes=PRACTICE_ROUTES,
        )

    @app.route("/admin/questions/new", methods=["GET", "POST"])
    @admin_required
    def new_admin_question():
        kind = request.values.get("kind", "manual")
        # Las preguntas automáticas se cargan en bloque; no se capturan individualmente.
        if kind != "manual":
            abort(400, "Tipo de banco no válido.")
        if request.method == "POST":
            errors = save_admin_question(get_db(), kind)
            if errors:
                for error in errors:
                    flash(error, "error")
                return render_template(
                    "admin/question_form.html",
                    kind=kind,
                    question=None,
                    selected=admin_question_selections(),
                ), 400
            get_db().commit()
            flash("Pregunta agregada al banco.", "success")
            return redirect(url_for("admin_questions"))
        return render_template(
            "admin/question_form.html",
            kind=kind,
            question=None,
            selected={
                "axis": "",
                "value": "",
                "performance": [],
                "official": [],
                "methodology": [],
            },
        )

    @app.post("/admin/questions/import")
    @admin_required
    def import_automated_questions():
        # Obtiene el archivo enviado por el administrador.
        uploaded = request.files.get("questions_file")
        if uploaded is None or not uploaded.filename:
            flash("Selecciona un archivo JSON o XLSX.", "error")
            return redirect(url_for("admin_questions"))
        db = get_db()
        try:
            # Valida todo el archivo antes de ejecutar inserciones.
            questions = parse_automated_questions_file(uploaded)
            for question in questions:
                insert_imported_automated_question(db, question)
            db.commit()
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            KeyError,
            psycopg2.Error,
            ValueError,
            zipfile.BadZipFile,
        ) as error:
            db.rollback()
            flash(
                "No se pudo importar el archivo. Revisa los datos y los valores únicos.",
                "error",
            )
            return redirect(url_for("admin_questions"))
        flash(f"Se importaron {len(questions)} preguntas automáticas.", "success")
        return redirect(url_for("admin_questions"))

    @app.route("/admin/questions/<kind>/<int:bank_id>/edit", methods=["GET", "POST"])
    @admin_required
    def edit_admin_question(kind, bank_id):
        if kind not in {"manual", "automated"}:
            abort(404)
        table = f"{kind}_question_bank"
        db = get_db()
        bank_entry = db.execute(
            f"SELECT * FROM {table} WHERE id = %s", (bank_id,)
        ).fetchone()
        if bank_entry is None or bank_entry["question_id"] is None:
            abort(404)
        question = db.execute(
            "SELECT * FROM questions WHERE id = %s", (bank_entry["question_id"],)
        ).fetchone()
        if question is None:
            abort(404)
        if request.method == "POST":
            errors = save_admin_question(db, kind, bank_entry, question)
            if errors:
                for error in errors:
                    flash(error, "error")
                selected = admin_question_selections()
                question = question_form_values(question, selected)
                return render_template(
                    "admin/question_form.html",
                    kind=kind,
                    question=question,
                    selected=selected,
                ), 400
            db.commit()
            flash("Pregunta actualizada.", "success")
            return redirect(url_for("admin_questions"))
        tags = db.execute(
            "SELECT "
            "(SELECT domain_id FROM question_performance_domains "
            "WHERE question_id = q.id LIMIT 1) AS performance_domain, "
            "(SELECT eco_domain_id FROM question_eco_domains "
            "WHERE question_id = q.id LIMIT 1) AS eco_domain, "
            "(SELECT methodology_id FROM question_methodologies "
            "WHERE question_id = q.id LIMIT 1) AS methodology "
            "FROM questions q WHERE q.id = %s",
            (question["id"],),
        ).fetchone()
        selected = {
            "axis": "",
            "value": tags["performance_domain"] or "",
            "performance": [tags["performance_domain"]]
            if tags["performance_domain"]
            else [],
            "official": [tags["eco_domain"]] if tags["eco_domain"] else [],
            "methodology": [tags["methodology"]] if tags["methodology"] else [],
        }
        question = question_form_values(question, selected)
        return render_template(
            "admin/question_form.html",
            kind=kind,
            question=question,
            selected=selected,
        )

    @app.post("/admin/questions/<kind>/<int:bank_id>/status")
    @admin_required
    def set_admin_question_status(kind, bank_id):
        db = get_db()
        if kind == "manual":
            status = request.form.get("status")
            if status not in {"active", "inactive"}:
                abort(400, "Estado de pregunta no válido.")
            table = "manual_question_bank"
            validation_sql = ""
            active = status == "active"
        elif kind == "automated":
            validation = request.form.get("validation_status")
            if validation not in {"approved", "rejected"}:
                abort(400, "La validación debe ser aprobada o rechazada.")
            status = "active" if validation == "approved" else "inactive"
            table = "automated_question_bank"
            validation_sql = ", validation_status = %s"
            active = validation == "approved"
        else:
            abort(404)

        if kind == "manual":
            result = db.execute(
                f"UPDATE {table} SET status = %s WHERE id = %s RETURNING question_id",
                (active, bank_id),
            )
        else:
            result = db.execute(
                f"UPDATE {table} SET status = %s{validation_sql} "
                "WHERE id = %s RETURNING question_id",
                (status, request.form["validation_status"], bank_id),
            )
        entry = result.fetchone()
        if entry is None:
            abort(404)
        if entry["question_id"] is not None:
            db.execute(
                "UPDATE questions SET active = %s WHERE id = %s",
                (int(active), entry["question_id"]),
            )
        db.commit()
        message = "Estado y disponibilidad de la pregunta actualizados."
        # Las solicitudes AJAX reciben datos JSON y mantienen la página abierta.
        if (
            request.headers.get("X-Requested-With") == "XMLHttpRequest"
            or "application/json" in request.headers.get("Accept", "")
        ):
            if kind == "automated":
                return jsonify(
                    success=True,
                    validation=validation,
                    status=status,
                    available=active == 1,
                    message=message,
                )
            return jsonify(
                success=True,
                status=status,
                available=active == 1,
                message=message,
            )
        flash(message, "success")
        return redirect(url_for("admin_questions"))

    return app


def get_db():
    if "db" not in g:
        g.db = connect_database(current_app.config["DATABASE_CONFIG"])
    return g.db


def authenticated_account(db, user_id):
    return db.execute(
        "SELECT u.id, u.username, u.email, u.account_role, "
        "u.first_name, u.second_name, u.first_surname, u.second_surname, "
        "CASE WHEN u.account_role IN ('owner', 'admin') "
        "THEN COALESCE(s.status, 'inactive') "
        "ELSE COALESCE(p.status, 'inactive') END AS status "
        "FROM users u "
        "LEFT JOIN user_profiles p ON p.user_id = u.id "
        "LEFT JOIN super_users s ON s.user_id = u.id "
        "WHERE u.id = %s",
        (user_id,),
    ).fetchone()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        from flask import g as flask_g

        user_id = session.get("user_id")
        if user_id is None:
            return redirect(url_for("login", next=request.path))
        flask_g.user = authenticated_account(get_db(), user_id)
        if flask_g.user is None or flask_g.user["status"] != "active":
            session.clear()
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if g.user["account_role"] not in {"owner", "admin"}:
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def owner_required(view):
    @wraps(view)
    @admin_required
    def wrapped(*args, **kwargs):
        if g.user["account_role"] != "owner":
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def normalize_phone_number(value, *, required=False):
    phone = re.sub(r"[\s().-]", "", value or "")
    if not phone and not required:
        return None
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", phone):
        raise ValueError(
            "Ingresa un teléfono internacional con + código de país "
            "y entre 8 y 15 dígitos."
        )
    return phone


def student_form_data(form):
    # Extrae solo los campos permitidos para evitar persistir datos inesperados.
    return {
        "username": form.get("username", "").strip(),
        "first_name": form.get("first_name", "").strip(),
        "second_name": form.get("second_name", "").strip(),
        "first_surname": form.get("first_surname", "").strip(),
        "second_surname": form.get("second_surname", "").strip(),
        "document_id": form.get("document_id", "").strip(),
        "primary_phone": form.get("primary_phone", ""),
        "secondary_phone": form.get("secondary_phone", ""),
        "email": form.get("email", "").strip().lower(),
        "password": form.get("password", ""),
        "confirmation": form.get("confirmation", ""),
    }


def validate_student_data(student):
    # Valida identificadores, nombres, correo y contraseña antes de insertar.
    if not 3 <= len(student["username"]) <= 40:
        return "El nombre de usuario debe tener entre 3 y 40 caracteres."
    if not student["first_name"] or not student["first_surname"]:
        return "El primer nombre y el primer apellido son obligatorios."
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", student["email"]):
        return "Ingresa un correo electrónico válido."
    if len(student["password"]) < 10:
        return "La contraseña debe tener al menos 10 caracteres."
    if student["password"] != student["confirmation"]:
        return "Las contraseñas no coinciden."
    return None


def create_student_account(db, student):
    # Inserta una cuenta normal y su perfil; nunca asigna rol privilegiado.
    created_at = time.time()
    account = db.execute(
        "INSERT INTO users "
        "(username, email, password_hash, created_at, first_name, "
        "second_name, first_surname, second_surname, document_id, "
        "primary_phone, secondary_phone) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "RETURNING id",
        (
            student["username"],
            student["email"],
            generate_password_hash(student["password"]),
            created_at,
            student["first_name"],
            student["second_name"] or None,
            student["first_surname"],
            student["second_surname"] or None,
            student["document_id"] or None,
            student["primary_phone"],
            student["secondary_phone"],
        ),
    ).fetchone()
    db.execute(
        "INSERT INTO user_profiles "
        "(user_id, email, registration_date) VALUES (%s, %s, %s)",
        (account["id"], student["email"], created_at),
    )
    return account["id"]


def summarize_user_performance(rows):
    # Agrupa las respuestas por prueba antes de calcular promedios.
    exams = summarize_student_exams(rows)
    # Acumula los puntajes de cada estudiante.
    scores_by_user = {}
    for exam in exams:
        user_id = str(exam["user_id"])
        scores_by_user.setdefault(user_id, []).append(exam["score"])
    # Devuelve el promedio global redondeado por estudiante.
    return {
        user_id: round(sum(scores) / len(scores))
        for user_id, scores in scores_by_user.items()
    }


def student_matches_search(student, search, field):
    # Construye el texto visible de nombre y datos de identificación.
    full_name = " ".join(
        value
        for value in (
            student["first_name"],
            student["second_name"],
            student["first_surname"],
            student["second_surname"],
        )
        if value
    )
    # Compara el término con el campo solicitado.
    searchable = {
        "name": full_name,
        "username": student["username"],
        "document": student["document_id"] or "",
        "performance": (
            f"{student['average_score']}%"
            if student["average_score"] is not None
            else "sin rendimiento"
        ),
    }
    if field == "all":
        return any(search in value.casefold() for value in searchable.values())
    return search in searchable[field].casefold()


def create_superuser_account(
    db,
    *,
    username,
    first_name,
    second_name="",
    first_surname,
    second_surname="",
    document_id="",
    primary_phone,
    secondary_phone=None,
    email,
    password,
    role,
    age=None,
    business_id="",
):
    account_role = "owner" if role == "Owner" else "admin"
    created_at = time.time()
    account = db.execute(
        "INSERT INTO users "
        "(username, email, password_hash, created_at, account_role, first_name, "
        "second_name, first_surname, second_surname, document_id, primary_phone, "
        "secondary_phone) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            username,
            email,
            generate_password_hash(password),
            created_at,
            account_role,
            first_name,
            second_name or None,
            first_surname,
            second_surname or None,
            document_id or None,
            primary_phone,
            secondary_phone,
        ),
    ).fetchone()
    user_id = account["id"]
    db.execute(
        "INSERT INTO user_profiles "
        "(user_id, age, registration_date, email) VALUES (%s, %s, %s, %s)",
        (user_id, age, created_at, email),
    )
    db.execute(
        "INSERT INTO super_users "
        "(user_id, business_id, role, status) "
        "VALUES (%s, %s, %s, 'active')",
        (user_id, business_id, role),
    )
    return user_id


def admin_question_selections():
    performance = request.form.get("performance_domain", "")
    official = request.form.get("eco_domain", "")
    methodology = request.form.get("methodology", "")
    return {
        "axis": "",
        "value": performance,
        "category_type": "performance_domain",
        "official": [official] if official else [],
        "methodology": [methodology] if methodology else [],
        "performance": [performance] if performance else [],
    }


def parse_automated_questions_file(uploaded):
    # Limita el formato a archivos JSON o XLSX.
    extension = os.path.splitext(uploaded.filename)[1].lower()
    if extension not in {".json", ".xlsx"}:
        raise ValueError("El archivo debe tener extensión JSON o XLSX.")
    # Convierte JSON o XLSX a una lista común de registros.
    if extension == ".json":
        # Lee JSON como texto UTF-8, admitiendo BOM inicial.
        text = uploaded.stream.read().decode("utf-8-sig")
        payload = json.loads(text)
        records = payload.get("questions", payload) if isinstance(payload, dict) else payload
        if not isinstance(records, list):
            raise ValueError("El JSON debe contener una lista de preguntas.")
    else:
        # Lee el formato XLSX con XML y ZIP, sin dependencias externas.
        rows = read_xlsx_rows(uploaded.stream)
        if not rows:
            raise ValueError("El archivo XLSX no contiene preguntas.")
        headers = [
            str(value).strip() if value is not None else ""
            for value in rows[0]
        ]
        if not headers or any(not header for header in headers):
            raise ValueError("La primera fila XLSX debe contener todos los encabezados.")
        records = []
        for row in rows[1:]:
            if not any(value not in (None, "") for value in row):
                continue
            records.append(
                {
                    header: value
                    for header, value in zip(headers, row)
                }
            )
        if not records:
            raise ValueError("El archivo XLSX no contiene preguntas.")
    if not records:
        raise ValueError("El archivo no contiene preguntas.")
    # Normaliza y valida todas las filas antes de insertar.
    return [
        normalize_imported_automated_question(record, index)
        for index, record in enumerate(records, start=1)
    ]


def read_xlsx_rows(stream):
    # Obtiene textos compartidos y la ruta de la primera hoja del archivo XLSX.
    spreadsheet_namespace = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    relationship_namespace = (
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    )
    package_namespace = (
        "http://schemas.openxmlformats.org/package/2006/relationships"
    )
    with zipfile.ZipFile(stream) as archive:
        shared_strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared_root = ElementTree.fromstring(
                archive.read("xl/sharedStrings.xml")
            )
            for item in shared_root.findall(
                f"{{{spreadsheet_namespace}}}si"
            ):
                shared_strings.append(
                    "".join(
                        text.text or ""
                        for text in item.iter(
                            f"{{{spreadsheet_namespace}}}t"
                        )
                    )
                )
        workbook_root = ElementTree.fromstring(archive.read("xl/workbook.xml"))
        relationships_root = ElementTree.fromstring(
            archive.read("xl/_rels/workbook.xml.rels")
        )
        relationships = {
            relationship.attrib["Id"]: relationship.attrib["Target"]
            for relationship in relationships_root.findall(
                f"{{{package_namespace}}}Relationship"
            )
        }
        first_sheet = workbook_root.find(
            f".//{{{spreadsheet_namespace}}}sheet"
        )
        if first_sheet is None:
            raise ValueError("El archivo XLSX no contiene hojas.")
        relationship_id = first_sheet.attrib[
            f"{{{relationship_namespace}}}id"
        ]
        sheet_path = relationships[relationship_id].lstrip("/")
        if not sheet_path.startswith("xl/"):
            sheet_path = f"xl/{sheet_path}"
        sheet_root = ElementTree.fromstring(archive.read(sheet_path))
    # Convierte celdas XLSX a filas con valores nativos.
    rows = []
    for row in sheet_root.findall(
        f".//{{{spreadsheet_namespace}}}sheetData/"
        f"{{{spreadsheet_namespace}}}row"
    ):
        values = {}
        for cell in row.findall(f"{{{spreadsheet_namespace}}}c"):
            reference = cell.attrib.get("r", "")
            column_letters = re.match(r"[A-Z]+", reference)
            if column_letters is None:
                continue
            column_index = 0
            for letter in column_letters.group():
                column_index = column_index * 26 + ord(letter) - ord("A") + 1
            column_index -= 1
            cell_type = cell.attrib.get("t")
            if cell_type == "inlineStr":
                value = "".join(
                    text.text or ""
                    for text in cell.iter(
                        f"{{{spreadsheet_namespace}}}t"
                    )
                )
            else:
                value_element = cell.find(
                    f"{{{spreadsheet_namespace}}}v"
                )
                value = (
                    value_element.text
                    if value_element is not None
                    else None
                )
                if cell_type == "s" and value is not None:
                    value = shared_strings[int(value)]
                elif cell_type == "b" and value is not None:
                    value = value == "1"
                elif value is not None and "." not in value:
                    try:
                        value = int(value)
                    except ValueError:
                        pass
            values[column_index] = value
        if values:
            rows.append(
                [
                    values.get(column_index)
                    for column_index in range(max(values) + 1)
                ]
            )
    return rows


def parse_imported_options(value):
    # Admite listas JSON, textos separados por punto vertical o líneas.
    if isinstance(value, list):
        options = value
    elif isinstance(value, str):
        stripped = value.strip()
        try:
            parsed = json.loads(stripped)
            options = parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            options = stripped.split("|") if "|" in stripped else stripped.splitlines()
    else:
        options = []
    return [str(option).strip() for option in options if str(option).strip()]


def parse_imported_answers(value, option_count, question_type):
    # Admite índices 1-based, letras o listas JSON.
    if isinstance(value, str):
        stripped = value.strip()
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = stripped.split("|") if "|" in stripped else stripped.splitlines()
    else:
        parsed = value
    if not isinstance(parsed, list):
        parsed = [parsed]
    answers = []
    for raw_answer in parsed:
        answer_text = str(raw_answer).strip().upper()
        if answer_text.isdigit():
            answer_index = int(answer_text) - 1
        elif len(answer_text) == 1 and "A" <= answer_text <= "Z":
            answer_index = ord(answer_text) - ord("A")
        else:
            raise ValueError("Las respuestas correctas deben usar números o letras.")
        if not 0 <= answer_index < option_count:
            raise ValueError("Una respuesta correcta está fuera de las opciones.")
        answers.append(answer_index)
    if question_type == "multiple_choice" and len(answers) != 1:
        raise ValueError("Multiple Choice requiere una única respuesta correcta.")
    if question_type == "multiple_responses" and not 2 <= len(answers) <= 3:
        raise ValueError("Multiple Responses requiere dos o tres respuestas correctas.")
    if len(answers) != len(set(answers)):
        raise ValueError("Las respuestas correctas no pueden repetirse.")
    return answers[0] if question_type == "multiple_choice" else answers


def normalize_imported_automated_question(record, position):
    # Exige un registro de objeto con los datos mínimos.
    if not isinstance(record, dict):
        raise ValueError(f"Pregunta {position}: el registro debe ser un objeto.")
    question_type = str(record.get("question_type", "")).strip()
    prompt = str(record.get("prompt", "")).strip()
    explanation = str(record.get("explanation", "")).strip()
    options = parse_imported_options(record.get("options"))
    performance_domain = str(record.get("performance_domain", "")).strip()
    eco_domain = str(record.get("eco_domain", "")).strip()
    methodology = str(record.get("methodology", "")).strip()
    if question_type not in {"multiple_choice", "multiple_responses"}:
        raise ValueError(
            f"Pregunta {position}: solo se permiten Multiple Choice y Multiple Responses."
        )
    if not prompt or not explanation:
        raise ValueError(f"Pregunta {position}: faltan pregunta o explicación.")
    if len(options) != 4:
        raise ValueError(f"Pregunta {position}: se requieren exactamente cuatro opciones.")
    correct_answers = record.get("correct_answers")
    if correct_answers is None:
        correct_answers = record.get("correct_answer")
    correct_answer = parse_imported_answers(
        correct_answers, len(options), question_type
    )
    if performance_domain not in PERFORMANCE_DOMAINS:
        raise ValueError(f"Pregunta {position}: dominio de desempeño no válido.")
    if eco_domain not in ECO_DOMAINS:
        raise ValueError(f"Pregunta {position}: dominio ECO no válido.")
    if methodology not in METHODOLOGIES:
        raise ValueError(f"Pregunta {position}: enfoque de desarrollo no válido.")
    # Devuelve una estructura lista para insertar en una sola transacción.
    return {
        "prompt": prompt,
        "question_type": question_type,
        "options": options,
        "correct_answer": correct_answer,
        "explanation": explanation,
        "performance_domain": performance_domain,
        "eco_domain": eco_domain,
        "methodology": methodology,
    }


def insert_imported_automated_question(db, question):
    # Construye la configuración compatible con el examinador.
    interaction_config = question_interaction_config(
        question["question_type"],
        question["prompt"],
        question["options"],
        question["correct_answer"],
        {},
    )
    # Inserta la pregunta base con estado desactivado.
    inserted = db.execute(
        "INSERT INTO questions "
        "(prompt, options_json, option_feedback_json, correct_option, "
        "question_type, content_json, correct_answer_json, explanation, "
        "source_type, active, created_at) "
        "VALUES (%s, %s, %s, %s, %s, '{}', %s, %s, 'automated', 0, %s) "
        "RETURNING id",
        (
            question["prompt"],
            json.dumps(question["options"], ensure_ascii=False),
            json.dumps(
                [question["explanation"] for _ in question["options"]],
                ensure_ascii=False,
            ),
            question["correct_answer"]
            if isinstance(question["correct_answer"], int)
            else 0,
            question["question_type"],
            json.dumps(question["correct_answer"], ensure_ascii=False),
            question["explanation"],
            time.time(),
        ),
    ).fetchone()
    question_id = inserted["id"]
    # Inserta los tres tags obligatorios.
    db.execute(
        "INSERT INTO question_performance_domains VALUES (%s, %s)",
        (question_id, question["performance_domain"]),
    )
    db.execute(
        "INSERT INTO question_methodologies VALUES (%s, %s)",
        (question_id, question["methodology"]),
    )
    db.execute(
        "INSERT INTO question_eco_domains VALUES (%s, %s)",
        (question_id, question["eco_domain"]),
    )
    # Guarda la entrada automática pendiente de aprobación.
    db.execute(
        "INSERT INTO automated_question_bank "
        "(question_id, question, official_domains_json, "
        "methodological_approaches_json, performance_domains_json, answer, "
        "feedback, added_at, validation_status, status, interaction_config) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending', 'inactive', %s::jsonb)",
        (
            question_id,
            question["prompt"],
            json.dumps([question["eco_domain"]]),
            json.dumps([question["methodology"]]),
            json.dumps([question["performance_domain"]]),
            json.dumps(question["correct_answer"], ensure_ascii=False),
            question["explanation"],
            time.time(),
            json.dumps(interaction_config, ensure_ascii=False),
        ),
    )


def question_form_values(question, selected):
    item = dict(question)
    item["options_text"] = "\n".join(json.loads(item["options_json"]))
    item["question_type"] = item.get("question_type", "multiple_choice")
    item["content"] = json.loads(item.get("content_json", "{}"))
    item["alt_text"] = item["content"].get("alt_text", "")
    item["correct_answer"] = json.loads(item.get("correct_answer_json", "0"))
    item["correct_option"] = (
        item["correct_answer"] + 1 if type(item["correct_answer"]) is int else ""
    )
    item["case_questions"] = item["content"].get("questions", [])
    item["case_question_count"] = max(3, min(5, len(item["case_questions"]) or 3))
    for index in range(5):
        child = item["case_questions"][index] if index < len(item["case_questions"]) else {}
        item[f"case_prompt_{index + 1}"] = child.get("prompt", "")
        item[f"case_options_{index + 1}"] = "\n".join(child.get("options", []))
        item[f"case_correct_{index + 1}"] = (
            child.get("correct_option", 0) + 1 if child else ""
        )
    item["drag_items"] = item["options_text"]
    item["drag_targets"] = "\n".join(item["content"].get("targets", []))
    item["drag_matches"] = "\n".join(
        str(value + 1) for value in item["correct_answer"]
    ) if isinstance(item["correct_answer"], list) else ""
    item["correct_options"] = "\n".join(
        str(value + 1) for value in item["correct_answer"]
    ) if isinstance(item["correct_answer"], list) else ""
    hotspot = item["content"].get("hotspot", {})
    item["hotspot_x"] = hotspot.get("x", "")
    item["hotspot_y"] = hotspot.get("y", "")
    item["hotspot_width"] = hotspot.get("width", "")
    item["hotspot_height"] = hotspot.get("height", "")
    if request.method == "POST":
        item["prompt"] = request.form.get("prompt", item["prompt"])
        item["options_text"] = request.form.get("options", item["options_text"])
        item["question_type"] = request.form.get("question_type", item["question_type"])
        item["case_question_count"] = request.form.get(
            "case_question_count", item["case_question_count"]
        )
        item["correct_option"] = request.form.get(
            "correct_option", item["correct_option"]
        )
        item["correct_options"] = request.form.get("correct_options", item["correct_options"])
        item["drag_items"] = request.form.get("drag_items", item["drag_items"])
        item["drag_targets"] = request.form.get("drag_targets", item["drag_targets"])
        item["drag_matches"] = request.form.get("drag_matches", item["drag_matches"])
        for index in range(5):
            for key in ("prompt", "options", "correct"):
                form_key = f"case_{key}_{index + 1}"
                item[form_key] = request.form.get(form_key, item.get(form_key, ""))
        for key in ("x", "y", "width", "height"):
            item[f"hotspot_{key}"] = request.form.get(
                f"hotspot_{key}", item[f"hotspot_{key}"]
            )
        item["explanation"] = request.form.get("explanation", item["explanation"])
        item["alt_text"] = request.form.get("alt_text", item["alt_text"])
    item["selected"] = selected
    return item


def save_admin_question(db, kind, bank_entry=None, existing_question=None):
    values = request.form
    prompt = values.get("prompt", "").strip()
    explanation = values.get("explanation", "").strip()
    question_type = values.get("question_type", "")
    selected = admin_question_selections()
    errors = []
    if not prompt or not explanation:
        errors.append("La pregunta y su retroalimentación son obligatorias.")
    if question_type not in QUESTION_TYPES:
        errors.append("Selecciona un tipo de pregunta válido.")
    if kind == "automated" and question_type not in {
        "multiple_choice",
        "multiple_responses",
    }:
        errors.append(
            "Las preguntas automáticas solo pueden ser Multiple Choice "
            "o Multiple Responses."
        )
    if (
        len(selected["performance"]) != 1
        or selected["performance"][0] not in PERFORMANCE_DOMAINS
        or len(selected["official"]) != 1
        or selected["official"][0] not in ECO_DOMAINS
        or len(selected["methodology"]) != 1
        or selected["methodology"][0] not in METHODOLOGIES
    ):
        errors.append("Selecciona un tag válido en cada uno de los tres ejes.")

    options = []
    content = {}
    correct_answer = 0
    correct_option = 0
    if question_type in {"multiple_choice", "visual_based", "multiple_responses", "pull_down"}:
        options = [line.strip() for line in values.get("options", "").splitlines() if line.strip()]
        if len(options) < 2:
            errors.append("Agrega al menos dos opciones de respuesta, una por línea.")
        if question_type in {"multiple_choice", "visual_based", "multiple_responses"} and len(options) != 4:
            errors.append("Este tipo de pregunta requiere exactamente cuatro opciones.")
        if question_type == "multiple_responses":
            correct_answer = parse_option_indexes(values.get("correct_options", ""), len(options), errors)
            if not 2 <= len(correct_answer) <= 3:
                errors.append("Multiple Responses requiere dos o tres respuestas correctas.")
        elif question_type == "pull_down":
            blank_count = prompt.count("[[blank]]")
            correct_answer = parse_option_indexes(
                values.get("correct_options", ""),
                len(options),
                errors,
                allow_duplicates=True,
            )
            if blank_count < 1 or blank_count != len(correct_answer):
                errors.append("Usa un marcador [[blank]] por cada respuesta correcta del párrafo.")
            content["prompt_parts"] = prompt.split("[[blank]]")
        else:
            try:
                correct_option = int(values.get("correct_option", "")) - 1
            except ValueError:
                correct_option = -1
            if not 0 <= correct_option < len(options):
                errors.append("El número de respuesta correcta no coincide con las opciones.")
            correct_answer = correct_option
    elif question_type == "case_set":
        children = []
        for index in range(1, 6):
            child_prompt = values.get(f"case_prompt_{index}", "").strip()
            child_options = [
                line.strip()
                for line in values.get(f"case_options_{index}", "").splitlines()
                if line.strip()
            ]
            child_correct_raw = values.get(f"case_correct_{index}", "").strip()
            if not child_prompt and not child_options and not child_correct_raw:
                continue
            if not child_prompt or len(child_options) != 4:
                errors.append(f"Completa la pregunta {index} del caso con cuatro opciones.")
                continue
            try:
                child_correct = int(child_correct_raw) - 1
            except ValueError:
                child_correct = -1
            if not 0 <= child_correct < len(child_options):
                errors.append(f"Indica una respuesta correcta válida para la pregunta {index}.")
                continue
            children.append(
                {
                    "prompt": child_prompt,
                    "options": child_options,
                    "correct_option": child_correct,
                }
            )
        if not 3 <= len(children) <= 5:
            errors.append("Un Case/Scenario Set debe incluir entre 3 y 5 preguntas completas.")
        content["questions"] = children
        correct_answer = [child["correct_option"] for child in children]
    elif question_type == "drag_drop":
        options = [line.strip() for line in values.get("drag_items", "").splitlines() if line.strip()]
        targets = [line.strip() for line in values.get("drag_targets", "").splitlines() if line.strip()]
        correct_answer = parse_option_indexes(values.get("drag_matches", ""), len(targets), errors)
        if (
            len(options) < 2
            or len(targets) < 2
            or len(options) != len(targets)
            or len(options) != len(correct_answer)
            or set(correct_answer) != set(range(len(targets)))
        ):
            errors.append(
                "Agrega igual número de conceptos y destinos, con una correspondencia "
                "única y válida para cada elemento."
            )
        content["targets"] = targets
    elif question_type == "hotspot":
        uploaded = request.files.get("image")
        existing_content = {}
        if existing_question is not None:
            existing_content = json.loads(existing_question.get("content_json") or "{}")
        image_path = existing_content.get("image_path")
        if uploaded and uploaded.filename:
            extension = os.path.splitext(uploaded.filename)[1].lower()
            if extension not in {".png", ".jpg", ".jpeg", ".webp"}:
                errors.append("La imagen del hotspot debe ser PNG, JPG o WebP.")
            elif not supported_image_upload(uploaded, extension):
                errors.append("El archivo no coincide con el formato de imagen indicado.")
            else:
                image_path = f"uploads/questions/{secrets.token_hex(16)}{extension}"
                content["uploaded_image"] = uploaded
        if not image_path and "uploaded_image" not in content:
            errors.append("Sube una imagen para la pregunta Hotspot.")
        try:
            hotspot = {
                key: float(values.get(f"hotspot_{key}", ""))
                for key in ("x", "y", "width", "height")
            }
            if (
                hotspot["x"] < 0 or hotspot["y"] < 0
                or hotspot["width"] <= 0 or hotspot["height"] <= 0
                or hotspot["x"] + hotspot["width"] > 100
                or hotspot["y"] + hotspot["height"] > 100
            ):
                raise ValueError
        except ValueError:
            errors.append("Define una zona Hotspot válida en porcentajes (0 a 100).")
            hotspot = {}
        try:
            image_width = int(values.get("hotspot_image_width", ""))
            image_height = int(values.get("hotspot_image_height", ""))
            if image_width <= 0 or image_height <= 0:
                raise ValueError
        except ValueError:
            errors.append("No se pudieron determinar las dimensiones de la imagen Hotspot.")
            image_width = image_height = 0
        content["image_path"] = image_path
        content["hotspot"] = hotspot
        content["image_dimensions"] = {
            "width": image_width,
            "height": image_height,
        }
        content["hotspot_pixels"] = {
            "x_min": hotspot.get("x", 0) * image_width / 100,
            "y_min": hotspot.get("y", 0) * image_height / 100,
            "x_max": (hotspot.get("x", 0) + hotspot.get("width", 0)) * image_width / 100,
            "y_max": (hotspot.get("y", 0) + hotspot.get("height", 0)) * image_height / 100,
        }
        correct_answer = hotspot

    if question_type == "visual_based":
        existing_content = (
            json.loads(existing_question.get("content_json") or "{}")
            if existing_question is not None
            else {}
        )
        image_path = existing_content.get("image_path")
        uploaded = request.files.get("image")
        if uploaded and uploaded.filename:
            extension = os.path.splitext(uploaded.filename)[1].lower()
            if extension not in {".png", ".jpg", ".jpeg", ".webp"}:
                errors.append("La imagen del reactivo debe ser PNG, JPG o WebP.")
            elif not supported_image_upload(uploaded, extension):
                errors.append("El archivo no coincide con el formato de imagen indicado.")
            else:
                image_path = f"uploads/questions/{secrets.token_hex(16)}{extension}"
                content["uploaded_image"] = uploaded
        if not image_path and "uploaded_image" not in content:
            errors.append("Sube una imagen para la pregunta Visual-Based.")
        content["image_path"] = image_path

    if errors:
        return errors

    if question_type in {"visual_based", "hotspot"}:
        content["alt_text"] = values.get("alt_text", "").strip() or prompt
    uploaded = content.pop("uploaded_image", None)
    if uploaded:
        image_directory = os.path.join(current_app.static_folder, "uploads", "questions")
        os.makedirs(image_directory, exist_ok=True)
        uploaded.save(os.path.join(current_app.static_folder, content["image_path"]))
    interaction_config = question_interaction_config(
        question_type, prompt, options, correct_answer, content
    )
    option_feedback = [explanation for _ in options]
    answer = json.dumps(correct_answer, ensure_ascii=False)
    active = int(
        kind == "manual"
        and (
            bank_entry is None
            or bank_entry["status"] is True
            or bank_entry["status"] == "active"
        )
    )
    source_type = "general" if kind == "manual" else "automated"
    if existing_question is None:
        question = db.execute(
            "INSERT INTO questions "
            "(prompt, options_json, option_feedback_json, correct_option, "
            "question_type, content_json, correct_answer_json, explanation, "
            "source_type, active, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                prompt,
                json.dumps(options, ensure_ascii=False),
                json.dumps(option_feedback, ensure_ascii=False),
                correct_option,
                question_type,
                json.dumps(content, ensure_ascii=False),
                json.dumps(correct_answer, ensure_ascii=False),
                explanation,
                source_type,
                active,
                time.time(),
            ),
        ).fetchone()
        question_id = question["id"]
        db.execute(
            "INSERT INTO question_performance_domains VALUES (%s, %s)",
            (question_id, selected["performance"][0]),
        )
        db.execute(
            "INSERT INTO question_methodologies VALUES (%s, %s)",
            (question_id, selected["methodology"][0]),
        )
        db.execute(
            "INSERT INTO question_eco_domains VALUES (%s, %s)",
            (question_id, selected["official"][0]),
        )
        table = f"{kind}_question_bank"
        if kind == "automated":
            db.execute(
                f"INSERT INTO {table} "
                "(question_id, question, official_domains_json, "
                "methodological_approaches_json, performance_domains_json, answer, "
                "feedback, added_at, status, interaction_config) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
                (
                    question_id,
                    prompt,
                    json.dumps(selected["official"]),
                    json.dumps(selected["methodology"]),
                    json.dumps(selected["performance"]),
                    answer,
                    explanation,
                    time.time(),
                    "inactive",
                    json.dumps(interaction_config, ensure_ascii=False),
                ),
            )
            db.execute(
                "UPDATE automated_question_bank SET validation_status = 'pending' "
                "WHERE question_id = %s",
                (question_id,),
            )
        else:
            db.execute(
                "INSERT INTO manual_question_bank "
                "(question_id, stem, options, correct_answer, category_type, "
                "category_value, interaction_config, feedback, added_at, status) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, TRUE)",
                (
                    question_id,
                    prompt,
                    json.dumps(
                        {chr(65 + index): option for index, option in enumerate(options)},
                        ensure_ascii=False,
                    ),
                    format_bank_answer(question_type, correct_answer),
                    selected["category_type"],
                    selected["value"],
                    json.dumps(interaction_config, ensure_ascii=False),
                    explanation,
                    time.time(),
                ),
            )
        return []

    question_id = existing_question["id"]
    db.execute(
        "UPDATE questions SET prompt = %s, options_json = %s, "
        "option_feedback_json = %s, correct_option = %s, question_type = %s, "
        "content_json = %s, correct_answer_json = %s, explanation = %s, "
        "active = %s WHERE id = %s",
        (
            prompt,
            json.dumps(options, ensure_ascii=False),
            json.dumps(option_feedback, ensure_ascii=False),
            correct_option,
            question_type,
            json.dumps(content, ensure_ascii=False),
            json.dumps(correct_answer, ensure_ascii=False),
            explanation,
            active,
            question_id,
        ),
    )
    db.execute("DELETE FROM question_performance_domains WHERE question_id = %s", (question_id,))
    db.execute("DELETE FROM question_methodologies WHERE question_id = %s", (question_id,))
    db.execute("DELETE FROM question_eco_domains WHERE question_id = %s", (question_id,))
    db.execute(
        "INSERT INTO question_performance_domains VALUES (%s, %s)",
        (question_id, selected["performance"][0]),
    )
    db.execute(
        "INSERT INTO question_methodologies VALUES (%s, %s)",
        (question_id, selected["methodology"][0]),
    )
    db.execute(
        "INSERT INTO question_eco_domains VALUES (%s, %s)",
        (question_id, selected["official"][0]),
    )
    table = f"{kind}_question_bank"
    if kind == "manual":
        db.execute(
            f"UPDATE {table} SET stem = %s, options = %s::jsonb, "
            "correct_answer = %s, category_type = %s, category_value = %s, "
            "interaction_config = %s::jsonb, feedback = %s WHERE id = %s",
            (
                prompt,
                json.dumps(
                    {chr(65 + index): option for index, option in enumerate(options)},
                    ensure_ascii=False,
                ),
                format_bank_answer(question_type, correct_answer),
                selected["category_type"],
                selected["value"],
                json.dumps(interaction_config, ensure_ascii=False),
                explanation,
                bank_entry["id"],
            ),
        )
    else:
        db.execute(
            f"UPDATE {table} SET question = %s, official_domains_json = %s, "
            "methodological_approaches_json = %s, performance_domains_json = %s, "
            "answer = %s, feedback = %s, status = 'inactive', interaction_config = %s::jsonb, "
            "validation_status = 'pending' WHERE id = %s",
            (
                prompt,
                json.dumps(selected["official"]),
                json.dumps(selected["methodology"]),
                json.dumps(selected["performance"]),
                answer,
                explanation,
                json.dumps(interaction_config, ensure_ascii=False),
                bank_entry["id"],
            ),
        )
    return []


def format_bank_answer(question_type, correct_answer):
    if question_type in {"multiple_choice", "visual_based"}:
        return chr(65 + correct_answer) if isinstance(correct_answer, int) else ""
    if question_type == "multiple_responses":
        return ",".join(chr(65 + index) for index in correct_answer)
    return {
        "case_set": "CASE_SET",
        "drag_drop": "DRAG_DROP",
        "hotspot": "HOTSPOT",
        "pull_down": "PULL_DOWN",
    }.get(question_type, "")


def question_interaction_config(question_type, prompt, options, correct_answer, content):
    def option_map(values):
        return {
            chr(65 + index): value
            for index, value in enumerate(values)
        }

    if question_type == "case_set":
        return {
            "case_text": prompt,
            "sub_questions": [
                {
                    "sub_id": index,
                    "stem": child["prompt"],
                    "options": option_map(child["options"]),
                    "correct_answer": chr(65 + child["correct_option"]),
                }
                for index, child in enumerate(content["questions"], start=1)
            ],
        }
    if question_type in {"visual_based", "hotspot"}:
        hotspot = content.get("hotspot_pixels", content.get("hotspot", {}))
        target_area = (
            {
                "x_min": hotspot.get("x_min", hotspot.get("x", 0)),
                "y_min": hotspot.get("y_min", hotspot.get("y", 0)),
                "x_max": hotspot.get(
                    "x_max", hotspot.get("x", 0) + hotspot.get("width", 0)
                ),
                "y_max": hotspot.get(
                    "y_max", hotspot.get("y", 0) + hotspot.get("height", 0)
                ),
            }
            if question_type == "hotspot"
            else {}
        )
        return {
            "media_url": f"/static/{content.get('image_path', '')}",
            "alt_text": content.get("alt_text", prompt),
            "interaction_mode": "hotspot" if question_type == "hotspot" else "multiple_choice",
            "target_area": target_area,
            "options": option_map(options) if question_type == "visual_based" else {},
        }
    if question_type in {"multiple_choice", "multiple_responses"}:
        answers = (
            [correct_answer]
            if isinstance(correct_answer, int)
            else correct_answer
        )
        return {
            "max_Selections": 1 if question_type == "multiple_choice" else len(answers),
            "options": option_map(options),
            "correct_answers": [chr(65 + index) for index in answers],
        }
    if question_type == "drag_drop":
        source_items = [
            {"id": f"s{index}", "text": item}
            for index, item in enumerate(options, start=1)
        ]
        return {
            "source_items": source_items,
            "target_boxes": [
                {
                    "id": f"t{index}",
                    "label": target,
                    "accepts": next(
                        (
                            source_items[source_index]["id"]
                            for source_index, matched_target in enumerate(correct_answer)
                            if matched_target == index - 1
                        ),
                        "",
                    ),
                }
                for index, target in enumerate(content["targets"], start=1)
            ],
        }
    if question_type == "pull_down":
        dropdowns = {}
        blanks = re.split(r"\[\[blank\]\]", prompt)
        template_parts = [blanks[0]]
        for index, correct_index in enumerate(correct_answer, start=1):
            blank_key = f"BLANK_{index}"
            template_parts.extend([f"[{blank_key}]", blanks[index]])
            dropdowns[blank_key] = {
                "options": options,
                "correct": options[correct_index],
            }
        return {
            "template_text": "".join(template_parts),
            "dropdowns": dropdowns,
        }
    return {}


def parse_option_indexes(raw_value, option_count, errors, *, allow_duplicates=False):
    indexes = []
    try:
        indexes = [int(value.strip()) - 1 for value in raw_value.splitlines() if value.strip()]
    except ValueError:
        errors.append("Las respuestas correctas deben ser números, uno por línea.")
        return []
    if not indexes or any(index < 0 or index >= option_count for index in indexes):
        errors.append("Los números de respuesta deben corresponder con las opciones.")
        return []
    if not allow_duplicates and len(indexes) != len(set(indexes)):
        errors.append("No repitas números de respuesta correcta.")
        return []
    return indexes


def supported_image_upload(uploaded, extension):
    uploaded.stream.seek(0)
    signature = uploaded.stream.read(12)
    uploaded.stream.seek(0)
    if extension == ".png":
        return signature.startswith(b"\x89PNG\r\n\x1a\n")
    if extension in {".jpg", ".jpeg"}:
        return signature.startswith(b"\xff\xd8\xff")
    return (
        extension == ".webp"
        and signature.startswith(b"RIFF")
        and signature[8:12] == b"WEBP"
    )


def parse_exam_response(question):
    question_type = question["question_type"]
    options = json.loads(question["options_json"])
    content = json.loads(question.get("content_json") or "{}")

    def selected_indexes(field, count, option_count):
        raw = request.form.getlist(field)
        try:
            indexes = [int(value) for value in raw]
        except ValueError as error:
            raise ValueError("Selecciona respuestas válidas.") from error
        if len(indexes) != count or any(index < 0 or index >= option_count for index in indexes):
            raise ValueError("Completa todas las partes de la respuesta.")
        return indexes

    if question_type in {"multiple_choice", "visual_based"}:
        selected = request.form.get("selected_option", type=int)
        if selected is None or not 0 <= selected < len(options):
            raise ValueError("Selecciona una respuesta válida.")
        return selected
    if question_type == "multiple_responses":
        selected = selected_indexes("selected_options", len(request.form.getlist("selected_options")), len(options))
        correct_count = len(json.loads(question["correct_answer_json"]))
        if len(selected) != correct_count or len(selected) != len(set(selected)):
            raise ValueError(f"Selecciona exactamente {correct_count} opciones distintas.")
        return selected
    if question_type == "case_set":
        children = content["questions"]
        raw = request.form.getlist("case_answers")
        if len(raw) != len(children):
            raise ValueError("Selecciona una respuesta para cada pregunta del caso.")
        try:
            indexes = [int(value) for value in raw]
        except ValueError as error:
            raise ValueError("Selecciona respuestas válidas para el caso.") from error
        if any(
            index < 0 or index >= len(child["options"])
            for index, child in zip(indexes, children)
        ):
            raise ValueError("Selecciona respuestas válidas para el caso.")
        return indexes
    if question_type == "drag_drop":
        targets = content["targets"]
        return selected_indexes("drag_match", len(options), len(targets))
    if question_type == "pull_down":
        blank_count = len(content["prompt_parts"]) - 1
        return selected_indexes("blank_answers", blank_count, len(options))
    if question_type == "hotspot":
        try:
            x, y = (float(value) for value in request.form.get("hotspot_point", "").split(",", 1))
        except ValueError as error:
            raise ValueError("Selecciona una zona de la imagen.") from error
        if not 0 <= x <= 100 or not 0 <= y <= 100:
            raise ValueError("La zona seleccionada no es válida.")
        return {"x": x, "y": y}
    raise ValueError("El tipo de pregunta no es válido.")


def has_exam_response(question):
    question_type = question["question_type"]
    if question_type in {"multiple_choice", "visual_based"}:
        return "selected_option" in request.form
    fields = {
        "multiple_responses": "selected_options",
        "case_set": "case_answers",
        "drag_drop": "drag_match",
        "pull_down": "blank_answers",
    }
    if question_type in fields:
        return any(value.strip() for value in request.form.getlist(fields[question_type]))
    if question_type == "hotspot":
        return bool(request.form.get("hotspot_point", "").strip())
    return False


def store_exam_response(db, exam_id, question_id, user_id, response):
    selected_option = response if isinstance(response, int) else 0
    db.execute(
        "INSERT INTO exam_answers "
        "(exam_id, question_id, selected_option, response_json, answered_at) "
        "VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT(exam_id, question_id) DO UPDATE SET "
        "selected_option = excluded.selected_option, "
        "response_json = excluded.response_json, answered_at = excluded.answered_at",
        (
            exam_id,
            question_id,
            selected_option,
            json.dumps(response, ensure_ascii=False),
            time.time(),
        ),
    )
    db.execute(
        "UPDATE exam_questions SET marked_saved = 0 "
        "WHERE exam_id = %s AND question_id = %s",
        (exam_id, question_id),
    )
    db.execute(
        "UPDATE user_question_states SET pending = 0, updated_at = %s "
        "WHERE user_id = %s AND question_id = %s",
        (time.time(), user_id, question_id),
    )


def prepare_exam_question(question):
    question["options"] = json.loads(question.pop("options_json"))
    question["content"] = json.loads(question.pop("content_json") or "{}")
    correct_answer = json.loads(question.pop("correct_answer_json") or "0")
    question["selection_limit"] = (
        len(correct_answer)
        if question["question_type"] == "multiple_responses"
        else None
    )
    question["response"] = (
        json.loads(question["response_json"])
        if question["response_json"] is not None
        else question["selected_option"]
    )
    question["answered"] = question["response"] is not None


def exam_response_is_correct(row):
    response_raw = row.get("response_json")
    response = (
        json.loads(response_raw)
        if response_raw is not None
        else row.get("selected_option")
    )
    if response is None:
        return False
    correct_answer_raw = row.get("correct_answer_json")
    correct = (
        json.loads(correct_answer_raw)
        if correct_answer_raw is not None
        else row.get("correct_answer", row.get("correct_option"))
    )
    question_type = row["question_type"]
    if question_type == "hotspot":
        hotspot = correct
        return (
            hotspot["x"] <= response["x"] <= hotspot["x"] + hotspot["width"]
            and hotspot["y"] <= response["y"] <= hotspot["y"] + hotspot["height"]
        )
    if question_type == "multiple_responses":
        return sorted(response) == sorted(correct)
    return response == correct


def valid_single_choice_answer(question_type, answer, options):
    return question_type not in {"multiple_choice", "visual_based"} or (
        type(answer) is int and 0 <= answer < len(options)
    )


def build_review_options(options, correct_answer, response):
    if type(correct_answer) is int:
        valid_answer = 0 <= correct_answer < len(options)
        correct_indexes = {correct_answer} if valid_answer else set()
    elif isinstance(correct_answer, list):
        valid_answer = all(
            type(index) is int and 0 <= index < len(options)
            for index in correct_answer
        )
        correct_indexes = set(correct_answer) if valid_answer else set()
    else:
        valid_answer = False
        correct_indexes = set()
    selected_indexes = (
        {response}
        if type(response) is int
        else set(response)
        if isinstance(response, list)
        else set()
    )
    return [
        {
            "letter": chr(ord("A") + index),
            "text": option,
            "correct": index in correct_indexes if valid_answer else None,
            "selected": index in selected_indexes,
        }
        for index, option in enumerate(options)
    ]


def set_review_option_status(options, unanswered, pending):
    for option in options:
        if unanswered:
            option["status"] = "unanswered"
        elif pending:
            option["status"] = "pending"
        elif option["correct"] is None:
            option["status"] = "invalid"
        else:
            option["status"] = "correct" if option["correct"] else "incorrect"


def format_pull_down_review_prompt(prompt_parts, options, response):
    rendered = []
    for index, part in enumerate(prompt_parts[:-1]):
        option_index = (
            response[index]
            if response is not None and index < len(response)
            else None
        )
        rendered.append(part)
        rendered.append(options[option_index] if option_index is not None else "________")
    if prompt_parts:
        rendered.append(prompt_parts[-1])
    return "".join(rendered)


def format_exam_answer(question_type, options, content, response, correct=False):
    if response is None:
        return ""

    def valid_index(index, values):
        return type(index) is int and 0 <= index < len(values)

    invalid_response = "Respuesta guardada no válida (índice fuera de rango)."
    if question_type in {"multiple_choice", "visual_based"}:
        return options[response] if valid_index(response, options) else invalid_response
    if question_type == "multiple_responses":
        if not isinstance(response, list) or not all(
            valid_index(index, options) for index in response
        ):
            return invalid_response
        return ", ".join(options[index] for index in response)
    if question_type == "case_set":
        children = content["questions"]
        if (
            not isinstance(response, list)
            or len(response) > len(children)
            or any(
                not valid_index(index, child["options"])
                for child, index in zip(children, response)
            )
        ):
            return invalid_response
        return " | ".join(
            f"{child['prompt']}: {child['options'][index]}"
            for child, index in zip(children, response)
        )
    if question_type == "drag_drop":
        targets = content["targets"]
        if not isinstance(response, list) or any(
            not valid_index(target, targets) for target in response
        ):
            return invalid_response
        return " | ".join(
            f"{item} -> {targets[target]}"
            for item, target in zip(options, response)
        )
    if question_type == "pull_down":
        if not isinstance(response, list) or not all(
            valid_index(index, options) for index in response
        ):
            return invalid_response
        return " / ".join(options[index] for index in response)
    if question_type == "hotspot":
        if not isinstance(response, dict) or not all(
            type(response.get(key)) in {int, float}
            for key in ("x", "y", "width", "height")
            if correct or key in {"x", "y"}
        ):
            return "Respuesta guardada no válida (coordenadas incompletas)."
        if correct:
            hotspot = response
            return (
                f"Zona correcta: X {hotspot['x']}%, Y {hotspot['y']}%, "
                f"ancho {hotspot['width']}%, alto {hotspot['height']}%."
            )
        return f"Punto seleccionado: X {response['x']}%, Y {response['y']}%."
    return str(response)


def init_db():
    db = get_db()
    schema_path = os.path.join(
        os.path.dirname(__file__),
        "schema_postgres.sql",
    )
    with open(schema_path, encoding="utf-8") as schema_file:
        schema_sql = schema_file.read()

    db.execute(schema_sql)

    db.executemany(
        "INSERT INTO performance_domains (id, label) VALUES (%s, %s) "
        "ON CONFLICT (id) DO NOTHING",
        list(PERFORMANCE_DOMAINS.items()),
    )
    db.executemany(
        "INSERT INTO methodologies (id, label) VALUES (%s, %s) "
        "ON CONFLICT (id) DO NOTHING",
        list(METHODOLOGIES.items()),
    )
    db.executemany(
        "INSERT INTO eco_domains (id, label) VALUES (%s, %s) "
        "ON CONFLICT (id) DO NOTHING",
        list(ECO_DOMAINS.items()),
    )
    db.executemany(
        "INSERT INTO valid_combinations (methodology_id, eco_domain_id) "
        "VALUES (%s, %s) ON CONFLICT (methodology_id, eco_domain_id) DO NOTHING",
        VALID_COMBINATIONS,
    )
    db.execute(
        "WITH legacy_methods AS ("
        "DELETE FROM question_methodologies "
        "WHERE methodology_id IN ('agile', 'hybrid') RETURNING question_id"
        ") INSERT INTO question_methodologies (question_id, methodology_id) "
        "SELECT DISTINCT question_id, 'agile_hybrid' FROM legacy_methods "
        "ON CONFLICT DO NOTHING"
    )
    db.execute(
        "UPDATE manual_question_bank SET category_value = 'agile_hybrid' "
        "WHERE category_value IN ('agile', 'hybrid')"
    )
    db.execute(
        "UPDATE automated_question_bank "
        "SET methodological_approaches_json = '[\"agile_hybrid\"]' "
        "WHERE methodological_approaches_json IN ('[\"agile\"]', '[\"hybrid\"]')"
    )
    db.execute(
        "UPDATE exams SET filters_json = jsonb_set("
        "filters_json::jsonb, '{values}', '[\"agile_hybrid\"]'::jsonb)::text "
        "WHERE filters_json::jsonb ->> 'axis' = 'methodology' "
        "AND (filters_json::jsonb -> 'values') ?| ARRAY['agile', 'hybrid']"
    )
    db.execute(
        "INSERT INTO user_profiles (user_id, email, registration_date) "
        "SELECT id, email, created_at FROM users "
        "ON CONFLICT (user_id) DO NOTHING"
    )
    db.commit()


def validate_filters(db, selected):
    axis = selected.get("axis")
    categories = list(dict.fromkeys(selected.get("values", [])))
    taxonomies = {
        "performance": PERFORMANCE_DOMAINS,
        "methodology": METHODOLOGIES,
        "eco": ECO_DOMAINS,
    }
    if axis not in taxonomies:
        raise ValueError("Selecciona un eje de filtrado válido.")
    if not categories:
        raise ValueError("Selecciona al menos una categoría del eje elegido.")
    if not set(categories).issubset(taxonomies[axis]):
        raise ValueError("Hay una categoría no válida para el eje seleccionado.")
    if len(categories) != 1:
        raise ValueError("Esta ruta permite seleccionar una sola categoría.")
    return {"axis": axis, "values": categories}


def matching_questions(db, filters, limit):
    axis_tables = {
        "performance": ("question_performance_domains", "domain_id"),
        "methodology": ("question_methodologies", "methodology_id"),
        "eco": ("question_eco_domains", "eco_domain_id"),
    }
    table, column = axis_tables[filters["axis"]]
    placeholders = ",".join("%s" for _ in filters["values"])
    query = (
        "SELECT q.id FROM questions q "
        "WHERE q.active = 1 "
        "AND EXISTS (SELECT 1 FROM question_performance_domains performance "
        "WHERE performance.question_id = q.id) "
        "AND EXISTS (SELECT 1 FROM question_eco_domains eco "
        "WHERE eco.question_id = q.id) "
        "AND EXISTS (SELECT 1 FROM question_methodologies methodology "
        "WHERE methodology.question_id = q.id) "
        f"AND EXISTS (SELECT 1 FROM {table} category "
        f"WHERE category.question_id = q.id AND category.{column} IN ({placeholders})) "
        "ORDER BY RANDOM() LIMIT %s"
    )
    params = (*filters["values"], limit)
    return db.execute(query, params).fetchall()


def count_matching_questions(db, filters):
    axis_tables = {
        "performance": ("question_performance_domains", "domain_id"),
        "methodology": ("question_methodologies", "methodology_id"),
        "eco": ("question_eco_domains", "eco_domain_id"),
    }
    table, column = axis_tables[filters["axis"]]
    placeholders = ",".join("%s" for _ in filters["values"])
    query = (
        "SELECT COUNT(*) AS count FROM questions q "
        "WHERE q.active = 1 "
        "AND EXISTS (SELECT 1 FROM question_performance_domains performance "
        "WHERE performance.question_id = q.id) "
        "AND EXISTS (SELECT 1 FROM question_eco_domains eco "
        "WHERE eco.question_id = q.id) "
        "AND EXISTS (SELECT 1 FROM question_methodologies methodology "
        "WHERE methodology.question_id = q.id) "
        f"AND EXISTS (SELECT 1 FROM {table} category "
        f"WHERE category.question_id = q.id AND category.{column} IN ({placeholders}))"
    )
    return db.execute(query, filters["values"]).fetchone()["count"]


def official_cell_filter(eco_domain, methodology):
    method_values = (
        ("agile_hybrid", "agile", "hybrid")
        if methodology == "agile_hybrid"
        else (methodology,)
    )
    method_placeholders = ",".join("%s" for _ in method_values)
    return (
        "q.active = 1 "
        "AND EXISTS (SELECT 1 FROM question_performance_domains performance "
        "WHERE performance.question_id = q.id) "
        "AND EXISTS (SELECT 1 FROM question_eco_domains eco "
        "WHERE eco.question_id = q.id AND eco.eco_domain_id = %s) "
        "AND EXISTS (SELECT 1 FROM question_methodologies methodology "
        "WHERE methodology.question_id = q.id "
        f"AND methodology.methodology_id IN ({method_placeholders}))",
        (eco_domain, *method_values),
    )


def official_cell_query(db, eco_domain, methodology, limit=None):
    conditions, params = official_cell_filter(eco_domain, methodology)
    limit_sql = " LIMIT %s" if limit is not None else ""
    query = (
        "SELECT q.id FROM questions q "
        f"WHERE {conditions} "
        f"ORDER BY RANDOM(){limit_sql}"
    )
    if limit is not None:
        params += (limit,)
    return db.execute(query, params).fetchall()


def official_cell_count(db, eco_domain, methodology):
    conditions, params = official_cell_filter(eco_domain, methodology)
    query = (
        "SELECT COUNT(*) AS count FROM questions q "
        f"WHERE {conditions}"
    )
    return db.execute(query, params).fetchone()["count"]


def count_official_question_availability(db, requested_count):
    distribution = OFFICIAL_EXAM_DISTRIBUTIONS[requested_count]
    available = 0
    shortages = []
    for (eco_domain, methodology), required in distribution.items():
        count = official_cell_count(db, eco_domain, methodology)
        available += count
        if count < required:
            shortages.append(
                {
                    "eco_domain": eco_domain,
                    "methodology": methodology,
                    "available": count,
                    "required": required,
                }
            )
    return available, shortages


def official_exam_questions(db, requested_count):
    distribution = OFFICIAL_EXAM_DISTRIBUTIONS[requested_count]
    questions = []
    shortages = []
    for (eco_domain, methodology), required in distribution.items():
        cell_questions = official_cell_query(db, eco_domain, methodology, required)
        if len(cell_questions) < required:
            shortages.append(
                {
                    "eco_domain": eco_domain,
                    "methodology": methodology,
                    "available": len(cell_questions),
                    "required": required,
                }
            )
        questions.extend(cell_questions)
    random.shuffle(questions)
    return questions, shortages


def practice_performance_averages(db, user_id):
    averages = {
        axis: {category_id: None for category_id in route["categories"]}
        for axis, route in PRACTICE_ROUTES.items()
    }
    for axis, route in PRACTICE_ROUTES.items():
        rows = db.execute(
            f"SELECT e.id AS exam_id, e.filters_json, e.started_at, "
            f"q.question_type, q.options_json, q.correct_answer_json, "
            f"q.correct_option, a.response_json, a.selected_option, "
            f"category.{route['column']} AS category_id "
            f"FROM exams e JOIN exam_questions eq ON eq.exam_id = e.id "
            f"JOIN questions q ON q.id = eq.question_id "
            f"JOIN {route['table']} category ON category.question_id = q.id "
            f"LEFT JOIN exam_answers a ON a.exam_id = e.id "
            f"AND a.question_id = q.id "
            f"WHERE e.user_id = %s AND e.status IN ('completed', 'expired') "
            f"AND e.requested_count IN (15, 30) "
            f"AND e.filters_json::jsonb ->> 'axis' = %s "
            f"ORDER BY e.started_at DESC, e.id DESC",
            (user_id, axis),
        ).fetchall()
        exam_totals = {}
        for row in rows:
            filters = json.loads(row["filters_json"])
            category_id = row["category_id"]
            if (
                filters.get("mode", "practice") != "practice"
                or filters.get("axis") != axis
                or category_id not in filters.get("values", [])
            ):
                continue
            total = exam_totals.setdefault(
                (row["exam_id"], category_id),
                {"started_at": row["started_at"], "correct": 0, "total": 0},
            )
            total["total"] += 1
            correct_answer = json.loads(
                row["correct_answer_json"] or str(row["correct_option"])
            )
            options = json.loads(row["options_json"])
            if (
                valid_single_choice_answer(
                    row["question_type"], correct_answer, options
                )
                and exam_response_is_correct(row)
            ):
                total["correct"] += 1
        category_attempts = {}
        for (exam_id, category_id), attempt in exam_totals.items():
            category_attempts.setdefault(category_id, []).append(
                (attempt["started_at"], exam_id, attempt)
            )
        for category_id, attempts in category_attempts.items():
            latest_attempts = sorted(
                attempts,
                key=lambda item: (item[0], item[1]),
                reverse=True,
            )[:3]
            averages[axis][category_id] = round(
                sum(
                    attempt["correct"] * 100 / attempt["total"]
                    for _, _, attempt in latest_attempts
                )
                / len(latest_attempts),
                1,
            )
    return averages


def owned_exam(db, exam_id):
    exam = db.execute(
        "SELECT * FROM exams WHERE id = %s AND user_id = %s",
        (exam_id, g.user["id"]),
    ).fetchone()
    if exam is None:
        abort(404)
    return exam


def admin_student_exam(db, user_id, exam_id):
    # Restringe el acceso a una prueba cuyo propietario sea el usuario indicado.
    exam = db.execute(
        "SELECT * FROM exams WHERE id = %s AND user_id = %s",
        (exam_id, str(user_id)),
    ).fetchone()
    if exam is None:
        abort(404)
    return exam


def summarize_student_exams(rows):
    # Agrupa respuestas por prueba y calcula los aciertos sobre todas las preguntas.
    grouped = {}
    for row in rows:
        exam = grouped.setdefault(
            row["id"],
            {
                "id": row["id"],
                "requested_count": row["requested_count"],
                "status": row["status"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
                "user_id": row.get("user_id"),
                "total": 0,
                "correct": 0,
            },
        )
        # Una prueba sin preguntas conserva sus datos, pero no suma respuestas.
        if row["question_id"] is None:
            continue
        exam["total"] = exam.get("total", 0) + 1
        correct_answer = json.loads(
            row["correct_answer_json"] or str(row["correct_option"])
        )
        options = json.loads(row["options_json"])
        exam["correct"] = exam.get("correct", 0) + int(
            valid_single_choice_answer(
                row["question_type"], correct_answer, options
            )
            and exam_response_is_correct(row)
        )
    # Convierte los conteos en porcentajes para mostrar el rendimiento.
    exams = list(grouped.values())
    for exam in exams:
        exam["correct"] = exam.get("correct", 0)
        exam["score"] = (
            round(exam["correct"] * 100 / exam["total"])
            if exam["total"]
            else 0
        )
    return exams


def summarize_route_performance(rows):
    # Inicializa las tres rutas con todas sus temáticas para mostrar ceros claros.
    metrics = {
        "performance": {
            "label": "Dominios de desempeño",
            "categories": [
                {
                    "id": category_id,
                    "label": label,
                    "correct": 0,
                    "total": 0,
                }
                for category_id, label in PERFORMANCE_DOMAINS.items()
            ],
        },
        "eco": {
            "label": "Dominios ECO",
            "categories": [
                {
                    "id": category_id,
                    "label": label,
                    "correct": 0,
                    "total": 0,
                }
                for category_id, label in ECO_DOMAINS.items()
            ],
        },
        "methodology": {
            "label": "Enfoques de desarrollo",
            "categories": [
                {
                    "id": category_id,
                    "label": label,
                    "correct": 0,
                    "total": 0,
                }
                for category_id, label in METHODOLOGIES.items()
            ],
        },
    }
    # Índices permiten acumular cada respuesta sin repetir búsquedas lineales.
    category_indexes = {
        route_id: {
            category["id"]: category
            for category in route["categories"]
        }
        for route_id, route in metrics.items()
    }
    # Cada pregunta pertenece a una categoría de cada ruta; se cuenta en las tres.
    for row in rows:
        correct_answer = json.loads(
            row["correct_answer_json"] or str(row["correct_option"])
        )
        options = json.loads(row["options_json"])
        is_correct = int(
            valid_single_choice_answer(
                row["question_type"], correct_answer, options
            )
            and exam_response_is_correct(row)
        )
        category_ids = {
            "performance": row["performance_domain"],
            "eco": row["eco_domain"],
            "methodology": row["methodology"],
        }
        for route_id, category_id in category_ids.items():
            category = category_indexes[route_id].get(category_id)
            if category is None:
                continue
            category["total"] += 1
            category["correct"] += is_correct
    # Convierte los conteos acumulados en porcentajes para cada temática.
    for route in metrics.values():
        for category in route["categories"]:
            category["score"] = (
                round(category["correct"] * 100 / category["total"])
                if category["total"]
                else None
            )
    return metrics


def finalize_exam(db, exam, expired=False):
    if exam["status"] != "active":
        return
    now = time.time()
    updated = db.execute(
        "UPDATE exams SET status = %s, ended_at = %s WHERE id = %s AND status = 'active'",
        ("expired" if expired else "completed", now, exam["id"]),
    )
    if updated.rowcount != 1:
        db.commit()
        return
    db.execute(
        "INSERT INTO user_question_states "
        "(user_id, question_id, pending, seen_count, updated_at) "
        "SELECT %s, eq.question_id, "
        "CASE WHEN eq.marked_saved = 1 OR a.selected_option IS NULL THEN 1 ELSE 0 END, "
        "1, %s FROM exam_questions eq LEFT JOIN exam_answers a "
        "ON a.exam_id = eq.exam_id AND a.question_id = eq.question_id "
        "WHERE eq.exam_id = %s "
        "ON CONFLICT(user_id, question_id) DO UPDATE SET "
        "pending = excluded.pending, "
        "seen_count = user_question_states.seen_count + 1, updated_at = excluded.updated_at",
        (exam["user_id"], now, exam["id"]),
    )
    db.commit()


def g_user_id():
    return session.get("user_id")


app = create_app(initialize_database=False)


if __name__ == "__main__":
    create_app().run(debug=os.environ.get("FLASK_DEBUG") == "1")
