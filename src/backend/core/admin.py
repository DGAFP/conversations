"""Admin classes and registrations for core app."""

import io
import logging
import secrets
from datetime import date

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.auth import admin as auth_admin
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext_lazy as _

from rest_framework.exceptions import PermissionDenied as DRFPermissionDenied
from solo.admin import SingletonModelAdmin

from core import assistant_rh, assistant_rh_reporting
from core.authentication import invitations

from . import models

logger = logging.getLogger(__name__)


@admin.register(models.User)
class UserAdmin(auth_admin.UserAdmin):
    """Admin class for the User model"""

    def get_fieldsets(self, request, obj=None):
        if settings.ASSISTANT_RH_ENABLED and obj is None:
            return ((None, {"fields": ("admin_email", "password1", "password2")}),)
        return super().get_fieldsets(request, obj)

    def has_change_permission(self, request, obj=None):
        if settings.ASSISTANT_RH_ENABLED:
            return request.user.is_active and request.user.is_superuser
        return super().has_change_permission(request, obj)

    def has_add_permission(self, request):
        if settings.ASSISTANT_RH_ENABLED:
            return request.user.is_active and request.user.is_superuser
        return super().has_add_permission(request)

    def has_delete_permission(self, request, obj=None):
        if settings.ASSISTANT_RH_ENABLED:
            return request.user.is_active and request.user.is_superuser
        return super().has_delete_permission(request, obj)

    fieldsets = (
        (
            None,
            {
                "fields": (
                    "id",
                    "admin_email",
                    "password",
                )
            },
        ),
        (
            _("Personal info"),
            {
                "fields": (
                    "sub",
                    "email",
                    "full_name",
                    "short_name",
                    "organization_siret",
                    "language",
                    "timezone",
                    "allow_smart_web_search",
                    "allow_conversation_analytics",
                    # Settable here, unlike its neighbours: the connector has no
                    # user-facing switch yet (#728), so this is the only way to
                    # enrol someone in the beta.
                    "allow_datagouv_connector",
                )
            },
        ),
        (
            _("Permissions"),
            {
                "fields": (
                    "assistant_rh_admitted",
                    "is_active",
                    "is_device",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                ),
            },
        ),
        (_("Important dates"), {"fields": ("created_at", "updated_at")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "password1", "password2"),
            },
        ),
    )
    list_display = (
        "id",
        "sub",
        "full_name",
        "admin_email",
        "email",
        "organization_siret",
        "is_active",
        "allow_smart_web_search",
        "allow_conversation_analytics",
        "allow_datagouv_connector",
        "is_staff",
        "is_superuser",
        "is_device",
        "created_at",
        "updated_at",
    )
    list_filter = (
        "is_staff",
        "is_superuser",
        "is_device",
        "is_active",
        "allow_smart_web_search",
        "allow_conversation_analytics",
        "allow_datagouv_connector",
    )
    ordering = (
        "is_active",
        "-is_superuser",
        "-is_staff",
        "-is_device",
        "-updated_at",
        "full_name",
    )
    readonly_fields = (
        "id",
        "sub",
        "email",
        "full_name",
        "short_name",
        "organization_siret",
        "created_at",
        "updated_at",
        "allow_smart_web_search",
        "allow_conversation_analytics",
    )
    search_fields = (
        "id",
        "sub",
        "admin_email",
        "email",
        "full_name",
        "organization_siret",
    )


@admin.register(models.ModelHealthSettings)
class ModelHealthSettingsAdmin(SingletonModelAdmin):
    """Admin for the ModelHealthSettings singleton."""

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        # Local import: core -> chat would be a startup cycle.
        from chat.model_health import (  # noqa: PLC0415 # pylint: disable=import-outside-toplevel
            set_fallback_eviction_threshold,
            set_main_eviction_threshold,
        )

        # Defer cache writes until the admin's atomic block commits, so a
        # later rollback in the same request can't leave the cache pointing
        # at a value that was never durably saved.
        main_value = obj.main_eviction_threshold
        fallback_value = obj.fallback_eviction_threshold
        transaction.on_commit(lambda: set_main_eviction_threshold(main_value))
        transaction.on_commit(lambda: set_fallback_eviction_threshold(fallback_value))


@admin.register(models.ChatCooldownSettings)
class ChatCooldownSettingsAdmin(SingletonModelAdmin):
    """Admin for the ChatCooldownSettings singleton."""


@admin.register(models.SiteConfiguration)
class SiteConfigurationAdmin(SingletonModelAdmin):
    """Admin class for the SiteConfiguration model"""

    fieldsets = (
        (
            _("Self documentation"),
            {
                "description": _(
                    "Markdown documentation about this service. Exposed to "
                    "the conversation agent so it can answer questions "
                    "users ask about the app itself."
                ),
                "fields": ("self_documentation",),
            },
        ),
        (
            _("Status banner"),
            {
                "description": _(
                    "Shown to all users at the top of the app. "
                    "Leave title and content empty to disable."
                ),
                "fields": (
                    "status_banner_level",
                    "status_banner_title",
                    "status_banner_content",
                    "status_banner_starts_at",
                    "status_banner_ends_at",
                ),
            },
        ),
        (
            _("Assistant"),
            {
                "fields": ("block_on_full_outage",),
            },
        ),
    )


@admin.register(models.MaintenanceMode)
class MaintenanceModeAdmin(SingletonModelAdmin):
    """Admin class for the MaintenanceMode singleton."""

    fields = ("enabled", "message", "starts_at", "ends_at", "updated_at", "updated_by")
    readonly_fields = ("updated_at", "updated_by")

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        if settings.MAINTENANCE_MODE:
            messages.warning(
                request,
                _(
                    "The MAINTENANCE_MODE environment variable is set: maintenance is "
                    "forced ON regardless of the value below."
                ),
            )
        return super().changeform_view(request, object_id, form_url, extra_context)


@admin.register(models.AccessBypassEmail)
class AccessBypassEmailAdmin(admin.ModelAdmin):
    """Admin class for the access bypass email allow-list."""

    list_display = ("email", "is_active", "expires_at", "created_at")
    list_filter = ("is_active",)
    search_fields = ("email", "note")
    ordering = ("-created_at",)
    readonly_fields = ("id", "created_at", "updated_at")
    fields = ("email", "is_active", "note", "expires_at", "id", "created_at", "updated_at")


admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(auth_admin.GroupAdmin):
    """Groups carrying corpus grants are managed by central administrators."""

    def has_add_permission(self, request):
        if settings.ASSISTANT_RH_ENABLED:
            return request.user.is_active and request.user.is_superuser
        return super().has_add_permission(request)

    def has_change_permission(self, request, obj=None):
        if settings.ASSISTANT_RH_ENABLED:
            return request.user.is_active and request.user.is_superuser
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        if settings.ASSISTANT_RH_ENABLED:
            return request.user.is_active and request.user.is_superuser
        return super().has_delete_permission(request, obj)


@admin.register(models.MinistryGrant)
class MinistryGrantAdmin(admin.ModelAdmin):
    """Only central DGAFP administrators may grant a corpus to a group."""

    list_display = ("group", "ministry")
    list_filter = ("ministry",)

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_delete_permission(self, request, obj=None):
        return self.has_module_permission(request)


class InvitationStatusFilter(admin.SimpleListFilter):
    """Filter Assistant RH invitations by lifecycle status."""

    title = _("status")
    parameter_name = "status"

    def lookups(self, request, model_admin):
        """Return selectable lifecycle statuses."""
        return (
            ("pending", _("Pending")),
            ("accepted", _("Accepted")),
            ("expired", _("Expired")),
        )

    def queryset(self, request, queryset):
        """Filter the queryset for the selected status."""
        now = timezone.now()
        value = self.value()
        if value == "pending":
            return queryset.filter(accepted_at__isnull=True, expires_at__gt=now)
        if value == "accepted":
            return queryset.filter(accepted_at__isnull=False)
        if value == "expired":
            return queryset.filter(accepted_at__isnull=True, expires_at__lte=now)
        return queryset


PREVIEW_STATUS_LABELS = {
    "would import": _("Would import"),
    "would renew expired invitation": _("Would renew expired invitation"),
    "existing invitation": _("Already active (skipped)"),
    "used invitation": _("Already used (skipped)"),
    "expired invitation (use --renew-expired)": _("Expired (enable renewal to extend)"),
    "existing account, manual review": _("Existing account (manual review)"),
}


def _display_csv_status(raw_status):
    """Translate raw import status codes into admin preview labels."""
    if raw_status.startswith("duplicate of line "):
        line_num = raw_status.removeprefix("duplicate of line ")
        return _("Duplicate of line %(line)s") % {"line": line_num}
    return PREVIEW_STATUS_LABELS.get(raw_status, raw_status)


class EligibleGroupsField(forms.ModelMultipleChoiceField):
    """Multi-select checkbox field displaying each eligible group's corpus grants."""

    widget = forms.CheckboxSelectMultiple

    def label_from_instance(self, obj):
        """Return the group name annotated with its granted RH corpus names."""
        return invitations.format_group_with_grants(obj)


class AssistantRHInvitationAdminForm(forms.ModelForm):
    """Admin form enforcing corpus group eligibility and email normalization."""

    groups = EligibleGroupsField(
        queryset=Group.objects.none(),
        label=_("Corpus groups"),
        required=True,
    )

    class Meta:
        """Bind form to AssistantRHInvitation editable fields only."""

        model = models.AssistantRHInvitation
        fields = ("email", "groups", "expires_at")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        groups_field = self.fields.get("groups")
        if groups_field is not None:
            groups_field.queryset = invitations.eligible_groups_with_grants()
        if not self.instance.pk and not self.initial.get("expires_at"):
            self.initial["expires_at"] = timezone.now() + invitations.INVITATION_LIFETIME

    def clean_email(self):
        """Normalize the address and keep existing accounts on the manual path."""
        email = invitations.normalize_email(self.cleaned_data["email"])
        if invitations.has_account(email):
            raise forms.ValidationError(
                _("An account already exists for this email address; admit it manually.")
            )
        return email

    def clean_groups(self):
        """Require eligible RH corpus groups without Django permissions."""
        groups = self.cleaned_data.get("groups")
        if not groups:
            raise forms.ValidationError(
                _("Select at least one group with RH corpus grants and no Django permissions.")
            )
        selected_ids = list(groups.values_list("pk", flat=True))
        if invitations.eligible_groups().filter(pk__in=selected_ids).count() != len(selected_ids):
            raise forms.ValidationError(
                _("Select groups with RH corpus grants and no Django permissions.")
            )
        return groups


class AssistantRHInvitationImportForm(forms.Form):
    """Upload form for previewing a CSV of Assistant RH invitations."""

    groups = EligibleGroupsField(
        queryset=Group.objects.none(),
        label=_("Corpus groups"),
        required=True,
    )
    csv_file = forms.FileField(
        label=_("CSV file"),
        help_text=_("UTF-8 CSV with a single column named email (comma or semicolon separated)."),
    )
    renew_expired = forms.BooleanField(
        required=False,
        label=_("Renew expired, unused invitations (+30 days)"),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["groups"].queryset = invitations.eligible_groups_with_grants()
        self.parsed_emails = {}

    def clean_csv_file(self):
        """Validate file size, UTF-8 encoding, and single-column email rows."""
        uploaded = self.cleaned_data["csv_file"]
        if uploaded.size > invitations.MAX_CSV_SIZE_BYTES:
            raise forms.ValidationError(_("CSV file exceeds the 1 MiB limit."))
        try:
            text = uploaded.read().decode("utf-8-sig")
            emails = invitations.parse_invitation_csv(
                io.StringIO(text, newline=""),
                allow_semicolon=True,
                max_rows=invitations.MAX_CSV_ROWS,
            )
        except (UnicodeError, invitations.CSVImportError) as exc:
            raise forms.ValidationError(str(exc)) from exc
        if not emails:
            raise forms.ValidationError(_("The CSV file contains no email rows."))
        self.parsed_emails = emails
        return uploaded


@admin.register(models.AssistantRHInvitation)
class AssistantRHInvitationAdmin(admin.ModelAdmin):
    """Manage single and CSV-imported Assistant RH invitations."""

    PREVIEW_CACHE_PREFIX = "assistant_rh_invitation_csv_preview"
    PREVIEW_CACHE_TIMEOUT = 60 * 15
    PREVIEW_DISPLAY_LIMIT = 500

    form = AssistantRHInvitationAdminForm
    change_list_template = "admin/core/assistantrhinvitation/change_list.html"
    list_display = (
        "email",
        "groups_display",
        "status_label",
        "expires_at",
        "accepted_at",
        "created_at",
    )
    list_filter = ("groups", InvitationStatusFilter)
    search_fields = ("email",)
    ordering = ("-created_at",)
    fields = (
        "email",
        "groups",
        "expires_at",
        "accepted_at",
        "challenge_expires_at",
        "attempts",
        "created_at",
        "updated_at",
    )
    readonly_fields = (
        "accepted_at",
        "challenge_expires_at",
        "attempts",
        "created_at",
        "updated_at",
    )
    actions = ("renew_expired_invitations",)

    def get_queryset(self, request):
        """Prefetch invitation groups and their corpus grants for list rendering."""
        return super().get_queryset(request).prefetch_related("groups__assistant_rh_grants")

    def has_module_permission(self, request):
        """Restrict invitation management to active superusers."""
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        """Restrict invitation viewing to active superusers."""
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        """Restrict invitation creation and CSV import to active superusers."""
        return self.has_module_permission(request)

    def has_change_permission(self, request, obj=None):
        """Restrict invitation edits to active superusers and unredeemed invitations."""
        if not self.has_module_permission(request):
            return False
        if obj is not None and obj.accepted_at is not None:
            return False
        return True

    def has_delete_permission(self, request, obj=None):
        """Restrict invitation deletion to active superusers."""
        return self.has_module_permission(request)

    def get_readonly_fields(self, request, obj=None):
        """Prevent editing invitations that have already been redeemed."""
        if obj is not None and obj.accepted_at is not None:
            return ("email", "groups", "expires_at", *self.readonly_fields)
        return self.readonly_fields

    def save_model(self, request, obj, form, change):
        """Reset active email confirmation challenges when an invitation email changes."""
        if change and "email" in form.changed_data:
            obj.challenge_expires_at = None
            obj.challenge_digest = ""
            obj.attempts = 0
        super().save_model(request, obj, form, change)

    @admin.display(description=_("Groups"))
    def groups_display(self, obj):
        """Display assigned corpus groups with their granted ministry corpora."""
        assigned = sorted(obj.groups.all(), key=lambda group: group.name)
        return ", ".join(invitations.format_group_with_grants(group) for group in assigned) or "-"

    @admin.display(description=_("Status"))
    def status_label(self, obj):
        """Display pending, accepted, or expired state."""
        if obj.accepted_at is not None:
            return _("Accepted")
        if obj.expires_at > timezone.now():
            return _("Pending")
        return _("Expired")

    @admin.action(
        description=_("Renew selected expired, unused invitations (+30 days)"),
        permissions=["change"],
    )
    def renew_expired_invitations(self, request, queryset):
        """Extend selected expired invitations that belong to eligible corpus groups."""
        now = timezone.now()
        eligible_group_ids = set(invitations.eligible_groups().values_list("pk", flat=True))
        renewed = 0
        with transaction.atomic():
            selected = list(queryset.select_for_update().order_by("email"))
            existing_accounts = invitations.existing_account_emails(
                [invitation.email for invitation in selected]
            )
            for invitation in selected:
                inv_group_ids = set(invitation.groups.values_list("pk", flat=True))
                if (
                    invitation.accepted_at is None
                    and invitation.expires_at <= now
                    and invitation.email.strip().lower() not in existing_accounts
                    and bool(inv_group_ids)
                    and inv_group_ids.issubset(eligible_group_ids)
                ):
                    invitations.renew_expired_invitation(invitation, now=now)
                    self.log_change(request, invitation, "Renewed expired invitation (+30 days)")
                    renewed += 1
        skipped = len(selected) - renewed
        logger.info(
            "Assistant RH admin bulk renewal by user %s: renewed=%d skipped=%d",
            request.user.pk,
            renewed,
            skipped,
        )
        self.message_user(
            request,
            _("Renewed %(renewed)d invitation(s); skipped %(skipped)d.")
            % {"renewed": renewed, "skipped": skipped},
            level=messages.SUCCESS if renewed else messages.INFO,
        )

    def get_urls(self):
        """Expose the CSV preview/import and reporting controls under the invitation changelist."""
        custom_urls = [
            path(
                "import-csv/",
                self.admin_site.admin_view(self.import_csv_view),
                name="core_assistantrhinvitation_import_csv",
            ),
            path(
                "reporting/",
                self.admin_site.admin_view(self.reporting_view),
                name="core_assistantrhinvitation_reporting",
            ),
        ]
        return custom_urls + super().get_urls()

    def _preview_cache_key(self, user_id, token):
        """Scope preview cache entries to the uploading superuser and token."""
        return f"{self.PREVIEW_CACHE_PREFIX}:{user_id}:{token}"

    def _confirm_csv_import(self, request):
        """Apply a previously previewed CSV import once."""
        submitted_token = request.POST.get("preview_token", "").strip()
        payload = None
        if submitted_token and submitted_token.isascii() and " " not in submitted_token:
            cache_key = self._preview_cache_key(request.user.pk, submitted_token)
            payload = cache.get(cache_key)
            if payload is not None:
                cache.delete(cache_key)
        if (
            not payload
            or not submitted_token
            or not constant_time_compare(payload.get("token", ""), submitted_token)
        ):
            messages.error(request, _("Import preview expired. Please upload the CSV again."))
            return redirect(reverse("admin:core_assistantrhinvitation_import_csv"))

        try:
            _entries, counts = invitations.import_invitations(
                payload["emails"],
                payload["group_ids"],
                apply=True,
                renew_expired=bool(payload["renew_expired"]),
            )
        except ValidationError as exc:
            messages.error(request, exc.message)
            return redirect(reverse("admin:core_assistantrhinvitation_import_csv"))

        logger.info(
            "Assistant RH CSV import applied by user %s for groups %s: %s",
            request.user.pk,
            payload["group_ids"],
            counts,
        )
        messages.success(
            request,
            _(
                "CSV import applied: %(imported)d imported, %(renewed)d renewed, "
                "%(existing)d existing, %(used)d used, %(expired)d expired skipped, "
                "%(manual_review)d manual review, %(duplicates)d duplicate rows."
            )
            % counts,
        )
        return redirect(reverse("admin:core_assistantrhinvitation_changelist"))

    def _preview_csv_import(self, request, context):
        """Validate an uploaded CSV and render a read-only preview."""
        form = AssistantRHInvitationImportForm(request.POST, request.FILES)
        context["form"] = form
        if not form.is_valid():
            return render(request, "admin/core/assistantrhinvitation/import_csv.html", context)

        selected_groups = list(form.cleaned_data["groups"].order_by("name"))
        group_ids = [group.pk for group in selected_groups]
        renew_expired = bool(form.cleaned_data["renew_expired"])
        entries, counts = invitations.import_invitations(
            form.parsed_emails,
            group_ids,
            apply=False,
            renew_expired=renew_expired,
        )
        token = secrets.token_urlsafe(32)
        cache_key = self._preview_cache_key(request.user.pk, token)
        cache.set(
            cache_key,
            {
                "token": token,
                "group_ids": group_ids,
                "renew_expired": renew_expired,
                "emails": form.parsed_emails,
            },
            timeout=self.PREVIEW_CACHE_TIMEOUT,
        )
        preview_rows = [
            {**entry, "display_status": _display_csv_status(entry["status"])}
            for entry in entries[: self.PREVIEW_DISPLAY_LIMIT]
        ]
        context.update(
            {
                "preview_token": token,
                "preview_groups": [
                    invitations.format_group_with_grants(group) for group in selected_groups
                ],
                "preview_renew_expired": renew_expired,
                "preview_counts": counts,
                "preview_rows": preview_rows,
                "preview_truncated": len(entries) > self.PREVIEW_DISPLAY_LIMIT,
                "preview_total_rows": len(entries),
            }
        )
        return render(request, "admin/core/assistantrhinvitation/import_csv.html", context)

    def import_csv_view(self, request):
        """Handle CSV upload preview and one-time confirmation in Django admin."""
        if not self.has_add_permission(request):
            raise PermissionDenied

        context = {
            **self.admin_site.each_context(request),
            "opts": self.opts,
            "title": _("Import Assistant RH invitations from CSV"),
            "form": AssistantRHInvitationImportForm(),
        }
        if request.method == "POST":
            if request.POST.get("action") == "confirm":
                return self._confirm_csv_import(request)
            return self._preview_csv_import(request, context)

        return render(request, "admin/core/assistantrhinvitation/import_csv.html", context)

    def _parse_export_filters(self, request):
        raw_since = (request.POST.get("since") or "").strip()
        raw_until = (request.POST.get("until") or "").strip()
        raw_ministry = (request.POST.get("ministry") or "").strip().lower()
        since_date = None
        until_date = None
        if raw_since:
            try:
                since_date = date.fromisoformat(raw_since)
            except ValueError as exc:
                raise ValidationError(_("Date de début invalide (AAAA-MM-JJ attendu).")) from exc
        if raw_until:
            try:
                until_date = date.fromisoformat(raw_until)
            except ValueError as exc:
                raise ValidationError(_("Date de fin invalide (AAAA-MM-JJ attendu).")) from exc
        if since_date and until_date and since_date > until_date:
            raise ValidationError(_("La date de début doit précéder la date de fin."))
        if raw_ministry and raw_ministry not in assistant_rh.MINISTRIES:
            raise ValidationError(_("Ministère invalide."))
        return since_date, until_date, (raw_ministry or None)

    _REPORTING_ERRORS = (
        assistant_rh_reporting.ReportingAPIError,
        ImproperlyConfigured,
        PermissionDenied,
        DRFPermissionDenied,
    )
    _XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    def _handle_toggle_questions_sync(self, request):
        enabled = (request.POST.get("enabled") or "").strip().lower() == "true"
        try:
            updated = assistant_rh_reporting.set_questions_sync_enabled(request.user, enabled)
        except self._REPORTING_ERRORS as exc:
            return None, str(exc)
        logger.info(
            "Assistant RH reporting toggle updated by superuser %s: enabled=%s",
            request.user.pk,
            updated.get("grist_questions_sync_enabled"),
        )
        messages.success(
            request,
            _("Synchronisation Grist Questions (2A) activée.")
            if updated.get("grist_questions_sync_enabled")
            else _("Synchronisation Grist Questions (2A) désactivée."),
        )
        return redirect(reverse("admin:core_assistantrhinvitation_reporting")), None

    def _handle_export_xlsx(self, request):
        try:
            since_date, until_date, ministry = self._parse_export_filters(request)
            payload = assistant_rh_reporting.export_questions_rows(
                request.user, since=since_date, until=until_date, ministry=ministry
            )
            xlsx_bytes = assistant_rh_reporting.build_questions_xlsx(
                payload.get("rows", []),
                truncated=bool(payload.get("truncated")),
            )
        except ValidationError as exc:
            return None, exc.message
        except self._REPORTING_ERRORS as exc:
            return None, str(exc)
        logger.info(
            "Assistant RH Excel export by superuser %s: rows=%s truncated=%s",
            request.user.pk,
            payload.get("count", len(payload.get("rows", []))),
            payload.get("truncated", False),
        )
        today_tag = timezone.localdate().strftime("%Y%m%d")
        response = HttpResponse(xlsx_bytes, content_type=self._XLSX_CONTENT_TYPE)
        response["Content-Disposition"] = (
            f'attachment; filename="assistant-rh-questions-{today_tag}.xlsx"'
        )
        response["Cache-Control"] = "no-store"
        if payload.get("truncated"):
            response["X-Export-Truncated"] = "true"
        return response, None

    def reporting_view(self, request):
        """Manage Grist Questions (2A) toggle and unified Excel (2B) export."""
        if not (request.user.is_active and request.user.is_superuser):
            raise PermissionDenied

        api_error = None
        reporting_settings = None
        ministry_choices = [
            (m, assistant_rh_reporting.MINISTRY_LABELS.get(m, m.upper()))
            for m in assistant_rh.MINISTRIES
        ]
        is_post = request.method == "POST"
        export_since = (request.POST.get("since") or "").strip() if is_post else ""
        export_until = (request.POST.get("until") or "").strip() if is_post else ""
        export_ministry = (request.POST.get("ministry") or "").strip().lower() if is_post else ""

        if is_post:
            action = (request.POST.get("action") or "").strip()
            if action == "toggle_questions_sync":
                response, api_error = self._handle_toggle_questions_sync(request)
                if response is not None:
                    return response
            elif action == "export_xlsx":
                response, api_error = self._handle_export_xlsx(request)
                if response is not None:
                    return response

        try:
            reporting_settings = assistant_rh_reporting.get_reporting_settings(request.user)
        except self._REPORTING_ERRORS as exc:
            if not api_error:
                api_error = str(exc)

        context = {
            **self.admin_site.each_context(request),
            "opts": self.opts,
            "title": _("Reporting & Export Grist"),
            "api_error": api_error,
            "reporting_settings": reporting_settings,
            "ministry_choices": ministry_choices,
            "export_since": export_since,
            "export_until": export_until,
            "export_ministry": export_ministry,
        }
        return render(request, "admin/core/assistant_rh_reporting.html", context)
