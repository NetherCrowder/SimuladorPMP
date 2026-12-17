import json
import os
import re
import time
import unittest
import uuid
from io import BytesIO
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import Mock, patch
from urllib.parse import urlencode, urlsplit

import psycopg2
from flask import Flask, session
from psycopg2 import sql
from psycopg2.extras import RealDictCursor
from psycopg2.extensions import parse_dsn
from app import (
    APP_TIMEZONE,
    app as vercel_app,
    create_app,
    create_superuser_account,
    exam_response_is_correct,
    format_exam_answer,
    format_local_datetime,
    format_pull_down_review_prompt,
    has_exam_response,
    get_db,
    init_db,
    local_date_range,
    matching_questions,
    normalize_phone_number,
    parse_option_indexes,
    parse_exam_response,
    prepare_exam_question,
    question_form_values,
    question_interaction_config,
    render_rich_option,
    request_timezone,
    normalize_imported_automated_question,
    parse_automated_questions_file,
    student_matches_search,
    summarize_user_performance,
    summarize_student_exams,
    validate_filters,
    count_matching_questions,
    OFFICIAL_EXAM_DISTRIBUTIONS,
    PRACTICE_ROUTES,
    practice_performance_averages,
    build_review_options,
    valid_single_choice_answer,
)
from conexion import connect_database, database_config_from_env
from scripts.create_owner_secure import validate_database_url
from werkzeug.security import check_password_hash
from werkzeug.datastructures import FileStorage


class DatabaseConfigurationTestCase(unittest.TestCase):
    def test_vercel_entrypoint_is_a_flask_application(self):
        self.assertIsInstance(vercel_app, Flask)

    def test_timestamps_are_formatted_in_bogota_timezone(self):
        timestamp = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc).timestamp()

        self.assertEqual(format_local_datetime(timestamp), "2026-11-30 13:00")

    def test_date_filter_ranges_use_bogota_timezone(self):
        start, end = local_date_range("2026-11-30", "inicial")

        self.assertEqual(
            start,
            datetime(2026, 11, 30, 0, 0, tzinfo=APP_TIMEZONE).timestamp(),
        )
        self.assertEqual(
            end,
            datetime(2026, 12, 1, 0, 0, tzinfo=APP_TIMEZONE).timestamp(),
        )

    def test_request_timezone_uses_browser_timezone_cookie(self):
        app = Flask(__name__)
        with app.test_request_context(
            "/", headers={"Cookie": "simulador_timezone=Asia/Tokyo"}
        ):
            self.assertEqual(request_timezone().key, "Asia/Tokyo")

    @patch("app.init_db")
    def test_serverless_app_initializes_database_on_first_request(self, init_db):
        app = create_app(
            {"SECRET_KEY": "test-secret", "TESTING": True},
            initialize_database=False,
        )
        client = app.test_client()

        init_db.assert_not_called()
        self.assertEqual(client.get("/not-found").status_code, 404)
        self.assertEqual(client.get("/not-found").status_code, 404)
        init_db.assert_called_once_with()

    def test_phone_numbers_require_international_country_code(self):
        self.assertEqual(
            normalize_phone_number("+57 (300) 123-4567", required=True),
            "+573001234567",
        )
        self.assertIsNone(normalize_phone_number(""))
        with self.assertRaisesRegex(ValueError, "código de país"):
            normalize_phone_number("3001234567", required=True)

    def test_database_config_reads_connection_fields_from_environment(self):
        with patch.dict(
            os.environ,
            {
                "DB_HOST": "db.example.test",
                "DB_NAME": "pmp",
                "DB_USER": "owner",
                "DB_PASSWORD": "secret",
                "DB_PORT": "5433",
            },
        ):
            config = database_config_from_env()

        self.assertEqual(
            config,
            {
                "host": "db.example.test",
                "database": "pmp",
                "user": "owner",
                "password": "secret",
                "port": 5433,
            },
        )

    def test_database_config_prefers_database_url_when_configured(self):
        with patch.dict(
            os.environ,
            {"DATABASE_URL": "deployment-url"},
            clear=True,
        ):
            config = database_config_from_env()

        self.assertEqual(config, {"url": "deployment-url"})

    def test_database_config_accepts_vercel_postgres_url(self):
        with patch.dict(
            os.environ,
            {"POSTGRES_URL": "postgresql://deployment"},
            clear=True,
        ):
            config = database_config_from_env()

        self.assertEqual(config, {"url": "postgresql://deployment"})

    def test_vercel_requires_database_environment_configuration(self):
        with patch.dict(os.environ, {"VERCEL": "1"}, clear=True):
            config = database_config_from_env()
        self.assertEqual(config, {})

    def test_vercel_requires_a_persistent_session_secret(self):
        with patch.dict(os.environ, {"VERCEL": "1"}, clear=True):
            app = create_app(initialize_database=False)
            response = app.test_client().get("/healthz")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["secret"], "missing")

    @patch("app.connect_database")
    def test_healthcheck_reports_database_connection(self, connect_database):
        connection = Mock()
        connection.execute.return_value.fetchone.return_value = {"?column?": 1}
        connect_database.return_value = connection
        with patch.dict(
            os.environ,
            {
                "SIMULADOR_SECRET_KEY": "test-secret",
                "DATABASE_URL": "postgresql://owner:secret@db.example.test/pmp",
            },
            clear=True,
        ):
            app = create_app(
                {
                    "DATABASE_CONFIG": {
                        "url": "postgresql://owner:secret@db.example.test/pmp"
                    },
                    "SECRET_KEY": "test-secret",
                    "TESTING": True,
                },
                initialize_database=False,
            )
            response = app.test_client().get("/healthz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "ok")
        connection.close.assert_called_once_with()

    def test_owner_setup_url_requires_remote_host_and_tls(self):
        settings = validate_database_url(
            "postgresql://owner:secret@ep-example.neon.tech/pmp?sslmode=require"
        )

        self.assertEqual(settings["host"], "ep-example.neon.tech")
        self.assertEqual(settings["sslmode"], "require")

    def test_owner_setup_rejects_database_url_without_tls(self):
        with self.assertRaisesRegex(ValueError, "exigir TLS"):
            validate_database_url(
                "postgresql://owner:secret@ep-example.neon.tech/pmp"
            )

    def test_owner_setup_rejects_local_database_url(self):
        with self.assertRaisesRegex(ValueError, "URL remota de Neon"):
            validate_database_url(
                "postgresql://owner:secret@localhost/pmp?sslmode=require"
            )

    def test_password_is_required_for_database_connection(self):
        with self.assertRaisesRegex(RuntimeError, "DB_PASSWORD"):
            connect_database(
                {
                    "host": "localhost",
                    "database": "simulador_pmp",
                    "user": "postgres",
                    "password": "",
                    "port": 5432,
                }
            )

    @patch("conexion.connect_database")
    def test_manual_connection_check_queries_database_and_closes_connection(
        self, connect_database
    ):
        from conexion import check_database_connection

        connection = Mock()
        connection.execute.return_value.fetchone.return_value = {
            "server_response": 1,
            "database_name": "pmp",
        }
        connect_database.return_value = connection

        result = check_database_connection()

        self.assertEqual(result["database_name"], "pmp")
        connection.execute.assert_called_once_with(
            "SELECT 1 AS server_response, current_database() AS database_name"
        )
        connection.close.assert_called_once_with()

    @patch("conexion.register_uuid")
    @patch("conexion.psycopg2.connect")
    def test_connection_uses_host_database_user_password_and_port(
        self, connect, register_uuid
    ):
        connection = Mock()
        connect.return_value = connection
        config = {
            "host": "db.example.test",
            "database": "pmp",
            "user": "owner",
            "password": "secret",
            "port": 5433,
        }

        db = connect_database(config)

        connect.assert_called_once_with(
            host="db.example.test",
            database="pmp",
            user="owner",
            password="secret",
            port=5433,
            cursor_factory=RealDictCursor,
        )
        self.assertIs(db._connection, connection)
        register_uuid.assert_called_once_with(conn_or_curs=connection)

    @patch("conexion.register_uuid")
    @patch("conexion.psycopg2.connect")
    def test_connection_uses_database_url(self, connect, register_uuid):
        connection = Mock()
        connect.return_value = connection
        database_url = "postgresql://owner:secret@db.example.test/pmp?sslmode=require"

        db = connect_database({"url": database_url})

        connect.assert_called_once_with(
            database_url,
            cursor_factory=RealDictCursor,
        )
        self.assertIs(db._connection, connection)
        register_uuid.assert_called_once_with(conn_or_curs=connection)

    @patch("app.connect_database")
    def test_app_registers_protected_administration_routes(self, connect):
        connect.return_value = Mock()
        app = create_app(
            {
                "DATABASE_CONFIG": {
                    "host": "localhost",
                    "database": "test",
                    "user": "test",
                    "password": "test",
                    "port": 5432,
                },
                "SECRET_KEY": "test-secret",
                "TESTING": True,
            }
        )

        routes = {rule.rule for rule in app.url_map.iter_rules()}

        self.assertIn("/admin", routes)
        self.assertIn("/admin/users", routes)
        self.assertIn("/admin/administrators", routes)
        self.assertIn("/admin/questions", routes)
        self.assertIn("/admin/questions/import", routes)
        self.assertIn("/admin/users/<uuid:user_id>/status", routes)
        self.assertIn("/admin/administrators/<uuid:admin_id>/status", routes)
        self.assertIn("/admin/questions/<kind>/<int:bank_id>/edit", routes)
        client = app.test_client()
        mobile_response = client.get(
            "/", headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17) Mobile"}
        )
        self.assertEqual(mobile_response.status_code, 403)
        desktop_response = client.get(
            "/", headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        )
        self.assertEqual(desktop_response.status_code, 200)


class QuestionTypeResponseTestCase(unittest.TestCase):
    def test_student_filters_match_name_username_document_and_performance(self):
        student = {
            "first_name": "Ana",
            "second_name": "María",
            "first_surname": "Pérez",
            "second_surname": "López",
            "username": "ana.perez",
            "document_id": "CC-12345",
            "average_score": 85,
        }

        self.assertTrue(student_matches_search(student, "maría", "name"))
        self.assertTrue(student_matches_search(student, "ana.perez", "username"))
        self.assertTrue(student_matches_search(student, "12345", "document"))
        self.assertTrue(student_matches_search(student, "85%", "performance"))
        self.assertFalse(student_matches_search(student, "90%", "performance"))

    def test_student_performance_average_is_calculated_per_user(self):
        rows = [
            {
                "id": 1,
                "user_id": "user-a",
                "requested_count": 15,
                "status": "completed",
                "started_at": 100,
                "ended_at": 200,
                "question_id": 10,
                "question_type": "multiple_choice",
                "options_json": '["Correcta", "Incorrecta"]',
                "correct_answer_json": "0",
                "correct_option": 0,
                "response_json": "0",
                "selected_option": 0,
            },
            {
                "id": 2,
                "user_id": "user-a",
                "requested_count": 15,
                "status": "completed",
                "started_at": 100,
                "ended_at": 200,
                "question_id": 11,
                "question_type": "multiple_choice",
                "options_json": '["Correcta", "Incorrecta"]',
                "correct_answer_json": "0",
                "correct_option": 0,
                "response_json": "1",
                "selected_option": 1,
            },
            {
                "id": 3,
                "user_id": "user-b",
                "requested_count": 15,
                "status": "completed",
                "started_at": 100,
                "ended_at": 200,
                "question_id": 12,
                "question_type": "multiple_choice",
                "options_json": '["Correcta", "Incorrecta"]',
                "correct_answer_json": "0",
                "correct_option": 0,
                "response_json": "0",
                "selected_option": 0,
            },
        ]

        scores = summarize_user_performance(rows)

        self.assertEqual(scores["user-a"], 50)
        self.assertEqual(scores["user-b"], 100)

    def test_automated_question_import_accepts_json_and_xlsx(self):
        json_file = FileStorage(
            stream=BytesIO(
                json.dumps(
                    {
                        "questions": [
                            {
                                "prompt": "Pregunta JSON",
                                "question_type": "multiple_choice",
                                "options": ["A", "B", "C", "D"],
                                "correct_answers": [2],
                                "explanation": "La opción B es correcta.",
                                "performance_domain": "governance",
                                "eco_domain": "people",
                                "methodology": "predictive",
                            }
                        ]
                    }
                ).encode(),
            ),
            filename="questions.json",
        )
        with open(
            "examples/question_import_template.xlsx",
            "rb",
        ) as xlsx_stream:
            xlsx_file = FileStorage(
                stream=xlsx_stream,
                filename="questions.xlsx",
            )

            json_questions = parse_automated_questions_file(json_file)
            xlsx_questions = parse_automated_questions_file(xlsx_file)

        self.assertEqual(json_questions[0]["correct_answer"], 1)
        self.assertEqual(xlsx_questions[0]["correct_answer"], 1)
        self.assertEqual(xlsx_questions[1]["correct_answer"], [0, 2])

    def test_automated_question_import_rejects_other_types(self):
        with self.assertRaisesRegex(ValueError, "solo se permiten"):
            normalize_imported_automated_question(
                {
                    "prompt": "Pregunta visual",
                    "question_type": "visual_based",
                    "options": ["A", "B", "C", "D"],
                    "correct_answers": [1],
                    "explanation": "Explicación",
                    "performance_domain": "governance",
                    "eco_domain": "people",
                    "methodology": "predictive",
                },
                1,
            )

    def test_student_exam_summary_requires_question_identifier(self):
        # El resumen debe aceptar respuestas reales y pruebas sin preguntas.
        rows = [
            {
                "id": 1,
                "requested_count": 15,
                "status": "completed",
                "started_at": 100,
                "ended_at": 200,
                "question_id": 10,
                "question_type": "multiple_choice",
                "options_json": '["Correcta", "Incorrecta"]',
                "correct_answer_json": "0",
                "correct_option": 0,
                "response_json": "0",
                "selected_option": 0,
            },
            {
                "id": 2,
                "requested_count": 15,
                "status": "completed",
                "started_at": 50,
                "ended_at": 100,
                "question_id": None,
                "question_type": None,
                "options_json": None,
                "correct_answer_json": None,
                "correct_option": None,
                "response_json": None,
                "selected_option": None,
            },
        ]

        summaries = summarize_student_exams(rows)

        self.assertEqual(summaries[0]["correct"], 1)
        self.assertEqual(summaries[0]["score"], 100)
        self.assertEqual(summaries[1]["correct"], 0)
        self.assertEqual(summaries[1]["score"], 0)

    def test_exam_response_detection_allows_skipping_empty_questions(self):
        app = Flask(__name__)
        question = {"question_type": "multiple_choice"}
        with app.test_request_context("/", method="POST", data={}):
            self.assertFalse(has_exam_response(question))
        with app.test_request_context(
            "/", method="POST", data={"selected_option": "0"}
        ):
            self.assertTrue(has_exam_response(question))

        question = {"question_type": "case_set"}
        with app.test_request_context(
            "/", method="POST", data={"case_answers": ["", ""]}
        ):
            self.assertFalse(has_exam_response(question))
        with app.test_request_context(
            "/", method="POST", data={"case_answers": ["1", ""]}
        ):
            self.assertTrue(has_exam_response(question))

    def test_review_options_show_correct_key_and_selected_response(self):
        options = build_review_options(
            ["Primera", "Segunda", "Tercera", "Cuarta"], 2, 1
        )

        self.assertEqual(
            [
                (option["letter"], option["correct"], option["selected"])
                for option in options
            ],
            [
                ("A", False, False),
                ("B", False, True),
                ("C", True, False),
                ("D", False, False),
            ],
        )
        self.assertEqual(
            [route["label"] for route in PRACTICE_ROUTES.values()],
            [
                "Ruta 1 · Dominios de desempeño",
                "Ruta 2 · Dominios ECO",
                "Ruta 3 · Enfoques de desarrollo",
            ],
        )

    def test_single_choice_answer_index_must_match_available_options(self):
        options = ["A", "B", "C", "D"]

        self.assertTrue(valid_single_choice_answer("multiple_choice", 3, options))
        self.assertFalse(valid_single_choice_answer("multiple_choice", 4, options))
        self.assertFalse(valid_single_choice_answer("visual_based", -1, options))
        self.assertTrue(
            valid_single_choice_answer("multiple_responses", [0, 3], options)
        )

    def test_format_exam_answer_handles_invalid_saved_option_indexes(self):
        options = ["A", "B", "C", "D"]
        invalid_message = "Respuesta guardada no válida (índice fuera de rango)."

        self.assertEqual(
            format_exam_answer("multiple_choice", options, {}, 7),
            invalid_message,
        )
        self.assertEqual(
            format_exam_answer("multiple_choice", options, {}, -1),
            invalid_message,
        )
        self.assertEqual(
            format_exam_answer("multiple_responses", options, {}, [0, 5]),
            invalid_message,
        )
        self.assertEqual(
            format_exam_answer("multiple_choice", options, {}, 2),
            "C",
        )

    def test_pull_down_review_prompt_formats_answered_and_pending_blanks(self):
        prompt_parts = ["Enfoque ", " y luego ", "."]
        options = ["Ágil", "Predictivo"]

        self.assertEqual(
            format_pull_down_review_prompt(prompt_parts, options, [0, 1]),
            "Enfoque Ágil y luego Predictivo.",
        )
        self.assertEqual(
            format_pull_down_review_prompt(prompt_parts, options, None),
            "Enfoque ________ y luego ________.",
        )

    def test_question_json_formats_match_their_interaction_contracts(self):
        cases = question_interaction_config(
            "case_set",
            "Texto del caso",
            [],
            [3],
            {
                "questions": [
                    {
                        "prompt": "Pregunta",
                        "options": ["A", "B", "C", "D"],
                        "correct_option": 3,
                    }
                ]
            },
        )
        self.assertEqual(cases["case_text"], "Texto del caso")
        self.assertEqual(cases["sub_questions"][0]["correct_answer"], "D")
        self.assertEqual(cases["sub_questions"][0]["options"]["A"], "A")

        media = question_interaction_config(
            "hotspot",
            "Señala el punto",
            [],
            {"x": 10, "y": 15, "width": 20, "height": 25},
            {
                "image_path": "uploads/questions/map.png",
                "alt_text": "Mapa",
                "hotspot": {"x": 10, "y": 15, "width": 20, "height": 25},
                "hotspot_pixels": {
                    "x_min": 120,
                    "y_min": 45,
                    "x_max": 200,
                    "y_max": 150,
                },
            },
        )
        self.assertEqual(media["interaction_mode"], "hotspot")
        self.assertEqual(media["target_area"]["x_min"], 120)
        self.assertEqual(media["target_area"]["x_max"], 200)
        self.assertEqual(media["alt_text"], "Mapa")

        multiple = question_interaction_config(
            "multiple_responses", "Elige", ["Uno", "Dos"], [0, 1], {}
        )
        self.assertEqual(multiple["max_Selections"], 2)
        self.assertEqual(multiple["correct_answers"], ["A", "B"])
        single = question_interaction_config(
            "multiple_choice", "Elige una", ["Uno", "Dos"], 1, {}
        )
        self.assertEqual(single["max_Selections"], 1)
        self.assertEqual(single["correct_answers"], ["B"])

        visual = question_interaction_config(
            "visual_based",
            "Interpreta la imagen",
            ["Uno", "Dos"],
            0,
            {"image_path": "uploads/questions/chart.png", "alt_text": "Gráfico"},
        )
        self.assertEqual(visual["interaction_mode"], "multiple_choice")
        self.assertEqual(visual["media_url"], "/static/uploads/questions/chart.png")
        self.assertEqual(visual["options"]["A"], "Uno")

        drag = question_interaction_config(
            "drag_drop",
            "Relaciona",
            ["Rápido", "Paralelo"],
            [1, 0],
            {"targets": ["Costo", "Riesgo"]},
        )
        self.assertEqual(
            [target["accepts"] for target in drag["target_boxes"]],
            ["s2", "s1"],
        )

        pull_down = question_interaction_config(
            "pull_down",
            "Enfoque [[blank]] y luego [[blank]]",
            ["Ágil", "Predictivo"],
            [0, 1],
            {},
        )
        self.assertEqual(
            pull_down["template_text"],
            "Enfoque [BLANK_1] y luego [BLANK_2]",
        )
        self.assertEqual(pull_down["dropdowns"]["BLANK_2"]["correct"], "Predictivo")

    def test_filter_validation_accepts_one_axis_and_rejects_mixed_axis_data(self):
        self.assertEqual(
            validate_filters(
                None, {"axis": "performance", "values": ["governance"]}
            ),
            {"axis": "performance", "values": ["governance"]},
        )
        self.assertEqual(
            validate_filters(None, {"axis": "eco", "values": ["people"]}),
            {"axis": "eco", "values": ["people"]},
        )
        self.assertEqual(
            validate_filters(
                None, {"axis": "methodology", "values": ["agile_hybrid"]}
            ),
            {"axis": "methodology", "values": ["agile_hybrid"]},
        )
        with self.assertRaisesRegex(ValueError, "eje de filtrado"):
            validate_filters(None, {"axis": "all", "values": ["people"]})
        with self.assertRaisesRegex(ValueError, "categoría no válida"):
            validate_filters(None, {"axis": "eco", "values": ["agile"]})
        with self.assertRaisesRegex(ValueError, "seleccionar una sola"):
            validate_filters(
                None, {"axis": "performance", "values": ["governance", "scope"]}
            )
        with self.assertRaisesRegex(ValueError, "seleccionar una sola"):
            validate_filters(None, {"axis": "eco", "values": ["people", "processes"]})
        with self.assertRaisesRegex(ValueError, "seleccionar una sola"):
            validate_filters(
                None,
                {"axis": "methodology", "values": ["predictive", "agile_hybrid"]},
            )

    def test_question_queries_filter_only_the_selected_axis(self):
        db = Mock()
        filters = {"axis": "methodology", "values": ["agile_hybrid"]}
        matching_questions(db, filters, 30)
        query, parameters = db.execute.call_args.args
        self.assertIn("FROM question_methodologies category", query)
        self.assertIn("EXISTS (SELECT 1 FROM question_eco_domains", query)
        self.assertIn("EXISTS (SELECT 1 FROM question_performance_domains", query)
        self.assertEqual(parameters, ("agile_hybrid", 30))

        db.reset_mock()
        db.execute.return_value.fetchone.return_value = {"count": 7}
        self.assertEqual(count_matching_questions(db, filters), 7)
        query, parameters = db.execute.call_args.args
        self.assertIn("FROM question_methodologies category", query)
        self.assertEqual(parameters, ["agile_hybrid"])

    def test_official_exam_quotas_match_required_marginal_percentages(self):
        for exam_count, distribution in OFFICIAL_EXAM_DISTRIBUTIONS.items():
            self.assertEqual(sum(distribution.values()), exam_count)
            eco_counts = {
                eco: sum(
                    amount
                    for (selected_eco, _), amount in distribution.items()
                    if selected_eco == eco
                )
                for eco in ("people", "processes", "business_environment")
            }
            approach_counts = {
                approach: sum(
                    amount
                    for (_, selected_approach), amount in distribution.items()
                    if selected_approach == approach
                )
                for approach in ("agile_hybrid", "predictive")
            }
            self.assertEqual(eco_counts, (
                {"people": 20, "processes": 25, "business_environment": 15}
                if exam_count == 60
                else {"people": 59, "processes": 74, "business_environment": 47}
            ))
            self.assertEqual(
                approach_counts,
                {"agile_hybrid": exam_count * 3 // 5, "predictive": exam_count * 2 // 5},
            )

    def test_practice_history_chart_shows_three_latest_scores(self):
        rows = [
            {
                "id": exam_id,
                "requested_count": 15,
                "status": "completed",
                "started_at": exam_id,
                "ended_at": exam_id,
                "category_question_count": 1,
                "question_type": "multiple_choice",
                "correct_answer_json": "0",
                "correct_option": 0,
                "options_json": '["A","B"]',
                "response_json": str(response),
                "selected_option": response,
            }
            for exam_id, response in ((1, 0), (2, 1), (3, 0), (4, 1))
        ]
        account = {"id": "user-id", "status": "active", "account_role": "user"}

        def render_history(exam_rows, query_string=None):
            db = Mock()
            db.execute.return_value.fetchall.return_value = exam_rows
            with patch("app.get_db", return_value=db), patch(
                "app.authenticated_account", return_value=account
            ), vercel_app.test_request_context(
                "/practice/history/performance/governance",
                query_string=query_string,
            ):
                session["user_id"] = "user-id"
                return vercel_app.view_functions["practice_history"](
                    "performance", "governance"
                )

        empty_history = render_history([])
        self.assertIn("practice-performance", empty_history)
        self.assertIn("Aún no hay pruebas para mostrar", empty_history)
        self.assertNotIn("performance-chart", empty_history)

        history = render_history(rows)
        self.assertEqual(history.count("Ver resultados"), 3)
        self.assertIn("Página 1 de 2", history)
        chart = history.split('<ol class="performance-chart"', 1)[1].split(
            "</ol>", 1
        )[0]
        self.assertEqual(
            re.findall(
                r'class="performance-chart-bar" style="height: ([^%]+)%"',
                chart,
            ),
            ["0", "100", "0"],
        )
        second_page = render_history(rows, {"page": "2"})
        self.assertEqual(second_page.count("Ver resultados"), 1)
        self.assertIn("Página 2 de 2", second_page)
        self.assertEqual(second_page.count("performance-chart-bar"), 3)

    def test_dashboard_links_to_topics_and_paginates_ten_recent_exams(self):
        account = {
            "id": "user-id",
            "status": "active",
            "account_role": "user",
            "first_name": "Test",
            "username": "test",
        }
        exam_rows = [
            {
                "id": exam_id,
                "requested_count": 15,
                "status": "active",
                "started_at": exam_id,
                "ended_at": None,
            }
            for exam_id in range(1, 12)
        ]
        performance_averages = {
            route_id: {category_id: None for category_id in route["categories"]}
            for route_id, route in PRACTICE_ROUTES.items()
        }
        performance_averages["performance"]["governance"] = 77.3

        def render_dashboard(page):
            db = Mock()

            def execute(query, parameters):
                if "user_question_states" in query:
                    return Mock(
                        fetchone=Mock(
                            return_value={
                                "total": 0,
                                "pending": 0,
                                "favorites": 0,
                            }
                        )
                    )
                if "SELECT COUNT(*) AS total FROM exams" in query:
                    return Mock(fetchone=Mock(return_value={"total": len(exam_rows)}))
                limit, offset = parameters[1:]
                return Mock(
                    fetchall=Mock(
                        return_value=exam_rows[offset : offset + limit]
                    )
                )

            db.execute.side_effect = execute
            with patch("app.get_db", return_value=db), patch(
                "app.authenticated_account", return_value=account
            ), patch(
                "app.practice_performance_averages",
                return_value=performance_averages,
            ), vercel_app.test_request_context(
                "/dashboard", query_string={"page": page}
            ):
                session["user_id"] = "user-id"
                return vercel_app.view_functions["dashboard"]()

        dashboard = render_dashboard("1")
        self.assertNotIn("Consistencia por tema", dashboard)
        self.assertNotIn('role="progressbar"', dashboard)
        self.assertIn("Ver pruebas de Gobernanza (Governance)", dashboard)
        self.assertIn("77.3%", dashboard)
        recent_section = dashboard.split(
            '<section class="panel dashboard-recent">', 1
        )[1].split("</section>", 1)[0]
        self.assertEqual(recent_section.count("Continuar"), 10)
        self.assertIn("Página 1 de 2", recent_section)

        second_page = render_dashboard("2").split(
            '<section class="panel dashboard-recent">', 1
        )[1].split("</section>", 1)[0]
        self.assertEqual(second_page.count("Continuar"), 1)
        self.assertIn("Página 2 de 2", second_page)

    def test_dashboard_topic_averages_only_the_latest_three_attempts(self):
        rows = []
        for exam_id, responses in (
            (4, (0, 0)),
            (3, (1, 1)),
            (2, (0, 1)),
            (1, (0, 0)),
        ):
            for response in responses:
                rows.append(
                    {
                        "exam_id": exam_id,
                        "filters_json": json.dumps(
                            {
                                "mode": "practice",
                                "axis": "performance",
                                "values": ["governance"],
                            }
                        ),
                        "started_at": exam_id,
                        "question_type": "multiple_choice",
                        "options_json": '["A","B"]',
                        "correct_answer_json": "0",
                        "correct_option": 0,
                        "response_json": json.dumps(response),
                        "selected_option": response,
                        "category_id": "governance",
                    }
                )
        db = Mock()
        db.execute.side_effect = [
            Mock(fetchall=Mock(return_value=rows)),
            Mock(fetchall=Mock(return_value=[])),
            Mock(fetchall=Mock(return_value=[])),
        ]

        averages = practice_performance_averages(db, "user-id")

        self.assertEqual(averages["performance"]["governance"], 50.0)
        self.assertIsNone(averages["performance"]["scope"])
        self.assertIsNone(averages["eco"]["people"])

    def test_rich_option_formatting_escapes_html(self):
        rendered = str(render_rich_option("**bold** and *italic* <script>alert(1)</script>"))
        self.assertIn("<strong>bold</strong>", rendered)
        self.assertIn("<em>italic</em>", rendered)
        self.assertNotIn("<script>", rendered)
        self.assertIn("&lt;script&gt;", rendered)

    def test_prepared_exam_question_keeps_selection_count_not_answer_key(self):
        question = {
            "options_json": '["A","B","C","D"]',
            "content_json": "{}",
            "correct_answer_json": "[1,3]",
            "response_json": None,
            "selected_option": None,
            "question_type": "multiple_responses",
        }
        prepare_exam_question(question)
        self.assertEqual(question["selection_limit"], 2)
        self.assertNotIn("correct_answer", question)

    def test_multiple_response_requires_exact_selected_count(self):
        app = Flask(__name__)
        question = {
            "question_type": "multiple_responses",
            "options_json": '["A","B","C","D"]',
            "content_json": "{}",
            "correct_answer_json": "[0,2]",
        }
        with app.test_request_context(
            "/", method="POST", data={"selected_options": ["0"]}
        ):
            with self.assertRaisesRegex(ValueError, "exactamente 2"):
                parse_exam_response(question)
        with app.test_request_context(
            "/", method="POST", data={"selected_options": ["0", "1", "2"]}
        ):
            with self.assertRaisesRegex(ValueError, "exactamente 2"):
                parse_exam_response(question)

    def test_fill_in_blanks_can_reuse_an_option(self):
        errors = []
        self.assertEqual(
            parse_option_indexes(
                "2\n2", 4, errors, allow_duplicates=True
            ),
            [1, 1],
        )
        self.assertEqual(errors, [])

    def test_multiple_response_and_case_answers_are_parsed(self):
        app = Flask(__name__)
        with app.test_request_context("/", method="POST", data={"selected_option": "2"}):
            self.assertEqual(
                parse_exam_response(
                    {
                        "question_type": "multiple_choice",
                        "options_json": '["A","B","C","D"]',
                        "content_json": "{}",
                    }
                ),
                2,
            )

        with app.test_request_context(
            "/", method="POST", data={"selected_options": ["0", "2"]}
        ):
            self.assertEqual(
                parse_exam_response(
                    {
                        "question_type": "multiple_responses",
                        "options_json": '["A","B","C","D"]',
                        "content_json": "{}",
                        "correct_answer_json": "[0,2]",
                    }
                ),
                [0, 2],
            )

        with app.test_request_context(
            "/", method="POST", data={"case_answers": ["1", "2", "0"]}
        ):
            self.assertEqual(
                parse_exam_response(
                    {
                        "question_type": "case_set",
                        "options_json": "[]",
                        "content_json": json.dumps(
                            {
                                "questions": [
                                    {"options": ["A", "B", "C", "D"]},
                                    {"options": ["A", "B", "C", "D"]},
                                    {"options": ["A", "B", "C", "D"]},
                                ]
                            }
                        ),
                    }
                ),
                [1, 2, 0],
            )

        with app.test_request_context(
            "/", method="POST", data={"drag_match": ["1", "0"]}
        ):
            self.assertEqual(
                parse_exam_response(
                    {
                        "question_type": "drag_drop",
                        "options_json": '["A","B"]',
                        "content_json": '{"targets":["X","Y"]}',
                    }
                ),
                [1, 0],
            )

    def test_hotspot_and_blank_responses_are_parsed(self):
        app = Flask(__name__)
        with app.test_request_context(
            "/", method="POST", data={"hotspot_point": "20.5,45"}
        ):
            self.assertEqual(
                parse_exam_response(
                    {
                        "question_type": "hotspot",
                        "options_json": "[]",
                        "content_json": "{}",
                    }
                ),
                {"x": 20.5, "y": 45.0},
            )

        with app.test_request_context(
            "/", method="POST", data={"blank_answers": ["1", "0"]}
        ):
            self.assertEqual(
                parse_exam_response(
                    {
                        "question_type": "pull_down",
                        "options_json": '["A","B"]',
                        "content_json": '{"prompt_parts":["A "," and "," C"]}',
                    }
                ),
                [1, 0],
            )

    def test_structured_answers_are_scored_as_a_whole(self):
        self.assertTrue(
            exam_response_is_correct(
                {
                    "question_type": "multiple_responses",
                    "correct_answer_json": "[0, 2]",
                    "response_json": "[2, 0]",
                }
            )
        )
        self.assertTrue(
            exam_response_is_correct(
                {
                    "question_type": "case_set",
                    "correct_answer_json": "[0, 1, 2]",
                    "response_json": "[0, 1, 2]",
                }
            )
        )
        self.assertFalse(
            exam_response_is_correct(
                {
                    "question_type": "multiple_responses",
                    "correct_answer_json": "[0, 2]",
                    "response_json": "[0]",
                }
            )
        )
        self.assertTrue(
            exam_response_is_correct(
                {
                    "question_type": "hotspot",
                    "correct_answer_json": '{"x":20,"y":30,"width":10,"height":15}',
                    "response_json": '{"x":25,"y":40}',
                }
            )
        )


class QuestionFormValuesTestCase(unittest.TestCase):
    def test_invalid_edit_preserves_the_selected_correct_option(self):
        app = Flask(__name__)
        question = {
            "prompt": "Pregunta original",
            "explanation": "Retroalimentación original",
            "question_type": "multiple_choice",
            "options_json": '["A","B","C","D"]',
            "content_json": "{}",
            "correct_answer_json": "0",
        }
        submitted = {
            "prompt": "Pregunta editada",
            "explanation": "Retroalimentación editada",
            "question_type": "multiple_choice",
            "options": "A\nB\nC\nD",
            "correct_option": "3",
        }

        with app.test_request_context("/", method="POST", data=submitted):
            values = question_form_values(
                question,
                {"official": [], "methodology": [], "performance": []},
            )

        self.assertEqual(values["prompt"], "Pregunta editada")
        self.assertEqual(values["correct_option"], "3")


class SimulatorTestCase(unittest.TestCase):
    def setUp(self):
        database_url = os.environ.get("TEST_DATABASE_URL")
        if not database_url:
            self.skipTest("Define TEST_DATABASE_URL para ejecutar pruebas PostgreSQL.")
        dsn = parse_dsn(database_url)
        self.database_config = {
            "host": dsn.get("host", "localhost"),
            "database": dsn.get("dbname"),
            "user": dsn.get("user"),
            "password": dsn.get("password", ""),
            "port": int(dsn.get("port", "5432")),
            **({"sslmode": dsn["sslmode"]} if "sslmode" in dsn else {}),
        }
        self.schema = f"test_simulator_{uuid.uuid4().hex}"
        with psycopg2.connect(**self.database_config) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema))
                )
        self.test_database_config = {
            **self.database_config,
            "options": f"-c search_path={self.schema}",
        }
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE_CONFIG": self.test_database_config,
                "SECRET_KEY": "test-secret",
                "WTF_CSRF_ENABLED": False,
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        if hasattr(self, "schema"):
            with psycopg2.connect(**self.database_config) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        sql.SQL("DROP SCHEMA {} CASCADE").format(
                            sql.Identifier(self.schema)
                        )
                    )

    @contextmanager
    def connect(self):
        with psycopg2.connect(
            **self.test_database_config, cursor_factory=RealDictCursor
        ) as connection:
            yield connection

    def add_privileged_account(self, role, username, email):
        with self.app.app_context():
            user_id = create_superuser_account(
                get_db(),
                username=username,
                first_name="Admin",
                first_surname="Test",
                primary_phone="+573001234567",
                email=email,
                password="long-test-password",
                role=role,
            )
            get_db().commit()
        return user_id

    def create_student_as_admin(self, data):
        # Inicia sesión como Administrador para probar el único flujo permitido.
        if not hasattr(self, "administrator_email"):
            self.add_privileged_account(
                "Administrator",
                "administrator",
                "administrator@example.com",
            )
            self.administrator_email = "administrator@example.com"
        self.client.post("/logout")
        self.client.post(
            "/login",
            data={
                "email": self.administrator_email,
                "password": "long-test-password",
            },
        )
        response = self.client.post("/admin/users", data=data)
        self.client.post("/logout")
        return response

    def register(self):
        # Crea el estudiante desde el panel administrativo y luego inicia su sesión.
        response = self.create_student_as_admin(
            {
                "username": "student",
                "first_name": "Ana",
                "second_name": "María",
                "first_surname": "Pérez",
                "second_surname": "López",
                "document_id": "CC-12345",
                "primary_phone": "+573001234567",
                "secondary_phone": "+573101234567",
                "email": "student@example.com",
                "password": "long-test-password",
                "confirmation": "long-test-password",
            }
        )
        self.assertEqual(response.status_code, 302)
        return self.client.post(
            "/login",
            data={
                "email": "student@example.com",
                "password": "long-test-password",
            },
            follow_redirects=True,
        )

    def add_questions(self, count):
        question_cells = [
            cell
            for cell, quota in OFFICIAL_EXAM_DISTRIBUTIONS[180].items()
            for _ in range(quota)
        ]
        with self.connect() as db:
            for index in range(count):
                eco_domain, methodology = question_cells[index % len(question_cells)]
                cursor = db.execute(
                    "INSERT INTO questions "
                    "(prompt, options_json, option_feedback_json, correct_option, "
                    "explanation, created_at) VALUES (%s, %s, %s, %s, %s, 1) "
                    "RETURNING id",
                    (
                        f"Pregunta ficticia {index + 1}",
                        json.dumps(["Respuesta correcta", "Respuesta alternativa"]),
                        json.dumps(
                            [
                                "Esta es la alternativa correcta para la pregunta.",
                                "Esta alternativa no coincide con la respuesta definida.",
                            ]
                        ),
                        0,
                        "La primera alternativa es correcta porque así se definió en el ejercicio.",
                    ),
                )
                question_id = cursor.fetchone()["id"]
                db.execute(
                    "INSERT INTO question_performance_domains "
                    "VALUES (%s, 'governance')",
                    (question_id,),
                )
                db.execute(
                    "INSERT INTO question_eco_domains VALUES (%s, %s)",
                    (question_id, eco_domain),
                )
                db.execute(
                    "INSERT INTO question_methodologies VALUES (%s, %s)",
                    (question_id, methodology),
                )

    def selected_filters(self):
        return {"axis": "performance", "category": ["governance"]}

    def test_registration_login_and_password_hashing(self):
        response = self.register()
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Tu espacio de pr\xc3\xa1ctica", response.data)
        with self.connect() as db:
            user = db.execute(
                "SELECT id, password_hash, first_name, second_name, first_surname, "
                "second_surname, document_id, primary_phone, secondary_phone "
                "FROM users"
            ).fetchone()
            id_type = db.execute(
                "SELECT udt_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "AND table_name = 'users' AND column_name = 'id'"
            ).fetchone()["udt_name"]
            profile = db.execute(
                "SELECT email, registration_date, last_login_at, status, "
                "question_history_json FROM user_profiles"
            ).fetchone()
        self.assertTrue(check_password_hash(user["password_hash"], "long-test-password"))
        self.assertEqual(id_type, "uuid")
        uuid.UUID(str(user["id"]))
        self.assertIsNotNone(self.client.get_cookie("session"))
        self.assertEqual(user["first_name"], "Ana")
        self.assertEqual(user["second_name"], "María")
        self.assertEqual(user["first_surname"], "Pérez")
        self.assertEqual(user["second_surname"], "López")
        self.assertEqual(user["document_id"], "CC-12345")
        self.assertEqual(user["primary_phone"], "+573001234567")
        self.assertEqual(user["secondary_phone"], "+573101234567")
        self.assertNotEqual(user["password_hash"], "long-test-password")
        self.assertEqual(profile["email"], "student@example.com")
        self.assertIsNotNone(profile["registration_date"])
        self.assertIsNone(profile["last_login_at"])
        self.assertEqual(profile["status"], "active")
        self.assertEqual(
            json.loads(profile["question_history_json"]),
            {
                "new": [],
                "incorrect": [],
                "favorites": [],
                "correct": [],
                "mixed": [],
            },
        )

        self.client.post("/logout")
        response = self.client.post(
            "/login",
            data={"email": "student@example.com", "password": "long-test-password"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Tu espacio de pr\xc3\xa1ctica", response.data)
        with self.connect() as db:
            profile = db.execute(
                "SELECT last_login_at FROM user_profiles"
            ).fetchone()
        self.assertIsNotNone(profile["last_login_at"])

    def test_database_initialization_backfills_profiles_idempotently(self):
        with self.connect() as db:
            db.execute(
                "INSERT INTO users "
                "(username, email, password_hash, created_at, first_name, "
                "first_surname, primary_phone) "
                "VALUES ('legacy', 'legacy@example.com', 'hash', 123.0, "
                "'Legacy', 'Account', '+573001234567')"
            )

        with self.app.app_context():
            init_db()
            init_db()

        with self.connect() as db:
            profile = db.execute(
                "SELECT email, registration_date FROM user_profiles "
                "WHERE email = 'legacy@example.com'"
            ).fetchone()
            profile_count = db.execute(
                "SELECT COUNT(*) AS count FROM user_profiles "
                "WHERE email = 'legacy@example.com'"
            ).fetchone()["count"]
        self.assertEqual(profile["email"], "legacy@example.com")
        self.assertEqual(profile["registration_date"], 123.0)
        self.assertEqual(profile_count, 1)

    def test_duplicate_account_is_rejected(self):
        self.register()
        response = self.create_student_as_admin(
            {
                "username": "another",
                "first_name": "Ana",
                "first_surname": "Pérez",
                "primary_phone": "+573001234567",
                "email": "STUDENT@example.com",
                "password": "long-test-password",
                "confirmation": "long-test-password",
            }
        )
        self.assertEqual(response.status_code, 302)
        with self.connect() as db:
            account_count = db.execute(
                "SELECT COUNT(*) AS count FROM users "
                "WHERE account_role = 'user'"
            ).fetchone()["count"]
        self.assertEqual(account_count, 1)

    def test_registration_requires_first_name_surname_and_primary_phone(self):
        response = self.create_student_as_admin(
            {
                "username": "incomplete",
                "first_name": "Ana",
                "first_surname": "",
                "primary_phone": "",
                "email": "incomplete@example.com",
                "password": "long-test-password",
                "confirmation": "long-test-password",
            }
        )
        self.assertEqual(response.status_code, 302)
        with self.connect() as db:
            account_count = db.execute(
                "SELECT COUNT(*) AS count FROM users"
            ).fetchone()["count"]
        self.assertEqual(account_count, 0)

    def test_registration_rejects_phone_without_country_code(self):
        response = self.create_student_as_admin(
            {
                "username": "badphone",
                "first_name": "Ana",
                "first_surname": "Pérez",
                "primary_phone": "3001234567",
                "email": "badphone@example.com",
                "password": "long-test-password",
                "confirmation": "long-test-password",
            }
        )
        self.assertEqual(response.status_code, 302)
        with self.connect() as db:
            account_count = db.execute(
                "SELECT COUNT(*) AS count FROM users"
            ).fetchone()["count"]
        self.assertEqual(account_count, 0)

    def test_all_methodology_and_eco_domain_pairs_are_allowed(self):
        with self.connect() as db:
            pairs = {
                (row["methodology_id"], row["eco_domain_id"])
                for row in db.execute(
                    "SELECT methodology_id, eco_domain_id FROM valid_combinations"
                )
            }
            question_count = db.execute(
                "SELECT COUNT(*) AS count FROM questions"
            ).fetchone()["count"]
        self.assertEqual(len(pairs), 6)
        self.assertEqual(question_count, 0)

    def test_admin_and_owner_panels_are_role_protected(self):
        self.assertEqual(self.client.get("/register").status_code, 404)
        self.add_privileged_account(
            "Administrator", "administrator", "administrator@example.com"
        )
        self.client.post("/logout")
        response = self.client.post(
            "/login",
            data={
                "email": "administrator@example.com",
                "password": "long-test-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/admin"))
        self.assertEqual(self.client.get("/admin").status_code, 200)
        self.assertEqual(self.client.get("/admin/users").status_code, 200)
        self.assertEqual(self.client.get("/admin/questions").status_code, 200)
        self.assertEqual(
            self.client.get("/admin/questions?route=performance").status_code,
            200,
        )
        self.assertEqual(
            self.client.get("/admin/questions?route=performance&category=governance").status_code,
            200,
        )
        self.assertEqual(
            self.client.get("/admin/questions?route=invalid").status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                "/admin/users",
                data={
                    "username": "student",
                    "first_name": "Ana",
                    "first_surname": "Pérez",
                    "primary_phone": "+573001234567",
                    "email": "student@example.com",
                    "password": "long-test-password",
                    "confirmation": "long-test-password",
                },
            ).status_code,
            302,
        )
        self.assertEqual(self.client.get("/admin/administrators").status_code, 403)
        self.assertEqual(
            self.client.post(
                "/admin/administrators",
                data={
                    "username": "not-allowed",
                    "first_name": "No",
                    "first_surname": "Owner",
                    "primary_phone": "+573001234567",
                    "email": "no-owner@example.com",
                    "password": "long-test-password",
                    "confirmation": "long-test-password",
                },
            ).status_code,
            403,
        )

        self.client.post("/logout")
        self.add_privileged_account("Owner", "owner", "owner@example.com")
        response = self.client.post(
            "/login",
            data={"email": "owner@example.com", "password": "long-test-password"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get("/admin/administrators").status_code, 200)

    def test_administrator_can_view_student_tests_and_performance(self):
        self.register()
        self.add_questions(30)
        started = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        exam_id = int(urlsplit(started.headers["Location"]).path.rsplit("/", 1)[1]
        )
        with self.connect() as db:
            question_id = db.execute(
                "SELECT question_id FROM exam_questions "
                "WHERE exam_id = %s ORDER BY position LIMIT 1",
                (exam_id,),
            ).fetchone()["question_id"]
            student_id = db.execute(
                "SELECT id FROM users WHERE username = 'student'"
            ).fetchone()["id"]
        self.client.post(
            f"/exams/{exam_id}/answer",
            data={
                "action": "finish",
                "question_id": question_id,
                "selected_option": "0",
            },
        )
        with self.connect() as db:
            # Agrega pruebas vacías para comprobar la paginación de 12 elementos.
            for offset in range(1, 14):
                db.execute(
                    "INSERT INTO exams "
                    "(user_id, requested_count, filters_json, started_at, "
                    "expires_at, ended_at, status) "
                    "VALUES (%s, 15, '{}', %s, %s, %s, 'completed')",
                    (
                        student_id,
                        time.time() - offset * 100,
                        time.time() + 1000,
                        time.time() - offset * 100,
                    ),
                )

        self.client.post("/logout")
        self.client.post(
            "/login",
            data={
                "email": self.administrator_email,
                "password": "long-test-password",
            },
        )
        performance = self.client.get(
            f"/admin/users/{student_id}/performance"
        )
        self.assertEqual(performance.status_code, 200)
        self.assertIn(b"Rendimiento del estudiante", performance.data)
        self.assertIn(f"Prueba #{exam_id}".encode(), performance.data)
        self.assertIn("Últimas 12 pruebas".encode(), performance.data)
        self.assertIn(b"N\xc3\xbamero de pruebas totales", performance.data)
        self.assertIn(b"Rendimiento por ruta y tem\xc3\xa1tica", performance.data)
        self.assertIn(b"Dominios de desempe\xc3\xb1o", performance.data)
        self.assertIn(b"Dominios ECO", performance.data)
        self.assertIn(b"Enfoques de desarrollo", performance.data)
        self.assertIn(b"P\xc3\xa1gina 1 de 2", performance.data)
        second_page = self.client.get(
            f"/admin/users/{student_id}/performance?page=2"
        )
        self.assertEqual(second_page.status_code, 200)
        self.assertIn(b"P\xc3\xa1gina 2 de 2", second_page.data)
        results = self.client.get(
            f"/admin/users/{student_id}/exams/{exam_id}/results"
        )
        self.assertEqual(results.status_code, 200)
        self.assertIn(b"Score global", results.data)

        self.client.post("/logout")
        self.client.post(
            "/login",
            data={
                "email": "student@example.com",
                "password": "long-test-password",
            },
        )
        self.assertEqual(
            self.client.get(f"/admin/users/{student_id}/performance").status_code,
            403,
        )

    def test_admin_can_create_edit_and_validate_bank_questions(self):
        self.add_privileged_account(
            "Administrator", "administrator", "administrator@example.com"
        )
        self.client.post(
            "/login",
            data={
                "email": "administrator@example.com",
                "password": "long-test-password",
            },
        )
        question_data = {
            "prompt": "Pregunta administrativa",
            "question_type": "multiple_choice",
            "options": "Primera opción\nSegunda opción\nTercera opción\nCuarta opción",
            "correct_option": "2",
            "explanation": "La segunda opción es correcta.",
            "performance_domain": "governance",
            "eco_domain": "processes",
            "methodology": "agile_hybrid",
        }

        response = self.client.post(
            "/admin/questions/new?kind=manual", data=question_data
        )

        self.assertEqual(response.status_code, 302)
        with self.connect() as db:
            manual = db.execute(
                "SELECT question_id, status, category_type, category_value, "
                "interaction_config, feedback FROM manual_question_bank "
                "WHERE stem = %s",
                ("Pregunta administrativa",),
            ).fetchone()
            manual_question = db.execute(
                "SELECT source_type, correct_option, question_type, active "
                "FROM questions WHERE id = %s",
                (manual["question_id"],),
            ).fetchone()
            tags = {
                "performance": db.execute(
                    "SELECT domain_id FROM question_performance_domains "
                    "WHERE question_id = %s",
                    (manual["question_id"],),
                ).fetchone()["domain_id"],
                "eco": db.execute(
                    "SELECT eco_domain_id FROM question_eco_domains "
                    "WHERE question_id = %s",
                    (manual["question_id"],),
                ).fetchone()["eco_domain_id"],
                "methodology": db.execute(
                    "SELECT methodology_id FROM question_methodologies "
                    "WHERE question_id = %s",
                    (manual["question_id"],),
                ).fetchone()["methodology_id"],
            }
        self.assertTrue(manual["status"])
        self.assertEqual(manual["feedback"], "La segunda opción es correcta.")
        self.assertEqual(manual["category_type"], "performance_domain")
        self.assertEqual(manual["category_value"], "governance")
        self.assertEqual(manual["interaction_config"]["max_Selections"], 1)
        self.assertEqual(manual["interaction_config"]["correct_answers"], ["B"])
        self.assertEqual(manual_question["source_type"], "general")
        self.assertEqual(manual_question["correct_option"], 1)
        self.assertEqual(manual_question["question_type"], "multiple_choice")
        self.assertEqual(manual_question["active"], 1)
        self.assertEqual(
            tags,
            {
                "performance": "governance",
                "eco": "processes",
                "methodology": "agile_hybrid",
            },
        )

        response = self.client.post(
            "/admin/questions/new?kind=manual",
            data={
                **question_data,
                "prompt": "Selecciona ambas respuestas.",
                "question_type": "multiple_responses",
                "correct_options": "1\n3",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.connect() as db:
            multiple = db.execute(
                "SELECT q.question_type, q.correct_answer_json "
                "FROM questions q JOIN manual_question_bank b ON b.question_id = q.id "
                "WHERE b.stem = %s",
                ("Selecciona ambas respuestas.",),
            ).fetchone()
        self.assertEqual(multiple["question_type"], "multiple_responses")
        self.assertEqual(json.loads(multiple["correct_answer_json"]), [0, 2])

        case_data = {
            **question_data,
            "prompt": "Caso de proyecto: el equipo detecta un riesgo crítico.",
            "question_type": "case_set",
        }
        for index in range(1, 4):
            case_data[f"case_prompt_{index}"] = f"Decisión encadenada {index}?"
            case_data[f"case_options_{index}"] = (
                "Primera\nSegunda\nTercera\nCuarta"
            )
            case_data[f"case_correct_{index}"] = str(index)
        response = self.client.post(
            "/admin/questions/new?kind=manual", data=case_data
        )
        self.assertEqual(response.status_code, 302)
        with self.connect() as db:
            case = db.execute(
                "SELECT q.content_json, q.correct_answer_json "
                "FROM questions q JOIN manual_question_bank b ON b.question_id = q.id "
                "WHERE b.stem = %s",
                (case_data["prompt"],),
            ).fetchone()
        self.assertEqual(len(json.loads(case["content_json"])["questions"]), 3)
        self.assertEqual(json.loads(case["correct_answer_json"]), [0, 1, 2])

        response = self.client.post(
            "/admin/questions/new?kind=automated",
            data={**question_data, "prompt": "Pregunta automática"},
        )
        self.assertEqual(response.status_code, 302)
        with self.connect() as db:
            automated = db.execute(
                "SELECT id, question_id, status, validation_status "
                "FROM automated_question_bank WHERE question = %s",
                ("Pregunta automática",),
            ).fetchone()
        self.assertEqual(automated["status"], "inactive")
        self.assertEqual(automated["validation_status"], "pending")

        ajax_response = self.client.post(
            f"/admin/questions/automated/{automated['id']}/status",
            data={"validation_status": "approved"},
            headers={
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        self.assertEqual(ajax_response.status_code, 200)
        self.assertIsNone(ajax_response.headers.get("Location"))
        self.assertEqual(ajax_response.get_json()["validation"], "approved")
        self.assertTrue(ajax_response.get_json()["available"])
        with self.connect() as db:
            approved = db.execute(
                "SELECT b.status, b.validation_status, q.active "
                "FROM automated_question_bank b "
                "JOIN questions q ON q.id = b.question_id WHERE b.id = %s",
                (automated["id"],),
            ).fetchone()
        self.assertEqual(approved["status"], "active")
        self.assertEqual(approved["validation_status"], "approved")
        self.assertEqual(approved["active"], 1)

        rejected_response = self.client.post(
            f"/admin/questions/automated/{automated['id']}/status",
            data={"validation_status": "rejected"},
            headers={
                "Accept": "application/json",
                "X-Requested-With": "XMLHttpRequest",
            },
        )
        self.assertEqual(rejected_response.status_code, 200)
        self.assertIsNone(rejected_response.headers.get("Location"))
        self.assertEqual(rejected_response.get_json()["validation"], "rejected")
        self.assertFalse(rejected_response.get_json()["available"])
        with self.connect() as db:
            rejected = db.execute(
                "SELECT b.status, b.validation_status, q.active "
                "FROM automated_question_bank b "
                "JOIN questions q ON q.id = b.question_id WHERE b.id = %s",
                (automated["id"],),
            ).fetchone()
        self.assertEqual(rejected["status"], "inactive")
        self.assertEqual(rejected["validation_status"], "rejected")
        self.assertEqual(rejected["active"], 0)

    def test_question_has_one_tag_per_axis_and_can_cross_the_three_axes(self):
        with self.connect() as db:
            question_id = db.execute(
                "INSERT INTO questions "
                "(prompt, options_json, correct_option, explanation, created_at) "
                "VALUES ('test', '[\"A\",\"B\"]', 0, 'test', 1) RETURNING id"
            ).fetchone()["id"]
            db.execute(
                "INSERT INTO question_performance_domains VALUES (%s, 'governance')",
                (question_id,),
            )
            db.execute(
                "INSERT INTO question_methodologies VALUES (%s, 'agile_hybrid')",
                (question_id,),
            )
            db.execute(
                "INSERT INTO question_eco_domains VALUES (%s, 'people')",
                (question_id,),
            )
            with self.assertRaises(psycopg2.errors.RaiseException):
                db.execute(
                    "INSERT INTO question_performance_domains VALUES (%s, 'scope')",
                    (question_id,),
                )
            db.rollback()

    def test_exact_exam_size_is_required(self):
        self.register()
        filters = self.selected_filters()
        baseline = self.client.get(
            "/practice/availability",
            query_string=urlencode(
                {**filters, "mode": "practice", "length": "30"}, doseq=True
            ),
        ).get_json()["available"]
        self.add_questions(4)
        response = self.client.post(
            "/practice/start",
            data={**filters, "length": "30"},
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            f"Hay {baseline + 4} preguntas compatibles; se necesitan 30".encode(),
            response.data,
        )
        with self.connect() as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) AS count FROM exams").fetchone()["count"],
                0,
            )

    def test_supported_sizes_use_exact_count_and_total_time(self):
        self.register()
        self.add_questions(180)
        filters = self.selected_filters()
        for length in (15, 30, 60, 180):
            mode = "practice" if length in (15, 30) else "official"
            response = self.client.post(
                "/practice/start",
                data={
                    **(filters if mode == "practice" else {}),
                    "mode": mode,
                    "length": str(length),
                },
            )
            self.assertEqual(response.status_code, 302)
            exam_id = int(urlsplit(response.headers["Location"]).path.rsplit("/", 1)[1])
            with self.connect() as db:
                exam = db.execute(
                    "SELECT requested_count, started_at, expires_at "
                    "FROM exams WHERE id = %s",
                    (exam_id,),
                ).fetchone()
                question_count = db.execute(
                    "SELECT COUNT(*) AS count FROM exam_questions WHERE exam_id = %s",
                    (exam_id,),
                ).fetchone()["count"]
                first_question = db.execute(
                    "SELECT question_id FROM exam_questions WHERE exam_id = %s "
                    "ORDER BY position LIMIT 1",
                    (exam_id,),
                ).fetchone()["question_id"]
            self.assertEqual(exam["requested_count"], length)
            self.assertEqual(question_count, length)
            self.assertEqual(exam["expires_at"] - exam["started_at"], length * 69)
            if mode == "official":
                with self.connect() as db:
                    distributions = db.execute(
                        "SELECT eco.eco_domain_id, methodology.methodology_id, "
                        "COUNT(*) AS count FROM exam_questions eq "
                        "JOIN question_eco_domains eco ON eco.question_id = eq.question_id "
                        "JOIN question_methodologies methodology "
                        "ON methodology.question_id = eq.question_id "
                        "WHERE eq.exam_id = %s "
                        "GROUP BY eco.eco_domain_id, methodology.methodology_id",
                        (exam_id,),
                    ).fetchall()
                self.assertEqual(
                    {
                        (row["eco_domain_id"], row["methodology_id"]): row["count"]
                        for row in distributions
                    },
                    OFFICIAL_EXAM_DISTRIBUTIONS[length],
                )
            self.client.post(
                f"/exams/{exam_id}/answer",
                data={"question_id": first_question, "action": "finish"},
            )

    def test_exam_timer_answers_pending_and_review(self):
        self.register()
        self.add_questions(30)
        response = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        self.assertEqual(response.status_code, 302)
        exam_path = response.headers["Location"]
        exam_id = int(urlsplit(exam_path).path.rsplit("/", 1)[1])
        with self.connect() as db:
            exam = db.execute(
                "SELECT * FROM exams WHERE id = %s", (exam_id,)
            ).fetchone()
            self.assertEqual(exam["expires_at"] - exam["started_at"], 30 * 69)
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) AS count FROM user_question_states"
                ).fetchone()["count"],
                30,
            )
            first_question = db.execute(
                "SELECT question_id FROM exam_questions "
                "WHERE exam_id = %s ORDER BY position LIMIT 1",
                (exam_id,),
            ).fetchone()["question_id"]
            second_question = db.execute(
                "SELECT question_id FROM exam_questions "
                "WHERE exam_id = %s ORDER BY position LIMIT 1 OFFSET 1",
                (exam_id,),
            ).fetchone()["question_id"]
            third_question = db.execute(
                "SELECT question_id FROM exam_questions "
                "WHERE exam_id = %s ORDER BY position LIMIT 1 OFFSET 2",
                (exam_id,),
            ).fetchone()["question_id"]
            fourth_question = db.execute(
                "SELECT question_id FROM exam_questions "
                "WHERE exam_id = %s ORDER BY position LIMIT 1 OFFSET 3",
                (exam_id,),
            ).fetchone()["question_id"]

        bank_page = self.client.get("/bank")
        self.assertEqual(bank_page.status_code, 200)

        page = self.client.get(exam_path)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Pregunta 1 de 30", page.data)

        self.client.post(
            f"/exams/{exam_id}/answer",
            data={
                "question_id": first_question,
                "selected_option": "0",
                "action": "answer",
            },
        )
        self.client.post(
            f"/exams/{exam_id}/answer",
            data={"question_id": second_question, "action": "save"},
        )
        self.client.post(f"/bank/{second_question}/favorite")
        self.client.post(
            f"/exams/{exam_id}/answer",
            data={
                "question_id": third_question,
                "selected_option": "1",
                "action": "answer",
            },
        )
        self.client.post(
            f"/exams/{exam_id}/answer",
            data={
                "question_id": fourth_question,
                "selected_option": "0",
                "action": "answer",
            },
        )
        self.client.post(
            f"/exams/{exam_id}/answer",
            data={"question_id": fourth_question, "action": "save"},
        )
        response = self.client.post(
            f"/exams/{exam_id}/answer",
            data={"question_id": second_question, "action": "finish"},
        )
        self.assertEqual(response.status_code, 302)

        response = self.client.get(f"/exams/{exam_id}/results")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Respuestas correctas", response.data)
        self.assertIn(b"Respuestas equivocadas", response.data)
        self.assertIn(b"Para revisar", response.data)
        self.assertNotIn(b"Ambas", response.data)
        self.assertIn(b"results-actions", response.data)
        self.assertIn(b"kind=all", response.data)
        self.assertIn(
            b"<span>Respuestas correctas:</span><strong class=\"result-count correct\">2</strong>",
            response.data,
        )
        self.assertIn(
            b"<span>Respuestas equivocadas:</span><strong class=\"result-count incorrect\">28</strong>",
            response.data,
        )
        self.assertIn(
            b"<span>Para revisar:</span><strong class=\"result-count pending\">1</strong>",
            response.data,
        )
        self.assertIn(
            b"<span>Sin responder:</span><strong class=\"result-count unanswered\">27</strong>",
            response.data,
        )
        self.assertIn(b">7%</p>", response.data)
        with self.connect() as db:
            status = db.execute(
                "SELECT status FROM exams WHERE id = %s", (exam_id,)
            ).fetchone()["status"]
            state_count = db.execute(
                "SELECT COUNT(*) AS count FROM user_question_states"
            ).fetchone()["count"]
            pending_count = db.execute(
                "SELECT COUNT(*) AS count FROM user_question_states WHERE pending = 1"
            ).fetchone()["count"]
            favorite_count = db.execute(
                "SELECT COUNT(*) AS count FROM user_question_states WHERE favorite = 1"
            ).fetchone()["count"]
            answer_count = db.execute(
                "SELECT COUNT(*) AS count FROM exam_answers WHERE exam_id = %s",
                (exam_id,),
            ).fetchone()["count"]
        self.assertEqual(status, "completed")
        self.assertEqual(state_count, 30)
        self.assertEqual(pending_count, 28)
        self.assertEqual(favorite_count, 1)
        self.assertEqual(answer_count, 3)

        correct_review = self.client.get(
            f"/exams/{exam_id}/review?kind=correct"
        )
        self.assertIn(b"<strong>A.</strong>", correct_review.data)
        self.assertNotIn("Opción:".encode(), correct_review.data)
        self.assertIn(b"review-option correct", correct_review.data)
        self.assertIn(b"Correcta", correct_review.data)
        self.assertIn(b"Tu respuesta", correct_review.data)
        self.assertIn(b"Retroalimentaci", correct_review.data)
        incorrect_review = self.client.get(
            f"/exams/{exam_id}/review?kind=incorrect"
        )
        self.assertIn(b"Equivocada", incorrect_review.data)
        self.assertIn(b"Tu respuesta es incorrecta", incorrect_review.data)
        self.assertIn(b"no coincide con la respuesta definida", incorrect_review.data)
        self.assertIn(b"Retroalimentaci", incorrect_review.data)
        all_review = self.client.get(f"/exams/{exam_id}/review?kind=all")
        self.assertIn(b"Correcta", all_review.data)
        self.assertIn(b"Incorrecta", all_review.data)
        self.assertEqual(
            self.client.get(f"/exams/{exam_id}/review?kind=both").status_code,
            400,
        )
        pending_review = self.client.get(
            f"/exams/{exam_id}/review?kind=pending"
        )
        self.assertIn(b"review-option correct", pending_review.data)
        self.assertIn(b"review-option incorrect", pending_review.data)
        self.assertNotIn(b"review-option pending", pending_review.data)
        self.assertIn(b"Tu respuesta", pending_review.data)
        self.assertIn(b"Respuesta alternativa", pending_review.data)
        unanswered_review = self.client.get(
            f"/exams/{exam_id}/review?kind=unanswered"
        )
        self.assertIn(b"review-option unanswered", unanswered_review.data)
        self.assertIn(b"Sin respuesta registrada", unanswered_review.data)
        self.assertIn(b"Respuesta alternativa", unanswered_review.data)
        self.assertNotIn(b"Tu respuesta", unanswered_review.data)
        self.assertNotIn(b"review-option-status", unanswered_review.data)
        pending_bank = self.client.get("/bank?kind=pending")
        self.assertIn(b"Justificaci", pending_bank.data)
        self.assertIn(b"Preguntas para revisar", pending_bank.data)
        self.assertIn(b"Respuesta alternativa", pending_bank.data)
        self.assertIn(b"Tu respuesta", pending_bank.data)
        self.assertIn(b"<strong>A.</strong>", pending_bank.data)
        self.assertNotIn("Opción:".encode(), pending_bank.data)
        unanswered_bank = self.client.get("/bank?kind=unanswered")
        self.assertIn(b"Respuesta alternativa", unanswered_bank.data)
        self.assertIn(b"Justificaci", unanswered_bank.data)
        self.assertNotIn(b"Tu respuesta", unanswered_bank.data)
        self.assertNotIn(b"review-option-status", unanswered_bank.data)

    def test_exam_navigation_saves_answers_allows_skips_and_finishes_on_last(self):
        self.register()
        self.add_questions(30)
        started = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        exam_id = int(urlsplit(started.headers["Location"]).path.rsplit("/", 1)[1])
        with self.connect() as db:
            question_ids = [
                row["question_id"]
                for row in db.execute(
                    "SELECT question_id FROM exam_questions WHERE exam_id = %s "
                    "ORDER BY position",
                    (exam_id,),
                )
            ]

        first = self.client.post(
            f"/exams/{exam_id}/answer",
            data={
                "action": "next",
                "question_id": question_ids[0],
                "selected_option": "0",
            },
        )
        self.assertTrue(first.headers["Location"].endswith("?question=2"))
        with self.connect() as db:
            saved_answer = db.execute(
                "SELECT response_json FROM exam_answers "
                "WHERE exam_id = %s AND question_id = %s",
                (exam_id, question_ids[0]),
            ).fetchone()
        self.assertEqual(json.loads(saved_answer["response_json"]), 0)

        previous = self.client.post(
            f"/exams/{exam_id}/answer",
            data={"action": "previous", "question_id": question_ids[1]},
        )
        self.assertTrue(previous.headers["Location"].endswith("?question=1"))
        saved = self.client.post(
            f"/exams/{exam_id}/answer",
            data={"action": "save", "question_id": question_ids[1]},
        )
        self.assertTrue(saved.headers["Location"].endswith("?question=3"))
        with self.connect() as db:
            question_saved = db.execute(
                "SELECT marked_saved FROM exam_questions "
                "WHERE exam_id = %s AND question_id = %s",
                (exam_id, question_ids[1]),
            ).fetchone()
        self.assertEqual(question_saved["marked_saved"], 1)

        last_page = self.client.get(f"/exams/{exam_id}?question=30")
        self.assertIn(b"Finalizar la prueba", last_page.data)
        self.assertNotIn(b"Siguiente pregunta", last_page.data)
        last_saved = self.client.post(
            f"/exams/{exam_id}/answer",
            data={"action": "save", "question_id": question_ids[29]},
        )
        self.assertTrue(last_saved.headers["Location"].endswith(f"/exams/{exam_id}/results"))
        with self.connect() as db:
            exam = db.execute(
                "SELECT status FROM exams WHERE id = %s", (exam_id,)
            ).fetchone()
        self.assertEqual(exam["status"], "completed")

    def test_personal_bank_filters_questions_by_route(self):
        dashboard = self.register()
        for route in PRACTICE_ROUTES.values():
            self.assertIn(route["label"].encode(), dashboard.data)
            for label in route["categories"].values():
                self.assertIn(f"Ver pruebas de {label}".encode(), dashboard.data)
                self.assertNotIn(f"Ver preguntas de {label}".encode(), dashboard.data)
        self.add_questions(30)
        started = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        exam_id = int(urlsplit(started.headers["Location"]).path.rsplit("/", 1)[1])
        with self.connect() as db:
            question_id = db.execute(
                "SELECT question_id FROM exam_questions "
                "WHERE exam_id = %s ORDER BY position LIMIT 1",
                (exam_id,),
            ).fetchone()["question_id"]
        self.client.post(
            f"/exams/{exam_id}/answer",
            data={
                "action": "answer",
                "question_id": question_id,
                "selected_option": "0",
            },
        )
        self.client.post(
            f"/exams/{exam_id}/answer",
            data={"action": "finish", "question_id": question_id},
        )
        second_started = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        second_exam_id = int(
            urlsplit(second_started.headers["Location"]).path.rsplit("/", 1)[1]
        )
        self.client.post(
            f"/exams/{second_exam_id}/answer",
            data={
                "action": "answer",
                "question_id": question_id,
                "selected_option": "1",
            },
        )
        self.client.post(
            f"/exams/{second_exam_id}/answer",
            data={"action": "finish", "question_id": question_id},
        )
        with self.connect() as db:
            db.execute(
                "UPDATE exams SET started_at = %s WHERE id = %s",
                (time.time() - 2 * 24 * 60 * 60, exam_id),
            )
        history = self.client.get("/practice/history/performance/governance")
        self.assertEqual(history.status_code, 200)
        self.assertIn(b"Pruebas de Gobernanza", history.data)
        self.assertIn(b"Presentada el", history.data)
        self.assertIn(b"Ver resultados", history.data)
        self.assertEqual(history.data.count(b"Ver resultados"), 2)
        self.assertEqual(history.data.count(b"exam-list"), 1)
        best_history = self.client.get(
            "/practice/history/performance/governance?sort=best"
        )
        self.assertLess(
            best_history.data.index(f"Prueba {exam_id}".encode()),
            best_history.data.index(f"Prueba {second_exam_id}".encode()),
        )
        with self.connect() as db:
            latest_answer_at = db.execute(
                "SELECT answered_at FROM exam_answers "
                "WHERE exam_id = %s AND question_id = %s",
                (second_exam_id, question_id),
            ).fetchone()["answered_at"]
            second_exam_started_at = db.execute(
                "SELECT started_at FROM exams WHERE id = %s",
                (second_exam_id,),
            ).fetchone()["started_at"]
            question_prompt = db.execute(
                "SELECT prompt FROM questions WHERE id = %s",
                (question_id,),
            ).fetchone()["prompt"]
        answer_date = datetime.fromtimestamp(
            latest_answer_at, APP_TIMEZONE
        ).strftime("%Y-%m-%d")
        exam_date = datetime.fromtimestamp(
            second_exam_started_at, APP_TIMEZONE
        ).strftime("%Y-%m-%d")
        dated_history = self.client.get(
            f"/practice/history/performance/governance?date={exam_date}"
        )
        self.assertEqual(dated_history.data.count(b"Ver resultados"), 1)
        self.assertIn(f"Prueba {second_exam_id}".encode(), dated_history.data)
        oldest_history = self.client.get(
            "/practice/history/performance/governance?sort=oldest"
        )
        self.assertLess(
            oldest_history.data.index(f"Prueba {exam_id}".encode()),
            oldest_history.data.index(f"Prueba {second_exam_id}".encode()),
        )
        worst_history = self.client.get(
            "/practice/history/performance/governance?sort=worst"
        )
        self.assertLess(
            worst_history.data.index(f"Prueba {second_exam_id}".encode()),
            worst_history.data.index(f"Prueba {exam_id}".encode()),
        )
        self.assertEqual(
            self.client.get(
                "/practice/history/performance/governance?date=not-a-date"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.get(
                "/practice/history/performance/governance?sort=invalid"
            ).status_code,
            400,
        )
        bank = self.client.get(
            "/bank?route=performance&category=governance"
        )
        self.assertEqual(bank.data.count(f"Pregunta ficticia".encode()), 30)
        self.assertIn(b"Respuesta alternativa", bank.data)
        self.assertIn(b"Tu respuesta", bank.data)
        self.assertIn(b"Respuesta agregada al banco personal:", bank.data)
        bank_html = bank.data.decode()
        card_end = bank_html.index("</article>", bank_html.index(question_prompt))
        card_start = bank_html.rfind(
            '<article class="panel review-card">', 0, card_end
        )
        question_card = bank_html[card_start:card_end]
        self.assertEqual(question_card.count(question_prompt), 1)
        self.assertIn("2 pruebas", question_card)
        self.assertIn("Respuesta alternativa", question_card)
        self.assertIn("Tu respuesta", question_card)
        dated_bank = self.client.get(
            "/bank?route=performance&category=governance"
            f"&date_from={answer_date}&date_to={answer_date}"
        )
        self.assertIn(b"Tu respuesta", dated_bank.data)
        self.assertEqual(
            self.client.get("/bank?date_from=not-a-date").status_code,
            400,
        )
        self.assertEqual(
            self.client.get(
                "/bank?date_from=2026-02-02&date_to=2026-02-01"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.get("/practice/history/invalid/category").status_code,
            404,
        )
        self.assertEqual(
            self.client.get("/practice/history/performance/people").status_code,
            404,
        )

        with self.connect() as db:
            user_id = db.execute(
                "SELECT id FROM users WHERE username = 'student'"
            ).fetchone()["id"]
            for route_id, route in PRACTICE_ROUTES.items():
                expected = db.execute(
                    f"SELECT COUNT(*) AS count FROM user_question_states s "
                    f"JOIN {route['table']} category "
                    "ON category.question_id = s.question_id "
                    "WHERE s.user_id = %s",
                    (user_id,),
                ).fetchone()["count"]
                response = self.client.get(f"/bank?route={route_id}")
                self.assertEqual(response.status_code, 200)
                self.assertIn(route["label"].encode(), response.data)
                self.assertEqual(response.data.count(b"Pregunta ficticia"), expected)
                for category_id, label in route["categories"].items():
                    category_expected = db.execute(
                        f"SELECT COUNT(*) AS count FROM user_question_states s "
                        f"JOIN {route['table']} category "
                        "ON category.question_id = s.question_id "
                        f"WHERE s.user_id = %s AND category.{route['column']} = %s",
                        (user_id, category_id),
                    ).fetchone()["count"]
                    category_response = self.client.get(
                        f"/bank?route={route_id}&category={category_id}"
                    )
                    self.assertEqual(category_response.status_code, 200)
                    self.assertIn(label.encode(), category_response.data)
                    self.assertEqual(
                        category_response.data.count(b"Pregunta ficticia"),
                        category_expected,
                    )
                    route_filter_response = self.client.get(
                        f"/bank?filter=route:{route_id}"
                    )
                    self.assertEqual(route_filter_response.status_code, 200)
                    self.assertEqual(
                        route_filter_response.data.count(b"Pregunta ficticia"),
                        expected,
                    )
                    theme_response = self.client.get(
                        f"/bank?filter=theme:{route_id}:{category_id}"
                    )
                    self.assertEqual(theme_response.status_code, 200)
                    self.assertIn(label.encode(), theme_response.data)
                    self.assertEqual(
                        theme_response.data.count(b"Pregunta ficticia"),
                        category_expected,
                    )
                    self.assertIn(b'name="filter"', theme_response.data)
                    self.assertNotIn(b'name="route"', theme_response.data)
                    self.assertNotIn(b'name="theme"', theme_response.data)

        self.assertEqual(self.client.get("/bank?route=invalid").status_code, 400)
        self.assertEqual(self.client.get("/bank?filter=invalid").status_code, 400)
        self.assertEqual(self.client.get("/bank?theme=invalid").status_code, 400)
        self.assertEqual(
            self.client.get("/bank?route=performance&category=people").status_code,
            400,
        )

    def test_expired_exam_is_finalized_as_expired(self):
        self.register()
        self.add_questions(30)
        response = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        exam_id = int(urlsplit(response.headers["Location"]).path.rsplit("/", 1)[1])
        with self.connect() as db:
            db.execute("UPDATE exams SET expires_at = 0 WHERE id = %s", (exam_id,))
        response = self.client.get(f"/exams/{exam_id}/results")
        self.assertEqual(response.status_code, 200)
        with self.connect() as db:
            exam = db.execute(
                "SELECT status FROM exams WHERE id = %s", (exam_id,)
            ).fetchone()
        self.assertEqual(exam["status"], "expired")

    def test_timeout_saves_the_current_answer_before_expiring_exam(self):
        self.register()
        self.add_questions(30)
        started = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        exam_id = int(urlsplit(started.headers["Location"]).path.rsplit("/", 1)[1])
        with self.connect() as db:
            question_id = db.execute(
                "SELECT question_id FROM exam_questions "
                "WHERE exam_id = %s AND position = 1",
                (exam_id,),
            ).fetchone()["question_id"]
            db.execute("UPDATE exams SET expires_at = 0 WHERE id = %s", (exam_id,))

        response = self.client.post(
            f"/exams/{exam_id}/answer",
            data={
                "action": "timeout",
                "question_id": question_id,
                "selected_option": "1",
            },
        )

        self.assertEqual(response.status_code, 302)
        with self.connect() as db:
            exam = db.execute(
                "SELECT status FROM exams WHERE id = %s", (exam_id,)
            ).fetchone()
            answer = db.execute(
                "SELECT response_json FROM exam_answers "
                "WHERE exam_id = %s AND question_id = %s",
                (exam_id, question_id),
            ).fetchone()
            state = db.execute(
                "SELECT pending FROM user_question_states "
                "WHERE question_id = %s",
                (question_id,),
            ).fetchone()
        self.assertEqual(exam["status"], "expired")
        self.assertEqual(json.loads(answer["response_json"]), 1)
        self.assertEqual(state["pending"], 0)

    def test_autosave_persists_answer_without_advancing_the_exam(self):
        self.register()
        self.add_questions(30)
        started = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        exam_id = int(urlsplit(started.headers["Location"]).path.rsplit("/", 1)[1])
        with self.connect() as db:
            question_id = db.execute(
                "SELECT question_id FROM exam_questions "
                "WHERE exam_id = %s AND position = 1",
                (exam_id,),
            ).fetchone()["question_id"]

        response = self.client.post(
            f"/exams/{exam_id}/answer",
            data={
                "action": "autosave",
                "question_id": question_id,
                "selected_option": "1",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"saved": True, "complete": True})
        with self.connect() as db:
            exam = db.execute(
                "SELECT status FROM exams WHERE id = %s", (exam_id,)
            ).fetchone()
            answer = db.execute(
                "SELECT response_json FROM exam_answers "
                "WHERE exam_id = %s AND question_id = %s",
                (exam_id, question_id),
            ).fetchone()
        self.assertEqual(exam["status"], "active")
        self.assertEqual(json.loads(answer["response_json"]), 1)

    def test_returning_to_practice_setup_finishes_the_active_exam(self):
        self.register()
        self.add_questions(30)
        started = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        exam_id = int(urlsplit(started.headers["Location"]).path.rsplit("/", 1)[1])

        response = self.client.get("/practice")

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            response.headers["Location"].endswith(f"/exams/{exam_id}/results")
        )
        with self.connect() as db:
            exam = db.execute(
                "SELECT status, ended_at FROM exams WHERE id = %s", (exam_id,)
            ).fetchone()
        self.assertEqual(exam["status"], "completed")
        self.assertIsNotNone(exam["ended_at"])

    def test_exam_and_personal_bank_are_private_to_each_user(self):
        self.register()
        self.add_questions(30)
        response = self.client.post(
            "/practice/start",
            data={**self.selected_filters(), "length": "30"},
        )
        exam_id = int(urlsplit(response.headers["Location"]).path.rsplit("/", 1)[1])

        self.client.post("/logout")
        second_user = self.create_student_as_admin(
            {
                "username": "another",
                "first_name": "Otro",
                "first_surname": "Estudiante",
                "primary_phone": "+573001234567",
                "email": "another@example.com",
                "password": "another-long-password",
                "confirmation": "another-long-password",
            }
        )
        self.assertEqual(second_user.status_code, 302)
        self.client.post(
            "/login",
            data={
                "email": "another@example.com",
                "password": "another-long-password",
            },
        )
        self.assertEqual(self.client.get(f"/exams/{exam_id}/results").status_code, 404)
        bank_page = self.client.get("/bank")
        self.assertIn(b"A\xc3\xban no hay preguntas", bank_page.data)


if __name__ == "__main__":
    unittest.main()
