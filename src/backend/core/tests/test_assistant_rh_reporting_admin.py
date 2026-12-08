"""Django admin reporting toggle (2A) and unified Excel export (2B) tests."""

from io import BytesIO
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.urls import reverse

import pytest
from openpyxl import load_workbook
from rest_framework.exceptions import PermissionDenied as DRFPermissionDenied

from core import assistant_rh_reporting
from core.factories import UserFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(name="superuser")
def fixture_superuser():
    """Active superuser allowed to manage reporting settings and export data."""
    return UserFactory(
        admin_email="superadmin-reporting@example.org", is_staff=True, is_superuser=True
    )


@pytest.fixture(name="staff_user")
def fixture_staff_user():
    """Active non-superuser staff account must be refused."""
    user = UserFactory(admin_email="staff-reporting@example.org", is_staff=True, is_superuser=False)
    user.user_permissions.add(
        *Permission.objects.filter(content_type__model="assistantrhinvitation")
    )
    return user


def test_reporting_view_forbids_non_superuser_staff(client, staff_user):
    """Non-superuser staff accounts must receive 403 on reporting GET and POST."""
    client.force_login(staff_user)
    url = reverse("admin:core_assistantrhinvitation_reporting")
    assert client.get(url).status_code == 403
    assert (
        client.post(url, {"action": "toggle_questions_sync", "enabled": "false"}).status_code == 403
    )


def test_reporting_view_renders_and_toggles_questions_sync(client, superuser):
    """Superusers can view current sync state and toggle Grist Questions sync."""
    client.force_login(superuser)
    url = reverse("admin:core_assistantrhinvitation_reporting")
    with patch.object(
        assistant_rh_reporting,
        "get_reporting_settings",
        return_value={
            "grist_questions_sync_enabled": True,
            "updated_at": "2026-12-03T10:00:00+00:00",
        },
    ):
        response = client.get(url)
    assert response.status_code == 200
    assert "Activée" in response.content.decode("utf-8")

    with patch.object(
        assistant_rh_reporting,
        "set_questions_sync_enabled",
        return_value={
            "grist_questions_sync_enabled": False,
            "updated_at": "2026-12-03T10:05:00+00:00",
        },
    ) as mock_set:
        post_response = client.post(url, {"action": "toggle_questions_sync", "enabled": "false"})
    assert post_response.status_code == 302
    mock_set.assert_called_once_with(superuser, False)


def test_reporting_view_exports_xlsx_and_validates_dates(client, superuser):
    """Verify superuser Excel export download and date validation."""
    client.force_login(superuser)
    url = reverse("admin:core_assistantrhinvitation_reporting")
    sample_rows = [
        {
            "ts": "2026-12-01T10:00:00+00:00",
            "turn_id": "a" * 32,
            "session_id": "conv-1",
            "turn_index": 0,
            "user_group": "@conversations",
            "selected_ministry": "matte",
            "question": "Congés ?",
            "answer": "Réponse MATTE",
            "theme": "conges",
            "rag_version": "v3",
            "chunk_selection_mode": "llm_selector",
            "dist_after_rerank": {"MATTE": 2},
            "total_time_ms": 900,
            "feedback_id": None,
            "feedback_ts": None,
            "feedback_stars": None,
            "feedback_helpful": None,
            "feedback_reasons_positive": "",
            "feedback_reasons_negative": "",
            "feedback_comment": "",
            "feedback_beta_scope": "",
            "feedback_error_category": "",
            "feedback_ai_reason": "",
        }
    ]
    with patch.object(
        assistant_rh_reporting,
        "export_questions_rows",
        return_value={"rows": sample_rows, "count": 1, "truncated": False},
    ) as mock_export:
        response = client.post(
            url,
            {
                "action": "export_xlsx",
                "since": "2026-12-01",
                "until": "2026-12-02",
                "ministry": "matte",
            },
        )
    assert response.status_code == 200
    assert (
        response["Content-Type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "no-store" in response["Cache-Control"]
    assert "assistant-rh-questions-" in response["Content-Disposition"]
    mock_export.assert_called_once()

    wb = load_workbook(BytesIO(response.content))
    ws = wb["Questions"]
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0][0] == "Date"
    assert rows[0][3] == "Question"
    assert rows[1][2] == "MATTE"
    assert rows[1][3] == "Congés ?"
    assert rows[1][13] is None or rows[1][13] == ""

    with patch.object(
        assistant_rh_reporting,
        "get_reporting_settings",
        return_value={"grist_questions_sync_enabled": True, "updated_at": None},
    ):
        invalid_response = client.post(
            url,
            {"action": "export_xlsx", "since": "2026-12-03", "until": "2026-12-01"},
        )
    assert invalid_response.status_code == 200
    assert "précéder" in invalid_response.content.decode("utf-8")


def test_build_questions_xlsx_sanitizes_control_chars_formulas_and_marks_truncation():
    """Verify Excel export strips illegal XML chars, neutralizes formulas, and flags truncation."""
    xlsx_bytes = assistant_rh_reporting.build_questions_xlsx(
        [
            {
                "ts": "2026-12-01T10:00:00+00:00",
                "selected_ministry": "matte",
                "question": '=HYPERLINK("http://evil.invalid")\x0b\x00',
                "answer": "+1+2",
                "feedback_comment": "@SUM(A1:A2)\x0c",
            }
        ],
        truncated=True,
    )
    wb = load_workbook(BytesIO(xlsx_bytes))
    ws = wb["Questions"]
    rows = list(ws.iter_rows(values_only=True))
    assert rows[1][3] == '\'=HYPERLINK("http://evil.invalid")'
    assert rows[1][4] == "'+1+2"
    assert rows[1][18] == "'@SUM(A1:A2)"
    assert "Avertissement" in wb.sheetnames
    info_rows = list(wb["Avertissement"].iter_rows(values_only=True))
    assert "Export tronqué" in info_rows[1][0]


def test_reporting_view_handles_drf_permission_denied_gracefully(client, superuser):
    """Verify DRF PermissionDenied from delegation signing renders api_error instead of 500."""
    client.force_login(superuser)
    url = reverse("admin:core_assistantrhinvitation_reporting")
    with patch.object(
        assistant_rh_reporting,
        "get_reporting_settings",
        side_effect=DRFPermissionDenied("Accès administrateur requis."),
    ):
        response = client.get(url)
    assert response.status_code == 200
    assert "Accès administrateur requis." in response.content.decode("utf-8")
