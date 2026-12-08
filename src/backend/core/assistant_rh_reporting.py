"""Admin reporting client (Grist Questions 2A toggle and unified Excel 2B export)."""

import json
from datetime import date, datetime
from io import BytesIO
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

import httpx
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from chat.assistant_rh_delegation import sign_admin_assertion

PARIS_TIMEZONE = ZoneInfo("Europe/Paris")
MINISTRY_LABELS = {
    "matte": "MATTE",
    "masa": "MASA",
    "mi": "MI",
    "mso": "MSO",
}
EXPORT_COLUMNS = (
    ("ts", "Date"),
    ("user_group", "Groupe utilisateur"),
    ("selected_ministry", "Ministère"),
    ("question", "Question"),
    ("answer", "Réponse"),
    ("turn_index", "Rang dans la conversation"),
    ("theme", "Thème"),
    ("turn_id", "turn_id"),
    ("session_id", "session_id"),
    ("rag_version", "rag_version"),
    ("chunk_selection_mode", "chunk_selection_mode"),
    ("dist_after_rerank", "dist_after_rerank"),
    ("total_time_ms", "total_time_ms"),
    ("feedback_id", "feedback_id"),
    ("feedback_ts", "Date du feedback"),
    ("feedback_stars", "Note (1-5)"),
    ("feedback_reasons_positive", "Raisons positives"),
    ("feedback_reasons_negative", "Raisons négatives"),
    ("feedback_comment", "Commentaire"),
    ("feedback_beta_scope", "Périmètre bêta-test"),
    ("feedback_error_category", "Catégorie d’erreur"),
    ("feedback_ai_reason", "Raison de l’analyse automatique"),
)


class ReportingAPIError(RuntimeError):
    """Operator-safe error when communicating with the Assistant RH reporting API."""


def _api_root_url():
    base = (getattr(settings, "ASSISTANT_RH_API_URL", "") or "").strip().rstrip("/")
    if not base:
        raise ImproperlyConfigured("Assistant RH API URL is required.")
    if base.endswith("/v1"):
        base = base[:-3]
    return base


def _request(user, method, path, *, timeout=10.0, **request_kwargs):
    token = sign_admin_assertion(user, scope="reporting_admin")
    url = f"{_api_root_url()}{path}"
    try:
        response = httpx.request(
            method,
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
            follow_redirects=False,
            **request_kwargs,
        )
    except httpx.HTTPError as exc:
        raise ReportingAPIError("API Assistant RH injoignable.") from exc
    if not 200 <= response.status_code < 300:
        raise ReportingAPIError(f"API Assistant RH : HTTP {response.status_code}.")
    try:
        return response.json()
    except ValueError as exc:
        raise ReportingAPIError("Réponse API Assistant RH invalide.") from exc


def get_reporting_settings(user):
    """Read current reporting toggle state from assistant-rh-api."""
    return _request(user, "GET", "/v1/admin/reporting/settings")


def set_questions_sync_enabled(user, enabled):
    """Enable or disable scheduled Grist Questions (2A) synchronization."""
    return _request(
        user,
        "PATCH",
        "/v1/admin/reporting/settings",
        json={"grist_questions_sync_enabled": bool(enabled)},
    )


def export_questions_rows(user, *, since=None, until=None, ministry=None):
    """Fetch unified question + latest feedback rows from assistant-rh-api."""
    params = {}
    if isinstance(since, date) and not isinstance(since, datetime):
        params["since"] = datetime(
            since.year, since.month, since.day, 0, 0, 0, tzinfo=PARIS_TIMEZONE
        ).isoformat()
    elif isinstance(since, datetime):
        aware_since = since if since.tzinfo else since.replace(tzinfo=PARIS_TIMEZONE)
        params["since"] = aware_since.isoformat()
    if isinstance(until, date) and not isinstance(until, datetime):
        params["until"] = datetime(
            until.year, until.month, until.day, 23, 59, 59, 999999, tzinfo=PARIS_TIMEZONE
        ).isoformat()
    elif isinstance(until, datetime):
        aware_until = until if until.tzinfo else until.replace(tzinfo=PARIS_TIMEZONE)
        params["until"] = aware_until.isoformat()
    if ministry:
        params["ministry"] = ministry
    return _request(user, "GET", "/v1/admin/reporting/export", params=params, timeout=60.0)


def _format_paris_timestamp(value):
    if not value:
        return ""
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
    else:
        parsed = value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo("UTC"))
    return parsed.astimezone(PARIS_TIMEZONE).strftime("%d/%m/%Y %H:%M")


def _ministry_label(value):
    cleaned = (value or "").strip()
    if not cleaned:
        return "Non renseigné"
    return MINISTRY_LABELS.get(cleaned.lower(), cleaned)


_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_excel_cell(value):
    if not isinstance(value, str):
        return value
    cleaned = ILLEGAL_CHARACTERS_RE.sub("", value)
    if cleaned and cleaned[0] in _FORMULA_PREFIXES:
        return "'" + cleaned
    return cleaned


def build_questions_xlsx(rows, *, truncated=False):
    """Serialize unified question + feedback rows into an Excel (.xlsx) workbook."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Questions"
    sheet.append([label for _, label in EXPORT_COLUMNS])
    for row in rows:
        values = []
        for field, _ in EXPORT_COLUMNS:
            raw = row.get(field)
            if field in {"ts", "feedback_ts"}:
                values.append(_sanitize_excel_cell(_format_paris_timestamp(raw)))
            elif field == "selected_ministry":
                values.append(_sanitize_excel_cell(_ministry_label(raw)))
            elif field == "dist_after_rerank":
                values.append(
                    _sanitize_excel_cell(
                        json.dumps(raw, ensure_ascii=False, sort_keys=True)
                        if isinstance(raw, (dict, list))
                        else ("" if raw is None else str(raw))
                    )
                )
            elif raw is None:
                values.append("")
            else:
                values.append(_sanitize_excel_cell(raw))
        sheet.append(values)
    if truncated:
        warning_sheet = workbook.create_sheet(title="Avertissement")
        warning_sheet.append(["Avertissement"])
        warning_sheet.append(
            [
                "Export tronqué : le plafond de lignes par export a été atteint. "
                "Réduisez la plage de dates (début / fin) pour récupérer l’ensemble des questions."
            ]
        )
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
